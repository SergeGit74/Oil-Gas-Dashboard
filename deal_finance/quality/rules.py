"""S2: field-level repair and detection rules that need no identifier resolution or matching.

Each rule changes a value only above its confidence threshold, and every change or flag is a ledger row. A flagged
value is kept and usually queued with the value the evidence suggests. Evidence comes only from the data, the
market_assumptions layer and the config. Rules that need linked records (a scale slip in a quantity checked against the
terminal, a missing event time, a status contradiction) are added with the identifier and linkage stages; here they
only flag.
"""
from __future__ import annotations

from collections import Counter

import numpy as np
import pandas as pd

from deal_finance.assumptions import market_assumptions as ma
from deal_finance.quality.ledger import Ledger
from deal_finance.quality.review import ReviewQueue
from deal_finance.quality.standardise import cell_text
from deal_finance.schemas.names import normalize_name

PRICE = "price_feeds"
NON_NEGATIVE = {"ctrm_etrm_trades": ["quantity_mt", "price_usd_mt"], "erp_accounting": ["amount"],
                "invoice_settlement": ["quantity", "rate", "amount_usd", "contract_rate"], "bank_statements": ["amount"],
                "terminal_events": ["quantity_mt"], PRICE: ["price_usd_bbl_or_mt"]}


class Ctx:
    def __init__(self, std: dict, cfg: dict, ledger: Ledger, queue: ReviewQueue):
        self.std, self.cfg, self.ledger, self.queue = std, cfg, ledger, queue
        self.conf = cfg["confidence"]

    def use(self, table: str) -> pd.DataFrame:
        df = self.std[table]
        return df[df["dq_use"]]

    def set(self, table: str, idx, field: str, new, rule: str, conf: float, evidence=None, action: str = "repair") -> None:
        """Change a cell and record it. `before` is the value as it stands now (the previous stage's result)."""
        df = self.std[table]
        before = df.at[idx, field]
        df.at[idx, field] = new
        self.ledger.add(table, df.at[idx, "source_id"], df.at[idx, "row_key"], field, cell_text(before), cell_text(new),
                        action, rule, conf, evidence)

    def flag(self, table: str, idx, field: str, rule: str, conf: float, evidence=None, proposed=None,
             queue_kind: str | None = None, reason: str = "", priority: float = 0.0) -> None:
        df = self.std[table]
        cur = df.at[idx, field] if field in df.columns else ""
        self.ledger.add(table, df.at[idx, "source_id"], df.at[idx, "row_key"], field, cell_text(cur), cell_text(cur),
                        "flag", rule, conf, {**(evidence or {}), "proposed": cell_text(proposed)})
        flags = df.at[idx, "dq_flags"]
        df.at[idx, "dq_flags"] = (flags + ";" if flags else "") + f"{field}:{rule}"
        if queue_kind:
            self.queue.add(queue_kind, table, df.at[idx, "source_id"], field, cell_text(cur), cell_text(proposed), reason, conf,
                           priority, evidence)


# ---- duplicates --------------------------------------------------------------------------------------------------------

def rule_dedupe(c: Ctx) -> None:
    """A row identical to an earlier row of the same drop (ignoring case and spacing) is a duplicate: kept, marked, not used."""
    for table, df in c.std.items():
        cols = [x for x in df.columns if x not in ("source_system", "source_filename", "source_row", "source_id", "row_key",
                                                   "dq_flags", "dq_dup_of", "dq_use", "drop_kind")]
        seen = {}
        for idx, rec in df[cols].iterrows():
            key = tuple(str(v).lower().strip() if not isinstance(v, float) else v for v in rec)
            first = seen.setdefault(key, idx)
            if first == idx:
                continue
            kind = "exact" if all(str(df.at[first, k]) == str(df.at[idx, k]) for k in cols) else "near"
            df.at[idx, "dq_dup_of"] = df.at[first, "row_key"]
            df.at[idx, "dq_use"] = False
            c.ledger.add(table, df.at[idx, "source_id"], df.at[idx, "row_key"], "*", "", "", "flag", f"dedupe.{kind}",
                         c.conf["dedupe"], {"duplicate_of": df.at[first, "source_id"]})


# ---- units, benchmark, period, precision, window -------------------------------------------------------------------------

def native_unit_by_benchmark() -> dict:
    cfg = ma.assumptions()
    out = {v["benchmark"]: v["unit"] for v in cfg["benchmarks"].values()}
    out[cfg["crude_reference"]["benchmark"]] = cfg["crude_reference"]["unit"]
    return out


def benchmark_for_product() -> dict:
    cfg = ma.assumptions()
    out = {p: v["benchmark"] for p, v in cfg["benchmarks"].items()}
    out["Crude Oil"] = cfg["crude_reference"]["benchmark"]
    return out


