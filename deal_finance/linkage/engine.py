"""The linkage engine: links RECORDS across the cleaned tables. Bands are rule-gated; probabilities are diagnostics.

Link types built: L3 invoice line <-> ERP invoice posting, L4 bank payment <-> ERP invoice postings (assignment), L6 deal
settlement <->
trade line, L1 trade line <-> voyage. (L2 and L5 are not built; see docs/FINANCE_MODEL.md.)

A link is AUTO only if the amount (quantity for L1), the party name (not L1) and the date lag agree, the best candidate leads
the best
OTHER record by `runner_up_margin`, no other record claims it (one-to-one where the type is one-to-one), the deal id does not
conflict (a blank deal id is "missing", never "disagree"), and the assignment is not ambiguous. Otherwise it is REVIEW. The engine
reads deal ids and never writes them: a deal id derived from a link cannot feed back into linking in the same pass.
"""

from __future__ import annotations

import time
from collections import Counter

import numpy as np
import pandas as pd

from deal_finance.linkage import fs
from deal_finance.linkage.assign import subset_sum, truncate_nearest
from deal_finance.linkage.fx import derive_tolerance, ref_rates
from deal_finance.linkage.records import PURCHASE, build_records

CHUNK = 400
LINK_COLUMNS = [
    "link_type",
    "link_id",
    "left_table",
    "left_source_id",
    "left_record",
    "right_table",
    "right_source_id",
    "right_record",
    "recorded_on",
    "band",
    "reason",
    "p_em",
    "p_fallback",
    "p_used",
    "estimator",
    "margin",
    "pattern",
    "deal_conflict",
    "deal_missing",
    "share",
    "subset_size",
    "ambiguous",
    "inherited",
    "inherited_from",
    "outside_window_possible",
]


def _codes(*arrays):
    """Factorise several string arrays into one shared int code space; 0 is the blank string."""
    allv = pd.Series(np.concatenate([np.asarray(a, dtype=object) for a in arrays]))
    codes, uniques = pd.factorize(allv)
    codes = codes + 1
    blank = np.where(uniques == "")[0]
    if len(blank):
        codes = np.where(codes == blank[0] + 1, 0, codes)
    out, i = [], 0
    for a in arrays:
        out.append(codes[i : i + len(a)].astype(np.int64))
        i += len(a)
    return out


def _deal_level(dl: np.ndarray, dr: np.ndarray) -> np.ndarray:
    """0 agree, 1 MISSING (a side is blank), 2 conflict. A blank deal id is missing, never a disagreement."""
    dl, dr = dl[:, None], dr[None, :]
    return np.where((dl == 0) | (dr == 0), 1, np.where(dl == dr, 0, 2))


def _chunks(n: int):
    for lo in range(0, n, CHUNK):
        yield lo, min(n, lo + CHUNK)


class Problem:
    """One link type: arrays for the left and right records and the feature builders. Subclassed below."""

    ltype = ""
    names: list = []
    levels: tuple = ()
    sign = 1  # lag = sign * (right date - left date)
    one_to_one = False

    def __init__(self, left: pd.DataFrame, right: pd.DataFrame, cfg: dict):
        self.left, self.right, self.cfg = left, right, cfg
        self.band = (0, 60)
        self.band_learned = False
        self.tol: dict = {}
        self.fx_info: dict = {}

    def raw(self, lo, hi):  # -> feats (dict of arrays chunk x n_right), lag
        raise NotImplementedError

    def strong(self, f):  # mask of pairs agreeing on amount and name: they set the lag band
        raise NotImplementedError

    def finalize(self, f, lag):  # -> list of level arrays, in self.names order
        raise NotImplementedError

    def gate(self, lv):  # -> mask
        raise NotImplementedError

    def prepare(self):  # hook between the band and the pattern count (L3: FX tolerance)
        pass

    def lag(self, lo, hi):
        return self.sign * (self.right_date[None, :] - self.left_date[lo:hi, None])


def learn_band(p: Problem) -> None:
    pct = p.cfg["linkage"]["lag_band_percentiles"]
    lags = []
    for lo, hi in _chunks(len(p.left)):
        f, lag = p.raw(lo, hi)
        m = p.strong(f)
        lags.append(lag[m])
    x = np.concatenate(lags) if lags else np.array([])
    x = x[np.isfinite(x)]                       # a record with a missing date has no lag: it never sets the band
    if x.size >= 20:
        p.band, p.band_learned = (int(np.floor(np.percentile(x, pct[0]))), int(np.ceil(np.percentile(x, pct[1])))), True


def score(p: Problem) -> dict:
    """Two passes over the pairs: count the patterns and fit; then score each left row against the gated candidates."""
    cfg = p.cfg
    levels = p.levels
    ncode = int(np.prod(levels))
    counts = np.zeros(ncode)
    t0 = time.perf_counter()
    for lo, hi in _chunks(len(p.left)):
        f, lag = p.raw(lo, hi)
        lv = p.finalize(f, lag)
        counts += np.bincount(fs.codes_from_levels(lv, levels).ravel(), minlength=ncode)
    seen = np.where(counts > 0)[0]
    pats = np.array([fs.decode(int(c), levels) for c in seen], dtype=np.int64).reshape(len(seen), len(levels))
    fit = fs.fit_and_choose(pats, counts[seen], levels, p.names, len(p.left), cfg, getattr(p, "amount_split", None))
    all_codes = np.arange(ncode)
    p_em, p_fb, p_used = fs.posteriors_for_codes(fit, levels, all_codes)
    n = len(p.left)
    out = {
        "n_gate": np.zeros(n, dtype=int),
        "best": np.full(n, -1),
        "p1": np.zeros(n),
        "p2": np.zeros(n),
        "code": np.zeros(n, dtype=int),
        "second_best": np.full(n, -1),
    }
    nr = len(p.right)
    for lo, hi in _chunks(n):
        f, lag = p.raw(lo, hi)
        lv = p.finalize(f, lag)
        g = p.gate(lv)
        code = fs.codes_from_levels(lv, levels)
        P = np.where(g, p_used[code], -1.0)
        out["n_gate"][lo:hi] = g.sum(axis=1)
        if nr:
            order = np.argsort(-P, axis=1, kind="stable")
            best = order[:, 0]
            rows = np.arange(hi - lo)
            out["best"][lo:hi] = np.where(g[rows, best], best, -1)
            out["p1"][lo:hi] = np.where(g[rows, best], P[rows, best], 0.0)
            out["code"][lo:hi] = code[rows, best]
            if nr > 1:
                sec = order[:, 1]
                out["p2"][lo:hi] = np.where(g[rows, sec], P[rows, sec], 0.0)
                out["second_best"][lo:hi] = np.where(g[rows, sec], sec, -1)
    out.update(
        fit=fit,
        p_em=p_em,
        p_fb=p_fb,
        p_used=p_used,
        seconds=time.perf_counter() - t0,
        pairs=int(counts.sum()),
        levels=levels,
        counts=counts,
    )
    return out


# ------------------------------------------------------------------------------------------------------------------ L3
class L3(Problem):
    ltype, names, levels, sign, one_to_one = "L3", ["amount", "name", "date", "deal"], (3, 2, 2, 3), 1, True

    def __init__(self, left, right, cfg, fx_table):
        super().__init__(left, right, cfg)
        self.fx = fx_table
        self.left_date, self.right_date = left["date"].to_numpy(), right["date"].to_numpy()
        self.l_usd = left["usd"].to_numpy(dtype=float)
        self.l_cents = np.round(self.l_usd * 100).astype("int64")
        self.r_amt = right["amt"].to_numpy(dtype=float)
        self.r_cents = np.round(self.r_amt * 100).astype("int64")
        self.r_ccy = right["currency"].to_numpy(dtype=object)
        self.l_name, self.r_name = _codes(left["vendor"], right["vendor_customer"])
        self.l_deal, self.r_deal = _codes(left["deal_id"], right["deal_id"])
        self.foreign = sorted(set(self.r_ccy) - {"USD"})
        self.ref = {
            c: ref_rates(fx_table, c, pd.to_datetime(left["date"].to_numpy(), unit="D"))
            if len(left)
            else np.array([])
            for c in self.foreign
        }
        share_usd = float((self.r_ccy == "USD").mean()) if len(right) else 0.5
        self.amount_split = (share_usd, 1 - share_usd)

    def raw(self, lo, hi):
        lag = self.lag(lo, hi)
        usd_ex = (self.r_ccy == "USD")[None, :] & (self.l_cents[lo:hi, None] == self.r_cents[None, :])
        err = np.full(lag.shape, np.nan)
        for c in self.foreign:
            cols = np.where(self.r_ccy == c)[0]
            ref = self.ref[c][lo:hi, None]
            err[:, cols] = (
                self.l_usd[lo:hi, None] / np.where(self.r_amt[None, cols] == 0, np.nan, self.r_amt[None, cols])
            ) / ref - 1
        f = {
            "usd_ex": usd_ex,
            "err": err,
            "name": (self.l_name[lo:hi, None] == self.r_name[None, :]),
            "deal": _deal_level(self.l_deal[lo:hi], self.r_deal),
        }
        return f, lag

    def strong(self, f):
        return f["usd_ex"] & f["name"]

    def prepare(self):
        """FX tolerance from the unambiguous foreign-currency pairs: vendor, deal and lag band agree; one candidate each way."""
        n, nr = len(self.left), len(self.right)
        li, ri, errs = [], [], []
        rowc, colc = np.zeros(n, dtype=int), np.zeros(nr, dtype=int)
        for lo, hi in _chunks(n):
            f, lag = self.raw(lo, hi)
            cand = f["name"] & (f["deal"] == 0) & (lag >= self.band[0]) & (lag <= self.band[1])
            rowc[lo:hi] += cand.sum(axis=1)
            colc += cand.sum(axis=0)
            a, b = np.where(cand & np.isfinite(f["err"]))
            li.append(a + lo)
            ri.append(b)
            errs.append(f["err"][a, b])
        li, ri, errs = (np.concatenate(x) if x else np.array([]) for x in (li, ri, errs))
        uniq = (rowc[li] == 1) & (colc[ri] == 1) if li.size else np.array([], dtype=bool)
        fxc = self.cfg["linkage"]["fx"]
        for c in self.foreign:
            sel = uniq & (self.r_ccy[ri] == c) if li.size else np.array([], dtype=bool)
            self.tol[c] = derive_tolerance(errs[sel] if li.size else np.array([]), fxc)
        self.fx_info = {c: dict(v) for c, v in self.tol.items()}

    def finalize(self, f, lag):
        A = np.full(lag.shape, 2, dtype=np.int8)
        A[f["usd_ex"]] = 0
        for c in self.foreign:
            cols = np.where(self.r_ccy == c)[0]
            t = self.tol.get(c, {"bias": 0.0, "tolerance": float(self.cfg["linkage"]["fx"]["tolerance_floor"])})
            ok = np.abs((1 + f["err"][:, cols]) / (1 + t["bias"]) - 1) <= t["tolerance"]
            sub = A[:, cols]
            sub[ok] = 1
            A[:, cols] = sub
        D = ~((lag >= self.band[0]) & (lag <= self.band[1]))
        return [A, (~f["name"]).astype(np.int8), D.astype(np.int8), f["deal"].astype(np.int8)]

    def gate(self, lv):
        return (lv[0] <= 1) & (lv[1] == 0) & (lv[2] == 0)