def rule_price_benchmark(c: Ctx) -> None:
    """An UNKNOWN or blank benchmark is read from the product (the benchmark map of the market-assumptions layer)."""
    df = c.std[PRICE]
    by_product = benchmark_for_product()
    for idx in df.index[df["benchmark"].isin(["UNKNOWN", ""])]:
        product = df.at[idx, "product"]
        if product in by_product:
            c.set(PRICE, idx, "benchmark", by_product[product], "rule.benchmark", c.conf["benchmark"], {"product": product})
        else:
            c.flag(PRICE, idx, "benchmark", "rule.benchmark", 0.0, {"product": product}, None, "benchmark",
                   "benchmark unknown and the product is not in the benchmark map")


def rule_price_unit(c: Ctx) -> None:
    """A benchmark is quoted in one unit (market-assumptions layer); a row with the other label is a label error; the
    value stays."""
    df = c.std[PRICE]
    native = native_unit_by_benchmark()
    for idx in df.index:
        want = native.get(df.at[idx, "benchmark"])
        if want and df.at[idx, "unit"] != want:
            c.set(PRICE, idx, "unit", want, "rule.unit_price", c.conf["unit"], {"benchmark": df.at[idx, "benchmark"]})


def rule_invoice_unit(c: Ctx) -> None:
    """Each service is billed in one unit; where most rows of a service agree, a row with another unit is a label error."""
    df = c.std["invoice_settlement"]
    use = df[df["dq_use"]]
    for service, grp in use.groupby("service"):
        counts = Counter(grp["unit"])
        unit, n = counts.most_common(1)[0]
        share = n / len(grp)
        if share < c.cfg["units"]["majority_floor"]:
            continue
        # the majority comes from the rows in use; the label is corrected on every row of the service, copies included
        for idx in df.index[(df["service"] == service) & (df["unit"] != unit)]:
            c.set("invoice_settlement", idx, "unit", unit, "rule.unit_invoice", min(c.conf["unit"], share),
                  {"service": service, "majority_share": round(share, 3), "rows": len(grp)})


def rule_period(c: Ctx) -> None:
    """ERP period = month of the posting date."""
    df = c.std["erp_accounting"]
    for idx, d in df["posting_date"].items():
        if d is None or d is pd.NaT:
            continue
        want = d.strftime("%Y-%m")
        if df.at[idx, "period"] != want:
            c.set("erp_accounting", idx, "period", want, "rule.period", c.conf["period"], {"posting_date": d.isoformat()})


def rule_precision(c: Ctx) -> None:
    tol = float(c.cfg["precision"]["tolerance"])
    for table, cols in c.cfg["precision"].items():
        if table == "tolerance" or table not in c.std:
            continue
        df = c.std[table]
        for col, places in cols.items():
            vals = df[col]
            rounded = vals.round(places)
            noisy = (vals != rounded) & ((vals - rounded).abs() <= tol) & vals.notna()
            for idx in df.index[noisy]:
                c.set(table, idx, col, float(rounded[idx]), "rule.precision", c.conf["standardise"], {"places": places})


def rule_window(c: Ctx) -> None:
    df = c.std["ctrm_etrm_trades"]
    for idx in df.index:
        a, b = df.at[idx, "pricing_start"], df.at[idx, "pricing_end"]
        if a is not None and b is not None and a is not pd.NaT and b is not pd.NaT and b < a:
            c.set("ctrm_etrm_trades", idx, "pricing_start", b, "rule.window", c.conf["window"], {"swapped_with": "pricing_end"})
            c.set("ctrm_etrm_trades", idx, "pricing_end", a, "rule.window", c.conf["window"], {"swapped_with": "pricing_start"})


# ---- scale and sign ------------------------------------------------------------------------------------------------------

def _band(c: Ctx):
    lo, hi = c.cfg["scale"]["ratio_band"]
    return float(lo), float(hi)


def _direction(ratio: float, lo: float, hi: float):
    """'high' if the value looks 1000x too big, 'low' if 1000x too small, else None."""
    if lo <= ratio <= hi:
        return "high"
    if 1 / hi <= ratio <= 1 / lo:
        return "low"
    return None


def _market_level(c: Ctx, commodity: str, day) -> float | None:
    """Median price-feed level for a commodity's benchmark within a week of a date (the second evidence for a trade price)."""
    bench = benchmark_for_product().get(commodity)
    px = c.use(PRICE)
    if bench is None or day is None or day is pd.NaT:
        return None
    sub = px[(px["benchmark"] == bench) & (px["curve_month"] == "M+0") & (px["price_usd_bbl_or_mt"] > 0)]
    sub = sub[(pd.to_datetime(sub["timestamp"]) - pd.Timestamp(day)).abs() <= pd.Timedelta(days=7)]
    return float(sub["price_usd_bbl_or_mt"].median()) if len(sub) >= 3 else None