# ------------------------------------------------------------------------------------------------------------------ L6
class L6(Problem):
    ltype, names, levels, sign, one_to_one = "L6", ["amount", "name", "date", "deal"], (2, 2, 2, 3), -1, False

    def __init__(self, left, right, cfg):
        super().__init__(left, right, cfg)
        self.left_date, self.right_date = left["date"].to_numpy(), right["date"].to_numpy()
        self.l_cents = np.round(left["amt"].to_numpy(dtype=float) * 100).astype("int64")
        self.r_cents = right["value_cents"].to_numpy(dtype=np.int64)
        direction = np.where(left["debit_credit"].to_numpy() == "D", PURCHASE, "Physical Sale").astype(object)
        l_party = np.array([a + "|" + b for a, b in zip(left["counterparty"], direction)], dtype=object)
        r_party = np.array([a + "|" + b for a, b in zip(right["counterparty"], right["trade_type"])], dtype=object)
        self.l_name, self.r_name = _codes(l_party, r_party)
        self.l_deal, self.r_deal = _codes(left["deal_id"], right["deal_id"])

    def raw(self, lo, hi):
        lag = self.lag(lo, hi)
        f = {
            "amt": self.l_cents[lo:hi, None] == self.r_cents[None, :],
            "name": self.l_name[lo:hi, None] == self.r_name[None, :],
            "deal": _deal_level(self.l_deal[lo:hi], self.r_deal),
        }
        return f, lag

    def strong(self, f):
        return f["amt"] & f["name"]

    def finalize(self, f, lag):
        D = ~((lag >= self.band[0]) & (lag <= self.band[1]))
        return [(~f["amt"]).astype(np.int8), (~f["name"]).astype(np.int8), D.astype(np.int8), f["deal"].astype(np.int8)]

    def gate(self, lv):
        return (lv[0] == 0) & (lv[1] == 0) & (lv[2] == 0)


# ------------------------------------------------------------------------------------------------------------------ L1
class L1(Problem):
    ltype, names, levels, sign, one_to_one = "L1", ["quantity", "date", "deal"], (2, 2, 3), 1, False

    def __init__(self, left, right, cfg):
        super().__init__(left, right, cfg)
        self.left_date, self.right_date = left["date"].to_numpy(), right["date"].to_numpy()
        self.l_q = left["quantity_mt"].to_numpy(dtype=float)
        self.r_q = right["quantity_mt"].to_numpy(dtype=float)
        self.l_deal, self.r_deal = _codes(left["deal_id"], right["deal_id"])

    def raw(self, lo, hi):
        lag = self.lag(lo, hi)
        return {"q": self.l_q[lo:hi, None] == self.r_q[None, :], "deal": _deal_level(self.l_deal[lo:hi], self.r_deal)}, lag

    def strong(self, f):
        return f["q"]

    def finalize(self, f, lag):
        D = ~((lag >= self.band[0]) & (lag <= self.band[1]))
        return [(~f["q"]).astype(np.int8), D.astype(np.int8), f["deal"].astype(np.int8)]

    def gate(self, lv):
        return (lv[0] == 0) & (lv[1] == 0)


# ------------------------------------------------------------------------------------------------------------------ L4 (pair
# diagnostics)
class L4Pairs(Problem):
    """Payment x ERP posting pairs, for the diagnostic probabilities and the lag band; the link itself is an assignment (subset
    sum)."""

    ltype, names, levels, sign, one_to_one = "L4", ["amount", "name", "date", "deal"], (2, 2, 2, 3), -1, False

    def __init__(self, left, right, cfg):
        super().__init__(left, right, cfg)
        self.left_date, self.right_date = left["date"].to_numpy(), right["date"].to_numpy()
        self.l_cents = np.round(left["amt"].to_numpy(dtype=float) * 100).astype("int64")
        self.r_cents = np.round(right["amt"].to_numpy(dtype=float) * 100).astype("int64")
        self.l_ccy, self.r_ccy = left["currency"].to_numpy(dtype=object), right["currency"].to_numpy(dtype=object)
        self.l_name, self.r_name = _codes(left["counterparty"], right["vendor_customer"])
        self.l_deal, self.r_deal = _codes(left["deal_id"], right["deal_id"])

    def raw(self, lo, hi):
        lag = self.lag(lo, hi)
        f = {
            "amt": (self.l_cents[lo:hi, None] == self.r_cents[None, :]) & (self.l_ccy[lo:hi, None] == self.r_ccy[None, :]),
            "name": self.l_name[lo:hi, None] == self.r_name[None, :],
            "deal": _deal_level(self.l_deal[lo:hi], self.r_deal),
        }
        return f, lag

    def strong(self, f):
        return f["amt"] & f["name"]

    def finalize(self, f, lag):
        D = ~((lag >= self.band[0]) & (lag <= self.band[1]))
        return [(~f["amt"]).astype(np.int8), (~f["name"]).astype(np.int8), D.astype(np.int8), f["deal"].astype(np.int8)]

    def gate(self, lv):
        return (lv[0] == 0) & (lv[1] == 0) & (lv[2] == 0)


# ------------------------------------------------------------------------------------------------------------------ forming links
def _link(ltype, lrec, rrec, **kw) -> dict:
    base = {c: None for c in LINK_COLUMNS}
    base.update(
        {
            "link_type": ltype,
            "left_record": lrec["rec_key"],
            "right_record": rrec["rec_key"] if rrec is not None else "",
            "link_id": f"{ltype}|{lrec['rec_key']}|{rrec['rec_key'] if rrec is not None else ''}",
            "inherited": False,
            "ambiguous": False,
            "deal_conflict": False,
            "deal_missing": False,
            "outside_window_possible": False,
        }
    )
    base.update(kw)
    return base


def _later(lrow, rrow):
    """The row recorded later carries the link (the day it becomes knowable): (side, row)."""
    return ("left", lrow) if lrow["recorded_at"] >= rrow["recorded_at"] else ("right", rrow)


def form_pair_links(p: Problem, res: dict, tables: tuple) -> tuple:
    """Rule-gated links for a one-best-candidate type (L3, L6, L1). Returns (links, unlinked)."""
    lk = p.cfg["linkage"]
    margin_min = float(lk["runner_up_margin"])
    n = len(p.left)
    best, n_gate = res["best"], res["n_gate"]
    margin = np.where(n_gate > 1, res["p1"] - res["p2"], res["p1"])
    claims: dict = {}
    for i in range(n):
        if best[i] >= 0:
            claims.setdefault(int(best[i]), []).append((-res["p1"][i], i))
    winners = {j: sorted(c)[0][1] for j, c in claims.items()}
    links, unlinked = [], []
    lt, rt = tables
    for i in range(n):
        lrow = p.left.iloc[i]
        if best[i] < 0:
            unlinked.append(
                {
                    "link_type": p.ltype,
                    "table": lt,
                    "source_id": lrow["source_id"],
                    "record": lrow["rec_key"],
                    "recorded_at": lrow["recorded_at"],
                    "reason": "no candidate passes the rule gate",
                }
            )
            continue
        j = int(best[i])
        rrow = p.right.iloc[j]
        pat = fs.decode(int(res["code"][i]), p.levels)
        dl = pat[-1]
        reasons = []
        if n_gate[i] > 1 and margin[i] < margin_min:
            reasons.append(f"leads the next candidate record by only {margin[i]:.2f} (needs {margin_min:.2f})")
        if p.one_to_one and winners.get(j) != i:
            reasons.append("the same right-hand record is claimed by a better-scoring record")
        if dl == 2:
            reasons.append("the deal id conflicts with the linked record's deal id")
        side, row = _later(lrow, rrow)
        links.append(
            _link(
                p.ltype,
                lrow,
                rrow,
                left_table=lt,
                left_source_id=lrow["source_id"],
                right_table=rt,
                right_source_id=rrow["source_id"],
                recorded_on=row["recorded_at"],
                band="review" if reasons else "auto",
                reason="; ".join(reasons),
                p_em=float(res["p_em"][res["code"][i]]),
                p_fallback=float(res["p_fb"][res["code"][i]]),
                p_used=float(res["p1"][i]),
                estimator=res["fit"]["estimator"],
                margin=float(margin[i]),
                pattern="".join(map(str, pat)),
                deal_conflict=dl == 2,
                deal_missing=dl == 1,
                carrier=side,
            )
        )
    return links, unlinked