def rule_scale(c: Ctx) -> None:
    """A value about 1000 times its group's usual level is a scale slip. With a second, independent piece of evidence the value is
    corrected; with one it is flagged and queued with the corrected value proposed."""
    q_lo, q_hi = (float(x) for x in c.cfg["scale"]["quantiles"])
    margin = float(c.cfg["scale"]["outside_margin"])
    min_group = int(c.cfg["scale"]["min_group"])
    for table, specs in c.cfg["scale"]["groups"].items():
        df = c.std[table]
        for field, group_cols in specs:
            use = c.use(table)
            pos = use[use[field] > 0]
            groups = pos.groupby(group_cols) if group_cols else [((), pos)]
            # pandas 3 yields a one-column group key as a 1-tuple; the lookup below uses the bare value, so unwrap it here
            members = {(key[0] if isinstance(key, tuple) and len(key) == 1 else key): g[field].to_numpy(dtype=float)
                       for key, g in groups if len(g) >= min_group}
            if not members:
                continue
            for idx in df.index:
                v = df.at[idx, field]
                if not (v > 0):
                    continue
                key = tuple(df.at[idx, g] for g in group_cols) if group_cols else ()
                key = key[0] if len(key) == 1 else key
                if key not in members:
                    continue
                values = members[key]
                median = float(np.median(values))
                if not (v > 5 * median or v < median / 5):             # cheap screen: only a clearly extreme value is examined
                    continue
                # the group's usual range WITHOUT the value under test (a thousandfold value would stretch its own range)
                others = np.delete(values, int(np.argmin(np.abs(values - v))))
                low, high = (float(x) for x in np.quantile(others, [q_lo, q_hi]))
                if v > margin * high and low <= v / 1000.0 <= high:
                    direction = "high"
                elif v < low / margin and low <= v * 1000.0 <= high:
                    direction = "low"
                else:
                    continue
                proposed = v / 1000.0 if direction == "high" else v * 1000.0
                agree = _second_evidence(c, table, field, idx, v, direction)
                spread = high / low if low > 0 else float("inf")
                if not agree and spread > float(c.cfg["scale"]["single_evidence_max_spread"]):
                    continue
                if direction == "low" and not agree and spread > float(c.cfg["scale"]["low_max_spread"]):
                    continue
                ev = {"group": str(key), "group_range": [low, high], "group_median": median, "direction": direction,
                      "second_evidence": agree}
                if agree:
                    c.set(table, idx, field, proposed, "rule.scale", c.conf["scale_two_evidence"], ev)
                else:
                    c.flag(table, idx, field, "rule.scale", c.conf["scale_one_evidence"], ev, proposed, "scale",
                           "about 1000 times the group's usual level; one piece of evidence only", abs(v))


def _second_evidence(c: Ctx, table: str, field: str, idx, v: float, direction: str) -> str | None:
    df = c.std[table]
    lo, hi = _band(c)
    if table == "invoice_settlement" and field in ("amount_usd", "quantity"):
        q, r, a = df.at[idx, "quantity"], df.at[idx, "rate"], df.at[idx, "amount_usd"]
        if q and r and a and q > 0 and r > 0 and a > 0:
            ratio = a / (q * r) if field == "amount_usd" else (q * r) / a
            if _direction(ratio, lo, hi) == direction:
                return "amount vs quantity x rate"
    if table == "ctrm_etrm_trades" and field == "price_usd_mt":
        level = _market_level(c, df.at[idx, "commodity"], df.at[idx, "trade_date"])
        if level and _direction(v / level, lo, hi) == direction:
            return "price feed level for the commodity"
    if table == PRICE:
        n = int(c.cfg["scale"]["neighbour_days"])
        same = df[(df["benchmark"] == df.at[idx, "benchmark"]) & (df["curve_month"] == df.at[idx, "curve_month"]) & df["dq_use"]]
        same = same[same.index != idx]
        if len(same) >= 3:
            same = same.assign(_d=pd.to_datetime(same["timestamp"])).sort_values("_d")
            at = int(np.searchsorted(same["_d"].to_numpy(), np.datetime64(pd.Timestamp(df.at[idx, "timestamp"]))))
            near = same[field].iloc[max(0, at - n):at + n]
            if len(near) >= 2 and _direction(v / float(near.median()), lo, hi) == direction:
                return "neighbouring days of the same benchmark"
    return None


def rule_sign(c: Ctx) -> None:
    """A negative quantity, price or amount: these fields are positive (reversals use the debit/credit flag, not the sign)."""
    for table, cols in NON_NEGATIVE.items():
        df = c.std[table]
        for col in cols:
            for idx in df.index[df[col] < 0]:
                v = df.at[idx, col]
                proposed = -v
                evidence = {}
                if table == "invoice_settlement" and col == "amount_usd":
                    q, r = df.at[idx, "quantity"], df.at[idx, "rate"]
                    if q > 0 and r > 0 and abs(proposed / (q * r) - 1) < 0.30:
                        evidence = {"second_evidence": "amount vs quantity x rate"}
                if evidence:
                    c.set(table, idx, col, proposed, "rule.sign", c.conf["scale_two_evidence"], evidence)
                else:
                    c.flag(table, idx, col, "rule.sign", c.conf["sign_one_evidence"], {}, proposed, "sign",
                           "negative where only positive values occur", abs(v))


# ---- labels and flags -------------------------------------------------------------------------------------------------------

def rule_internal_snapshot(c: Ctx) -> None:
    """An internal snapshot cannot be an official assessment: the label is weakened to 'Unverified' (the true label
    is unknowable)."""
    df = c.std[PRICE]
    for idx in df.index[(df["source"] == "Internal snapshot") & (df["assessment_type"] == "Official")]:
        c.set(PRICE, idx, "assessment_type", "Unverified", "rule.snapshot", c.conf["snapshot"], {"source": "Internal snapshot"},
              action="downgrade")


def rule_quality_flag(c: Ctx) -> None:
    df = c.std[PRICE]
    for idx in df.index[df["quality_flag"] == "MISSING"]:
        c.flag(PRICE, idx, "quality_flag", "rule.quality_flag", 1.0, {"note": "the true flag cannot be recovered from the data"})


def rule_terminal(c: Ctx) -> None:
    df = c.std["terminal_events"]
    for idx in df.index[df["actual_operation_hr"] < 0]:
        v = df.at[idx, "actual_operation_hr"]
        c.flag("terminal_events", idx, "actual_operation_hr", "rule.negative_hours", c.conf["sign_one_evidence"], {}, -v,
               "negative_hours", "negative operation hours", abs(v))
    for idx in df.index[df["event_time"].isna()]:
        c.flag("terminal_events", idx, "event_time", "rule.blank_time", 0.0, {"note": "estimated later from the voyage's events"},
               None, "blank_time", "event time is blank")


def rule_account_currency(c: Ctx) -> None:
    """A bank line whose account currency differs from its currency: decide which field is wrong from the counterparty's billing
    currency (the majority among consistent lines). Nothing is derived from the account in S1."""
    df = c.std["bank_statements"]
    if df.empty:
        return
    use = df[df["dq_use"]]
    ok = use[use["account"].astype(str).str[:3] == use["currency"]]
    norm = lambda s: " ".join(normalize_name(s))  # noqa: E731
    by_cp = {}
    for cp, g in ok.groupby(ok["counterparty"].map(norm)):
        counts = Counter(g["currency"])
        ccy, n = counts.most_common(1)[0]
        if len(g) >= c.cfg["account_currency"]["min_rows"] and n / len(g) >= c.cfg["account_currency"]["majority_floor"]:
            by_cp[cp] = ccy
    account_of = {ccy: Counter(g["account"]).most_common(1)[0][0] for ccy, g in ok.groupby("currency")}
    for idx in df.index[df["account"].astype(str).str[:3] != df["currency"]]:
        acct_ccy, ccy = df.at[idx, "account"][:3], df.at[idx, "currency"]
        billing = by_cp.get(norm(df.at[idx, "counterparty"]))
        ev = {"counterparty_billing_currency": billing, "account_currency": acct_ccy, "currency": ccy}
        if billing == ccy and ccy in account_of:
            c.set("bank_statements", idx, "account", account_of[ccy], "rule.account_ccy", c.conf["account_currency"], ev)
        elif billing == acct_ccy:
            # the currency column says what the amount IS; changing it changes its meaning, so it is never changed automatically
            c.flag("bank_statements", idx, "currency", "rule.account_ccy", 0.0, ev, acct_ccy, "account_currency",
                   "the counterparty bills in the account's currency, not the line's: the currency column is the suspect",
                   abs(float(df.at[idx, "amount"] or 0)))
        else:
            c.flag("bank_statements", idx, "account", "rule.account_ccy", 0.0, ev, None, "account_currency",
                   "account and currency disagree and the counterparty's billing currency does not settle it",
                   abs(float(df.at[idx, "amount"] or 0)))


ALL_RULES = [rule_dedupe, rule_price_benchmark, rule_price_unit, rule_invoice_unit, rule_period, rule_precision, rule_window,
             rule_scale, rule_sign, rule_internal_snapshot, rule_quality_flag, rule_terminal, rule_account_currency]


def run_rules(std: dict, cfg: dict, ledger: Ledger, queue: ReviewQueue) -> Ctx:
    c = Ctx(std, cfg, ledger, queue)
    for rule in ALL_RULES:
        rule(c)
    return c