def assign_payments(rec: dict, cfg: dict, p4: Problem, res4: dict) -> tuple:
    """L4: each payment is assigned to a set of OPEN postings whose amounts sum to it (meet in the middle, cap from config)."""
    lk = cfg["linkage"]
    cap, nsol = int(lk["subset_sum_cap"]), int(lk["subset_solutions_counted"])
    pay, ep = rec["payments"], rec["postings"]
    consumed: set = set()
    links, unlinked, stats = [], [], Counter()
    lo_b, hi_b = p4.band
    centre = (lo_b + hi_b) / 2
    l_name, r_name = p4.l_name, p4.r_name

    def level_code(i, j):
        k = int(_deal_level(p4.l_deal[i : i + 1], p4.r_deal[j : j + 1])[0, 0])
        return fs.codes_from_levels([np.array([0]), np.array([0]), np.array([0]), np.array([k])], p4.levels)[0], k

    def make(i, members, share, ambiguous, subset_note, reasons_extra):
        lrow = pay.iloc[i]
        diag, conf, miss = [], False, False
        for j in members:
            code, k = level_code(i, j)
            diag.append((res4["p_em"][code], res4["p_fb"][code], res4["p_used"][code]))
            conf |= k == 2
            miss |= k == 1
        pe, pf, pu = min(d[0] for d in diag), min(d[1] for d in diag), min(d[2] for d in diag)
        reasons = (
            list(reasons_extra)
            + (["the deal id conflicts with a linked posting"] if conf else [])
            + (["two different sets of postings give the same amount"] if ambiguous else [])
        )
        out = []
        for j in members:
            rrow = ep.iloc[j]
            side, row = _later(lrow, rrow)
            out.append(
                _link(
                    "L4",
                    lrow,
                    rrow,
                    left_table="bank_statements",
                    left_source_id=lrow["source_id"],
                    right_table="erp_accounting",
                    right_source_id=rrow["source_id"],
                    recorded_on=row["recorded_at"],
                    band="review" if reasons else "auto",
                    reason="; ".join(reasons),
                    p_em=float(pe),
                    p_fallback=float(pf),
                    p_used=float(pu),
                    estimator=res4["fit"]["estimator"],
                    margin=None,
                    pattern="0" + "0" + "0" + str(1 if miss else (2 if conf else 0)),
                    deal_conflict=conf,
                    deal_missing=miss,
                    share=share,
                    subset_size=len(members),
                    ambiguous=ambiguous,
                    carrier=side,
                )
            )
        return out

    unsolved = []
    for i in range(len(pay)):
        cand = [
            j
            for j in range(len(ep))
            if j not in consumed
            and l_name[i] == r_name[j]
            and p4.l_ccy[i] == p4.r_ccy[j]
            and lo_b <= (p4.left_date[i] - p4.right_date[j]) <= hi_b
            and p4.r_cents[j] <= p4.l_cents[i]
        ]
        stats["max_candidates"] = max(stats["max_candidates"], len(cand))
        cand, cut = truncate_nearest(cand, [abs((p4.left_date[i] - p4.right_date[j]) - centre) for j in cand], cap)
        stats["cap_hits_single"] += int(cut)
        sols = subset_sum([int(p4.r_cents[j]) for j in cand], int(p4.l_cents[i]), nsol) if cand else []
        if not sols:
            unsolved.append(i)
            continue
        members = [cand[k] for k in sols[0]]
        amb = len(sols) > 1
        stats["ambiguous"] += int(amb)
        stats["single" if len(members) == 1 else "multi"] += 1
        links.extend(make(i, members, 1.0, amb, "", []))
        if not amb:
            consumed.update(members)
    # a part of a split: two unsolved payments of one party and currency whose SUM equals a set of open postings
    used: set = set()
    for a in unsolved:
        if a in used:
            continue
        found = []
        for b in unsolved:
            if b <= a or b in used or l_name[a] != l_name[b] or p4.l_ccy[a] != p4.l_ccy[b]:
                continue
            tgt = int(p4.l_cents[a] + p4.l_cents[b])
            earlier = np.fmin(p4.left_date[a], p4.left_date[b])
            cand = [
                j
                for j in range(len(ep))
                if j not in consumed
                and l_name[a] == r_name[j]
                and p4.l_ccy[a] == p4.r_ccy[j]
                and lo_b <= (earlier - p4.right_date[j]) <= hi_b
                and p4.r_cents[j] <= tgt
            ]
            cand, cut = truncate_nearest(cand, [abs((earlier - p4.right_date[j]) - centre) for j in cand], cap)
            stats["cap_hits_split"] += int(cut)
            sols = subset_sum([int(p4.r_cents[j]) for j in cand], tgt, nsol) if cand else []
            if sols:
                found.append((b, [cand[k] for k in sols[0]], len(sols) > 1, tgt))
        if found:
            b, members, amb, tgt = found[0]
            amb = amb or len(found) > 1
            stats["split"] += 2
            stats["ambiguous"] += int(amb)
            for idx in (a, b):
                share = float(p4.l_cents[idx]) / tgt
                links.extend(make(idx, members, share, amb, "split", ["a part of a split payment"] if False else []))
            if not amb:
                consumed.update(members)
                used.update([a, b])
            else:
                used.update([a, b])
        else:
            pass
    for i in unsolved:
        if i not in used:
            unlinked.append(
                {
                    "link_type": "L4",
                    "table": "bank_statements",
                    "source_id": pay.iloc[i]["source_id"],
                    "record": pay.iloc[i]["rec_key"],
                    "recorded_at": pay.iloc[i]["recorded_at"],
                    "reason": "no set of open postings, and no split pair, sums to this payment",
                }
            )
            stats["unexplained"] += 1
    return links, unlinked, dict(stats)


def split_settlements(p6: Problem, res6: dict, links: list, unlinked: list) -> tuple:
    """L6 partial receipts: settlements the exact pass left unlinked are taken in pairs (same party and direction) whose SUM
equals a set of
    OPEN trade lines (not already linked), by meet-in-the-middle with the same cap; a single settlement may also equal the sum
    of several open
    lines. Candidate logic only: no frozen number changes. Returns (new links, still-unlinked records, counts)."""
    cfg = p6.cfg
    lk = cfg["linkage"]
    cap, nsol = int(lk["subset_sum_cap"]), int(lk["subset_solutions_counted"])
    lo_b, hi_b = p6.band
    centre = (lo_b + hi_b) / 2
    left, right = p6.left, p6.right
    idx_of = {k: i for i, k in enumerate(left["rec_key"])}
    taken = {x["right_record"] for x in links if not x["inherited"]}
    todo = sorted(
        (idx_of[u["record"]] for u in unlinked if u["link_type"] == "L6" and u["record"] in idx_of),
        key=lambda i: (np.nan_to_num(p6.left_date[i], nan=1e18), i),
    )
    stats = Counter()
    new_links: list = []
    done: set = set()
    r_key = right["rec_key"].to_numpy(dtype=object)  # row access by position in a loop cost 2400 s on one world (log row 44)
    t_start = time.perf_counter()
    limit_s = float(lk.get("work_limit_seconds", 0) or 0)

    def over_limit() -> bool:
        """Stage-level work limit (config linkage.work_limit_seconds, 0 = off): when it is passed the search stops, the
        remaining settlements stay unlinked and the stage reports `work_limit_hit`. Never an exception, never a hang."""
        if limit_s and time.perf_counter() - t_start > limit_s:
            stats["work_limit_hit"] = 1
            return True
        return False

    def open_candidates(i_party, earlier, target):
        cand = [
            j
            for j in range(len(right))
            if r_key[j] not in taken
            and p6.r_name[j] == i_party
            and lo_b <= (earlier - p6.right_date[j]) <= hi_b
            and p6.r_cents[j] <= target
        ]
        stats["max_candidates"] = max(stats["max_candidates"], len(cand))
        return truncate_nearest(cand, [abs((earlier - p6.right_date[j]) - centre) for j in cand], cap)

    def make(members_left, shares, members_right, ambiguous, extra_reason):
        for i, share in zip(members_left, shares):
            lrow = left.iloc[i]
            diag = []
            for j in members_right:
                k = int(_deal_level(p6.l_deal[i : i + 1], p6.r_deal[j : j + 1])[0, 0])
                code = fs.codes_from_levels([np.array([0]), np.array([0]), np.array([0]), np.array([k])], p6.levels)[0]
                diag.append((res6["p_em"][code], res6["p_fb"][code], res6["p_used"][code], k))
            conflict = any(d[3] == 2 for d in diag)
            missing = any(d[3] == 1 for d in diag)
            reasons = (
                ([extra_reason] if extra_reason else [])
                + (["the deal id conflicts with a linked trade line"] if conflict else [])
                + (["two different sets of trade lines give the same amount"] if ambiguous else [])
            )
            for j, d in zip(members_right, diag):
                rrow = right.iloc[j]
                side, row = _later(lrow, rrow)
                new_links.append(
                    _link(
                        "L6",
                        lrow,
                        rrow,
                        left_table="bank_statements",
                        left_source_id=lrow["source_id"],
                        right_table="ctrm_etrm_trades",
                        right_source_id=rrow["source_id"],
                        recorded_on=row["recorded_at"],
                        band="review" if reasons else "auto",
                        reason="; ".join(reasons),
                        p_em=float(min(x[0] for x in diag)),
                        p_fallback=float(min(x[1] for x in diag)),
                        p_used=float(min(x[2] for x in diag)),
                        estimator=res6["fit"]["estimator"],
                        margin=None,
                        pattern="000" + ("1" if missing else "2" if conflict else "0"),
                        deal_conflict=conflict,
                        deal_missing=missing,
                        share=float(share),
                        subset_size=len(members_right),
                        ambiguous=ambiguous,
                        carrier=side,
                    )
                )

    # a single settlement equal to the sum of several open trade lines
    for i in todo:
        if over_limit():
            break
        cand, cut = open_candidates(p6.l_name[i], p6.left_date[i], int(p6.l_cents[i]))
        stats["cap_hits_single"] += int(cut)
        sols = subset_sum([int(p6.r_cents[j]) for j in cand], int(p6.l_cents[i]), nsol) if len(cand) > 1 else []
        sols = [s for s in sols if len(s) > 1]
        if sols:
            members = [cand[k] for k in sols[0]]
            amb = len(sols) > 1
            make([i], [1.0], members, amb, "")
            stats["multi"] += 1
            stats["ambiguous"] += int(amb)
            done.add(i)
            if not amb:
                taken.update(r_key[j] for j in members)
    # a part of a split: two unlinked settlements of one party and direction whose SUM equals a set of open trade lines
    for a in todo:
        if a in done:
            continue
        if over_limit():
            break
        found = []
        for b in todo:
            if b <= a or b in done or p6.l_name[a] != p6.l_name[b]:
                continue
            tgt = int(p6.l_cents[a] + p6.l_cents[b])
            cand, cut = open_candidates(p6.l_name[a], np.fmin(p6.left_date[a], p6.left_date[b]), tgt)
            stats["cap_hits_split"] += int(cut)
            sols = subset_sum([int(p6.r_cents[j]) for j in cand], tgt, nsol) if cand else []
            if sols:
                found.append((b, [cand[k] for k in sols[0]], len(sols) > 1, tgt))
        if found:
            b, members, amb, tgt = found[0]
            amb = amb or len(found) > 1
            make([a, b], [p6.l_cents[a] / tgt, p6.l_cents[b] / tgt], members, amb, "")
            stats["split"] += 2
            stats["ambiguous"] += int(amb)
            done.update([a, b])
            if not amb:
                taken.update(r_key[j] for j in members)
    still = [u for u in unlinked if not (u["link_type"] == "L6" and u["record"] in idx_of and idx_of[u["record"]] in done)]
    stats["unexplained"] = sum(1 for u in still if u["link_type"] == "L6")
    return new_links, still, dict(stats)


def _all_unlinked(ltype: str, left: pd.DataFrame, table: str) -> list:
    """Every left record is unlinked when the other side is empty (in a daily run: the counterpart may be outside the window)."""
    return [
        {
            "link_type": ltype,
            "table": table,
            "source_id": r["source_id"],
            "record": r["rec_key"],
            "recorded_at": r["recorded_at"],
            "reason": "no candidate records at all on the other side",
        }
        for _, r in left.iterrows()
    ]


def inherit_links(std: dict, rec: dict, links: list) -> list:
    """A duplicate (exact or near) of a row inherits the links of the record its original belongs to."""
    by_rec: dict = {}
    for k, lnk in enumerate(links):
        by_rec.setdefault(lnk["left_record"], []).append((k, "left"))
        by_rec.setdefault(lnk["right_record"], []).append((k, "right"))
    out = []
    for table, df in std.items():
        if table not in rec["row_to_record"] or "dq_dup_of" not in df.columns:
            continue
        dups = df[(~df["dq_use"]) & (df["dq_dup_of"] != "")]
        if dups.empty:
            continue
        by_key = df.set_index("row_key")["source_id"].to_dict()
        for _, d in dups.iterrows():
            orig = by_key.get(d["dq_dup_of"])
            record = rec["row_to_record"][table].get(orig) if orig else None
            for k, side in by_rec.get(record, []):
                src = dict(links[k])
                src.update(
                    {
                        "inherited": True,
                        "inherited_from": links[k]["link_id"],
                        "recorded_on": d["recorded_at"],
                        f"{side}_source_id": d["source_id"],
                        "carrier": side,
                        "link_id": links[k]["link_id"] + "|dup|" + d["source_id"],
                    }
                )
                out.append(src)
    return out


def run_linkage(std: dict, cfg: dict, ledger, queue, fx_table: pd.DataFrame, delta_day=None, window_start=None) -> dict:
    """Link records across the cleaned tables. Reads std (never writes it). Returns {'links', 'unlinked', 'summary'}."""
    rec = build_records(std)
    lk = cfg["linkage"]
    all_links, all_unlinked, summary = [], [], {}
    specs = [
        ("L3", lambda: L3(rec["lines"], rec["postings"], cfg, fx_table), ("invoice_settlement", "erp_accounting")),
        ("L6", lambda: L6(rec["settlements"], rec["trades"], cfg), ("bank_statements", "ctrm_etrm_trades")),
        ("L1", lambda: L1(rec["trades"], rec["voyages"], cfg), ("ctrm_etrm_trades", "terminal_events")),
    ]
    bands = {}
    for name, make_problem, tables in specs:
        p = make_problem()
        if len(p.left) == 0 or len(p.right) == 0:
            summary[name] = {"left_records": len(p.left), "right_records": len(p.right), "note": "nothing to link"}
            bands[name] = (0, 60)  # no band could be learned: the widest default, so the window check is cautious
            all_unlinked += _all_unlinked(name, p.left, tables[0])
            continue
        learn_band(p)
        p.prepare()
        res = score(p)
        links, unlinked = form_pair_links(p, res, tables)
        extra = None
        if name == "L6":
            more, unlinked, extra = split_settlements(p, res, links, unlinked)
            links = links + more
        all_links += links
        all_unlinked += unlinked
        bands[name] = p.band
        summary[name] = _type_summary(p, res, links, unlinked)
        if extra is not None:
            summary[name]["assignment"] = extra
            summary[name]["subset_sum_cap"] = int(lk["subset_sum_cap"])
            summary[name]["cap_hits"] = extra.get("cap_hits_single", 0) + extra.get("cap_hits_split", 0)
            summary[name]["work_limit_hit"] = bool(extra.get("work_limit_hit", 0))
        if name == "L3":
            summary[name]["fx"] = p.fx_info
    pay, ep = rec["payments"], rec["postings"]
    if len(pay) and not len(ep):
        bands["L4"] = (0, 60)
        all_unlinked += _all_unlinked("L4", pay, "bank_statements")
        summary["L4"] = {"left_records": len(pay), "right_records": 0, "note": "no ERP postings in the loaded data"}
    if len(pay) and len(ep):
        p4 = L4Pairs(pay, ep, cfg)
        learn_band(p4)
        res4 = score(p4)
        l4, un4, st = assign_payments(rec, cfg, p4, res4)
        all_links += l4
        all_unlinked += un4
        bands["L4"] = p4.band
        s4 = _type_summary(p4, res4, l4, un4)
        s4["assignment"] = st
        s4["subset_sum_cap"] = int(lk["subset_sum_cap"])
        s4["cap_hits"] = st.get("cap_hits_single", 0) + st.get("cap_hits_split", 0)
        summary["L4"] = s4
    inherited = inherit_links(std, rec, all_links)
    # records that could have a counterpart older than the loaded window
    if delta_day is not None and window_start is not None:
        ws = np.datetime64(window_start, "D").astype("int64")
        for u in all_unlinked:
            reach = max(abs(bands.get(u["link_type"], (0, 0))[0]), abs(bands.get(u["link_type"], (0, 0))[1]))
            rec_day = np.datetime64(pd.Timestamp(u["recorded_at"]).date(), "D").astype("int64")
            u["outside_window_possible"] = bool(u["recorded_at"] == delta_day and rec_day - reach < ws)
    for u in all_unlinked:
        u.setdefault("outside_window_possible", False)
    links_df = (
        pd.DataFrame(all_links + inherited, columns=LINK_COLUMNS + ["carrier"])
        if (all_links or inherited)
        else pd.DataFrame(columns=LINK_COLUMNS + ["carrier"])
    )
    summary["inherited_links"] = len(inherited)
    summary["work_limit_hit"] = bool(summary.get("L6", {}).get("work_limit_hit", False))
    summary["outside_window_possible"] = int(sum(u["outside_window_possible"] for u in all_unlinked))
    _emit(links_df, all_unlinked, rec, std, ledger, queue)
    return {"links": links_df, "unlinked": pd.DataFrame(all_unlinked), "summary": summary}


def _type_summary(p: Problem, res: dict, links: list, unlinked: list) -> dict:
    fit = res["fit"]
    own = [x for x in links if not x["inherited"]]
    # one entry per LEFT record: a payment linked to three postings is one link, not three
    per = {}
    for x in own:
        per[x["left_record"]] = "review" if (per.get(x["left_record"]) == "review" or x["band"] == "review") else "auto"
    return {
        "left_records": len(p.left),
        "right_records": len(p.right),
        "pairs": res["pairs"],
        "seconds": round(res["seconds"], 3),
        "estimator": fit["estimator"],
        "estimator_why": fit["why"],
        "em_implied_links": round(float(fit["implied_links"]), 1),
        "em_ratio": round(float(fit["ratio"]), 3),
        "lag_band": list(p.band),
        "lag_band_learned": p.band_learned,
        "auto": sum(v == "auto" for v in per.values()),
        "review": sum(v == "review" for v in per.values()),
        "unlinked": len(unlinked),
    }


def _emit(links: pd.DataFrame, unlinked: list, rec: dict, std: dict, ledger, queue) -> None:
    """One ledger row per link (action "link": it changes no value) and a review item for every REVIEW link and every unlinked
    payment."""
    if len(links):
        key_of = {t: df.set_index("source_id")["row_key"].to_dict() for t, df in std.items() if "row_key" in df.columns}
        for lnk in links.itertuples(index=False):
            side = lnk.carrier
            table = lnk.left_table if side == "left" else lnk.right_table
            sid = lnk.left_source_id if side == "left" else lnk.right_source_id
            other = lnk.right_record if side == "left" else lnk.left_record
            ev = {
                "link_type": lnk.link_type,
                "band": lnk.band,
                "left_record": lnk.left_record,
                "right_record": lnk.right_record,
                "p_em": lnk.p_em,
                "p_fallback": lnk.p_fallback,
                "estimator": lnk.estimator,
                "margin": lnk.margin,
                "pattern": lnk.pattern,
                "share": lnk.share,
                "subset_size": lnk.subset_size,
                "ambiguous": bool(lnk.ambiguous),
                "inherited": bool(lnk.inherited),
                "reason": lnk.reason,
            }
            ledger.add(
                table,
                sid,
                key_of.get(table, {}).get(sid, ""),
                f"link:{lnk.link_type}",
                "",
                other,
                "link" if lnk.band == "auto" else "flag",
                f"link.{lnk.link_type}",
                float(lnk.p_used),
                ev,
            )
            if lnk.band == "review" and not lnk.inherited:
                queue.add(
                    "link",
                    table,
                    sid,
                    f"link:{lnk.link_type}",
                    "",
                    other,
                    lnk.reason or "ambiguous link",
                    float(lnk.p_used),
                    0.0,
                    ev,
                )
    for u in unlinked:
        if u["link_type"] in ("L4", "L6"):
            queue.add(
                "unlinked",
                u["table"],
                u["source_id"],
                f"link:{u['link_type']}",
                "",
                "",
                u["reason"],
                0.0,
                0.0,
                {"link_type": u["link_type"], "outside_window_possible": u["outside_window_possible"]},
            )
