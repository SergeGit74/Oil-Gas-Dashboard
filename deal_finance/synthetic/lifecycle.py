"""One deal's life, from trade to settlement, as rows for the six source tables. SYNTHETIC DATA ONLY.

`build_deal` is a pure function of (seed, deal index, creation date, spec, market): every random draw comes from one
generator seeded with those and is made in a fixed order, so regenerating a deal gives identical rows. Each row is a dict
of typed values plus hidden keys: `_uid` (unique per row), `_rec` (the date the row reaches the structured files, i.e.
recorded_at), `_deal`, `_kind`. The commercial conventions used (accrual then reversal then invoice, combined and partial
payments, FX revaluation, demurrage from terminal hours) are simplifications and are listed as such in
docs/DOMAIN_ASSUMPTIONS.md (Phase 8).

Anomalies (rate or amount off the contract, wrong deal or period, duplicate invoice, off-market related party, net-zero
reallocation) are planted here, at emission, so ERP and bank rows follow the planted invoice like real downstream
systems would. Each planted anomaly is returned in `DealRows.anomalies` for the truth store; nothing else records it.
"""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field

import numpy as np

from deal_finance.assumptions import market_assumptions as ma
from deal_finance.schemas.names import load_vocabulary
from deal_finance.synthetic import scenarios as sc

ONE = dt.timedelta(days=1)
TABLES = ("ctrm_etrm_trades", "erp_accounting", "invoice_settlement", "bank_statements", "terminal_events")
MAX_ROWS_PER_DEAL = 60  # id blocks per deal for ERP documents; build_deal raises if exceeded
RESERVED_ERP_SLOTS = 5   # the last slots of each block belong to world-level postings (net-zero reallocations)


@dataclass
class DealRows:
    deal_id: str
    tables: dict = field(default_factory=lambda: {t: [] for t in TABLES})
    anomalies: list = field(default_factory=list)   # planted anomalies (truth)
    facts: list = field(default_factory=list)       # other truth facts (scenario components, allocations, scans)
    links: list = field(default_factory=list)       # link truth: member rows of linked records (written only if the engine asks)


def rng_for(seed: int, *parts) -> np.random.Generator:
    return np.random.default_rng(ma.derive_seed(seed, *parts))


def _u(rng, lo, hi) -> float:
    return float(rng.uniform(lo, hi))


def _i(rng, lo, hi) -> int:
    return int(rng.integers(int(lo), int(hi) + 1))


def _wchoice(rng, weights: dict):
    keys = list(weights)
    w = np.array([float(weights[k]) for k in keys])
    return keys[int(rng.choice(len(keys), p=w / w.sum()))]


def r2(x: float) -> float:
    return round(float(x) + 0.0, 2)


def place(rng, spec, day: dt.date, table: str) -> dt.date:
    """First day on or after `day` accepted with probability proportional to that weekday's multiplier."""
    mult = spec.weekday(table)
    top = max(mult)
    for _ in range(14):
        if rng.random() < mult[day.weekday()] / top:
            return day
        day += ONE
    return day


class Ctx:
    """What a deal needs from the outside: spec, seed, market, baseline start."""

    def __init__(self, spec, seed: int, market, baseline_start: dt.date):
        self.spec, self.seed, self.market, self.start = spec, seed, market, baseline_start
        vocab = load_vocabulary()
        self.counterparties, self.vessels, self.terminals = vocab["counterparties"], vocab["vessels"], vocab["terminals"]
        self.vendor_pools = vocab["vendors_by_service"]
        self.related = spec["deals"]["related_party"]


def deal_id_for(idx: int) -> str:
    return f"DL-{1001 + idx}"


class _Ids:
    """Deterministic, unique, sample-looking identifiers from the global deal index."""

    def __init__(self, idx: int):
        self.idx, self.erp, self.bank, self.trade, self.inv = idx, 0, 0, 0, 0

    def erp_doc(self) -> str:
        n, self.erp = self.erp, self.erp + 1
        if n >= MAX_ROWS_PER_DEAL - RESERVED_ERP_SLOTS:
            raise RuntimeError("too many ERP postings for one deal")
        return f"JE-{700000 + self.idx * MAX_ROWS_PER_DEAL + n}"

    def bank_id(self) -> str:
        n, self.bank = self.bank, self.bank + 1
        return f"BNK-{900000 + self.idx * 30 + n}"

    def trade_id(self) -> str:
        n, self.trade = self.trade, self.trade + 1
        return f"TR-{100000 + self.idx * 24 + n}"

    def invoice_no(self) -> str:
        n, self.inv = self.inv, self.inv + 1
        return f"INV-{200000 + self.idx * 20 + n}"

    def voyage(self, lot: int) -> str:
        return f"VYG-{10000 + self.idx * 4 + lot}"


def _ts(d: dt.date, hours: float) -> dt.datetime:
    return dt.datetime(d.year, d.month, d.day) + dt.timedelta(hours=hours)


def _emit_links(out, deal_id: str, lots, trade_ids: dict, freight_trade: dict, headers: list, cap: dict) -> None:
    """Link truth: member rows of linked records, from rows already built (nothing is drawn). Types:
    L1 trade lot <-> voyage; L2 freight trade line <-> freight and demurrage invoice lines; L3 invoice line <-> its ERP accrual,
    reversal and invoice posting (and its later "Paid" status updates); L4 bank payment <-> the invoice lines it pays (with the
    share of each line); L5 bank payment <-> its FX revaluation ERP entry; L6 deal settlement bank row <-> the lot's trade rows
    (and the revenue ERP rows, for a sale). Claims, provisions and reallocations are not linked here."""
    T = out.tables["ctrm_etrm_trades"]
    V = out.tables["terminal_events"]

    def member(link_id, ltype, role, row, share=None):
        out.links.append({"link_id": link_id, "link_type": ltype, "uid": row["_uid"], "table": row["_uid"].split("|")[0],
                          "role": role, "share": None if share is None else float(share), "deal_id": deal_id})

    for lot in lots:
        i = lot["no"]
        lid = f"L1|{deal_id}|{i}"
        for side in ("buy", "sell"):
            for r in T:
                if r["trade_id"] == trade_ids[(i, side)]:
                    member(lid, "L1", f"trade_{side}", r)
        for r in V:
            if r["voyage_id"] == lot["voyage"]:
                member(lid, "L1", "voyage_event", r)
        lid2 = f"L2|{deal_id}|{i}"
        for r in T:
            if r["trade_id"] == freight_trade[i]:
                member(lid2, "L2", "freight_trade", r)
        for h in headers:
            if h["service"] in ("Freight", "Demurrage"):
                for ln in h["lines"]:
                    if ln["lot"] == i:
                        member(lid2, "L2", "invoice_line", ln["row"])
                        for u in cap["upd"].get(ln["row"]["_uid"], []):
                            member(lid2, "L2", "invoice_update", u)
    for h in headers:
        for ln in h["lines"]:
            uid = ln["row"]["_uid"]
            lid = f"L3|{uid}"
            member(lid, "L3", "invoice_line", ln["row"])
            for u in cap["upd"].get(uid, []):
                member(lid, "L3", "invoice_update", u)
            acc, rev, er = cap["erp3"].get(uid, (None, None, None))
            for role, r in (("erp_accrual", acc), ("erp_reversal", rev), ("erp_invoice", er)):
                if r is not None:
                    member(lid, "L3", role, r)
    for brow, lines, share in cap["pay"]:
        lid = f"L4|{brow['_uid']}"
        member(lid, "L4", "payment", brow, share)
        for ln_row in lines:
            member(lid, "L4", "invoice_line", ln_row, share)
    for brow, fxr in cap["fx"]:
        lid = f"L5|{brow['_uid']}"
        member(lid, "L5", "payment", brow)
        member(lid, "L5", "erp_fx", fxr)
    for brow, lot_no, side in cap["settle"]:
        lid = f"L6|{brow['_uid']}"
        member(lid, "L6", "settlement", brow)
        for r in T:
            if r["trade_id"] == trade_ids[(lot_no, side)]:
                member(lid, "L6", f"trade_{side}", r)
        if side == "sell":
            for r in cap["rev"].get(lot_no, []):
                member(lid, "L6", "erp_revenue", r)


def build_deal(ctx: Ctx, idx: int, created: dt.date, forced: tuple = (), scenario: str | None = None,
               peer: dict | None = None) -> DealRows:
    spec, mk = ctx.spec, ctx.market
    dcfg, ccfg, lcfg = spec["deals"], spec["costs"], spec["lifecycle"]
    rng = rng_for(ctx.seed, "deal", idx)
    ids = _Ids(idx)
    deal_id = deal_id_for(idx)
    out = DealRows(deal_id)
    is_term = scenario == "TERM-0001"
    tcfg = sc.term_cfg(spec) if is_term else None
    tl = sc.term_timeline(spec, ctx.start) if is_term else None
    tot = sc.term_totals(spec) if is_term else None
    anomalies_on = not is_term

    def at_work(day: dt.date, table: str) -> dt.date:
        """A random weekday-weighted day for ordinary deals; for the scenario deal the next business day (it is not random)."""
        return sc.business_day(day) if is_term else place(rng, spec, day, table)

    # ---------- plan (all draws in a fixed order) ----------
    commodity = _wchoice(rng, dcfg["commodity_weights"])
    others = [c for c in ctx.counterparties if c != ctx.related]
    related_deal = rng.random() < float(dcfg["related_party_deal_share"])
    off_market = related_deal and rng.random() < float(dcfg["related_off_market_share"])
    off_pct = _u(rng, *dcfg["related_off_market_pct"]) * (1 if rng.random() < 0.5 else -1)
    a, b = rng.choice(len(others), size=2, replace=False)
    supplier, customer = others[int(a)], others[int(b)]
    related_side = None
    if related_deal:
        related_side = "supplier" if rng.random() < 0.5 else "customer"
        if related_side == "supplier":
            supplier = ctx.related
        else:
            customer = ctx.related
    incoterm = str(rng.choice(dcfg["incoterms"]))
    laytime = int(rng.choice(dcfg["laytime_hours"]))
    n_lots = int(rng.choice(dcfg["lots"]["values"], p=np.array(dcfg["lots"]["weights"]) / sum(dcfg["lots"]["weights"])))
    q = dcfg["lot_quantity_mt"]
    qty = [int(min(q["max"], max(q["min"], round(float(rng.lognormal(np.log(q["median"]), q["sigma"])) / q["round_to"]) *
                                  q["round_to"]))) for _ in range(n_lots)]
    bl = [place(rng, spec, created + dt.timedelta(days=_i(rng, *dcfg["bl_lag_days"])), "terminal")]
    for _ in range(1, n_lots):
        bl.append(place(rng, spec, bl[-1] + dt.timedelta(days=_i(rng, *dcfg["lot_spacing_days"])), "terminal"))
    basis_buy, basis_sell = _wchoice(rng, dcfg["basis_weights"]), _wchoice(rng, dcfg["basis_weights"])
    prem_b = r2(rng.normal(dcfg["premium_usd_mt"]["mean"], dcfg["premium_usd_mt"]["sd"]))
    netback = r2(rng.normal(dcfg["entry_netback_usd_mt"]["mean"], dcfg["entry_netback_usd_mt"]["sd"]))
    has_hedge = rng.random() < float(dcfg["paper_hedge_share"])
    fcfg = ccfg["freight_usd_mt"]
    fr_final = r2(max(float(fcfg["min"]), rng.normal(fcfg["mean"], fcfg["sd"])))
    fr_err = float(rng.normal(ccfg["freight_estimate_error"]["mean"], ccfg["freight_estimate_error"]["sd"]))
    fr_est = r2(fr_final / max(0.5, 1 + fr_err))
    st_days_est = _i(rng, *ccfg["storage_days"])
    st_extra = _i(rng, *ccfg["storage_extra_days"]["days"]) if rng.random() < float(ccfg["storage_extra_days"]["share"]) else 0
    st_rate = round(_u(rng, *ccfg["storage_usd_per_day"]), -1)
    vendor_pick = {svc: str(rng.choice(ctx.vendor_pools[svc])) for svc in ("Freight", "Agency", "Inspection", "Storage")}
    insp = round(_u(rng, *ccfg["inspection_usd"]), -2)
    agency = round(_u(rng, *ccfg["agency_usd"]), -2)
    dem_rate = round(_u(rng, *ccfg["demurrage_usd_per_day"]), -2)
    never_true_up = rng.random() < float(ccfg["never_trued_up_share"])
    has_claim = rng.random() < float(ccfg["claim"]["share"])
    claim_amt = round(_u(rng, *ccfg["claim"]["usd"]), -2)
    claim_release = rng.random() < float(ccfg["claim"]["release_share"])
    legit_realloc = rng.random() < float(lcfg["reallocation_legit_share"])
    vessels = [str(rng.choice(ctx.vessels)) for _ in range(n_lots)]
    terminals = [str(rng.choice(ctx.terminals)) for _ in range(n_lots)]
    op = ccfg["operation_hours"]
    corr = ccfg["terminal_correction"]
    hours, corr_hours = [], []
    for _ in range(n_lots):
        over = rng.random() < float(op["share_over_laytime"])
        h = laytime + _u(rng, *op["over_hours"]) if over else laytime * _u(rng, *op["under_ratio"])
        hours.append(max(4.0, round(h * 2) / 2))
        corr_hours.append(max(4.0, round((hours[-1] + _u(rng, *corr["delta_hours"])) * 2) / 2)
                          if rng.random() < float(corr["share"]) else None)
    ccy = dict(ccfg["vendor_currency"])
    vendor = dict(vendor_pick)
    vendor["Demurrage"] = vendor["Freight"]            # the vessel owner bills freight and demurrage

    if is_term:   # explicit plan, overriding the draws above (their rng consumption stays identical)
        commodity, laytime, n_lots = tcfg["commodity"], int(tcfg["laytime_hours"]), int(tcfg["lots"])
        qty = [int(tcfg["lot_quantity_mt"])] * n_lots
        bl = list(tl["bl"])
        basis_buy, basis_sell = "Index average", "Fixed"
        prem_b, netback = float(tcfg["premium_buy_usd_mt"]), float(tcfg["entry_netback_usd_mt"])
        has_hedge, never_true_up, has_claim, legit_realloc = False, False, False, False
        related_deal = off_market = False
        supplier, customer = others[0], others[1]
        fr_final, fr_est = float(tot["freight_final_usd_mt"]), float(tcfg["freight_estimate_usd_mt"])
        st_days_est, st_extra, st_rate = int(tcfg["storage"]["days"]), 0, float(tcfg["storage"]["usd_per_day"])
        insp, agency, dem_rate = float(tcfg["inspection_usd"]), float(tcfg["agency_usd"]), float(tcfg["demurrage_usd_per_day"])
        over_h = tot["demurrage_total_usd"] / dem_rate * 24 / n_lots
        hours, corr_hours = [laytime + over_h] * n_lots, [None] * n_lots
        vessels, terminals = vessels[:1] * n_lots, terminals[:1] * n_lots
        incoterm = "FOB"
    svc_ccy = {s_: ccy[vendor[s_]] for s_ in ("Freight", "Demurrage", "Storage", "Inspection", "Agency")}
    if is_term:   # only freight carries FX risk in the planted scenario; every other cost is billed in USD
        svc_ccy = {s_: ("EUR" if s_ == "Freight" else "USD") for s_ in svc_ccy}
    bench = ma.benchmark_for(commodity)["benchmark"]
    q_total = sum(qty)
    loading = incoterm != "DAP"
    op_word = "Loading" if loading else "Discharge"
    est_storage = st_days_est * st_rate
    est_other_per_t = (fr_est * q_total + est_storage + insp + agency) / q_total
    ref0 = mk.price(bench, created)
    spread = est_other_per_t + netback

    # ---------- prices per lot ----------
    lots = []
    for i in range(n_lots):
        win = mk.window(bl[i])
        lot = {"no": i, "qty": qty[i], "bl": bl[i], "voyage": ids.voyage(i), "window": win}
        for side, basis, prem in (("buy", basis_buy, prem_b), ("sell", basis_sell, None)):
            prov_buy = r2(ref0 + prem_b)
            prov = prov_buy if side == "buy" else r2(prov_buy + spread)
            prem_side = prem_b if side == "buy" else r2(prov - ref0)
            floating = basis != "Fixed"
            w = win
            if basis == "Open":
                w = (win[1] + dt.timedelta(days=1), win[1] + dt.timedelta(days=_i(rng, *dcfg["open_window_extra_days"])))
            final = r2(mk.window_average(bench, bl[i], w) + prem_side) if floating else prov
            fdate = (w[1] + dt.timedelta(days=_i(rng, *lcfg["final_pricing_lag_after_window"]))) if floating else None
            fdate = sc.business_day(fdate) if (is_term and fdate) else fdate
            lot[side] = {"basis": basis, "prov": prov, "final": final, "window": w if floating else (created, created),
                         "fdate": fdate, "floating": floating, "market_ref": prov, "off": False}
        lots.append(lot)
    if related_deal and off_market:   # the related side is a fixed price away from the market (anomaly)
        side = "buy" if related_side == "supplier" else "sell"
        for lot in lots:
            s = lot[side]
            market_px = s["prov"]
            px = r2(market_px * (1 + off_pct))
            s.update({"basis": "Fixed", "prov": px, "final": px, "floating": False, "fdate": None, "window": (created, created),
                      "off": True, "market_ref": market_px})
        out.anomalies.append({"type": "related_party_off_market", "deal_id": deal_id, "uids": [], "scenario": "",
                              "size_usd": r2(sum((lot[side]["prov"] - lot[side]["market_ref"]) * lot["qty"] for lot in lots)),
                              "detail": f"{side} side priced {off_pct:+.1%} off the market; counterparty {ctx.related}"})
        out.anomalies[-1]["_trade_side"] = "Physical Purchase" if side == "buy" else "Physical Sale"
    if is_term:
        out.facts.append({"scenario": "TERM-0001", "kind": "planted_components", "deal_id": deal_id,
                          "data": {"q_total": q_total, "planted_usd_mt": sc.term_planted(spec), "entry_netback_usd_mt": netback,
                                   "final_netback_usd_mt": tot["final_netback_usd_mt"], "reference_price": float(ref0),
                                   "overrides": {k: (v if isinstance(v, str) else float(v)) for k, v in mk.overrides.items()}}})

    def add(table, row, rec, kind="base", tag=""):
        row.update({"_rec": rec, "_deal": deal_id, "_kind": kind})
        row["_uid"] = f"{table}|{ids_key(table, row)}|{kind}{tag}|{rec.isoformat()}"
        out.tables[table].append(row)
        return row

    def ids_key(table, row):
        return {"ctrm_etrm_trades": lambda: row["trade_id"], "erp_accounting": lambda: row["document_no"],
                "invoice_settlement": lambda: f"{row['invoice_no']}-{row['invoice_line']}",
                "bank_statements": lambda: row["bank_txn_id"],
                "terminal_events": lambda: f"{row['voyage_id']}-{row['event']}-{row['status']}"}[table]()

    # capture-only (no random draw, no change to any row): the generator's own hidden links, emitted as link truth at the end
    link_cap = {"rev": {}, "upd": {}, "erp3": {}, "pay": [], "fx": [], "settle": []}

    # ---------- trades ----------
    def trade_row(trade_id, ttype, cp, qty_, price, basis, win, status, rec, tag=""):
        return add("ctrm_etrm_trades", {
            "trade_id": trade_id, "deal_id": deal_id, "trade_date": created, "trade_type": ttype, "commodity": commodity,
            "counterparty": cp, "quantity_mt": qty_, "price_usd_mt": price, "pricing_basis": basis,
            "pricing_start": win[0], "pricing_end": win[1], "incoterm": incoterm, "laytime_hours": laytime, "status": status},
            rec, tag=tag)

    trade_ids = {}
    for lot in lots:
        for side, ttype, cp in (("buy", "Physical Purchase", supplier), ("sell", "Physical Sale", customer)):
            s = lot[side]
            tid = ids.trade_id()
            trade_ids[(lot["no"], side)] = tid
            trade_row(tid, ttype, cp, lot["qty"], s["prov"], s["basis"], s["window"] if s["floating"] else (created, created),
                      "Provisional" if s["floating"] else "Confirmed", created)
            if s["floating"]:
                final_basis = "Index average" if s["basis"] == "Open" else s["basis"]
                trade_row(tid, ttype, cp, lot["qty"], s["final"], final_basis, s["window"], "Amended", s["fdate"], tag=":amended")
    if has_hedge:
        trade_row(ids.trade_id(), "Paper Hedge", ctx.counterparties[int(rng.integers(0, len(ctx.counterparties)))], q_total,
                  r2(ref0), "Fixed", (created, created), "Confirmed", created)
    for an in out.anomalies:
        if an.get("_trade_side"):
            an["uids"] = [r["_uid"] for r in out.tables["ctrm_etrm_trades"]
                          if r["trade_type"] == an["_trade_side"] and r["_kind"] == "base" and "amended" not in r["_uid"]]
    freight_trade = {}
    for lot in lots:
        tid = ids.trade_id()
        freight_trade[lot["no"]] = tid
        trade_row(tid, "Freight", vendor["Freight"], lot["qty"], fr_est, "Fixed", (created, created), "Provisional", created)

    # ---------- terminal events ----------
    events = {}
    for lot in lots:
        i = lot["no"]
        arrival = _ts(lot["bl"], 6)
        start = arrival + dt.timedelta(hours=18)
        complete = start + dt.timedelta(hours=float(np.ceil(hours[i])))
        times = [("Arrival", arrival), ("NOR tendered", arrival + dt.timedelta(hours=2)),
                 ("Berthing", arrival + dt.timedelta(hours=14)), (f"{op_word} start", start),
                 (f"{op_word} complete", complete), ("Sailed", complete + dt.timedelta(hours=4))]
        final_lag = int(tcfg["terminal_final_lag_days"]) if is_term else _i(rng, *lcfg["terminal_final_lag"])
        final_date = complete.date() + dt.timedelta(days=final_lag)
        corr_date = final_date + dt.timedelta(days=_i(rng, 6, 14)) if corr_hours[i] is not None else None
        events[i] = {"complete": complete, "final_date": final_date, "corr_date": corr_date}
        for name, t in times:
            lag = 1 if (not is_term and rng.random() < float(lcfg["terminal_record_lag_share"])) else 0
            base = {"event_time": t, "terminal": terminals[i], "vessel": vessels[i], "voyage_id": lot["voyage"],
                    "deal_id": deal_id, "event": name, "quantity_mt": lot["qty"], "laytime_allowed_hr": laytime}
            add("terminal_events", {**base, "actual_operation_hr": hours[i], "status": "Provisional"},
                t.date() + dt.timedelta(days=lag))
        final_row = {"event_time": complete, "terminal": terminals[i], "vessel": vessels[i], "voyage_id": lot["voyage"],
                     "deal_id": deal_id, "event": f"{op_word} complete", "quantity_mt": lot["qty"],
                     "laytime_allowed_hr": laytime, "actual_operation_hr": hours[i], "status": "Final"}
        add("terminal_events", final_row, final_date)
        if corr_date is not None:
            add("terminal_events", {**final_row, "actual_operation_hr": corr_hours[i], "status": "Corrected"}, corr_date)
    final_hours = [corr_hours[i] if corr_hours[i] is not None else hours[i] for i in range(n_lots)]
    knowledge_date = [events[i]["corr_date"] or events[i]["final_date"] for i in range(n_lots)]
    last_complete = max(e["complete"].date() for e in events.values())

    # ---------- ERP helpers ----------
    def erp(date, gl_key, desc, amount, drcr, currency, rec=None, doc=None, cc=None, kind="base", tag="", deal=None):
        cc = cc or ccfg["cost_center"][gl_key]
        if isinstance(cc, list):
            cc = str(rng.choice(cc))
        row = {"posting_date": date, "document_no": doc or ids.erp_doc(), "deal_id": deal or deal_id,
               "gl_account": ccfg["gl_account"][gl_key], "cost_center": cc, "vendor_customer": "", "currency": currency,
               "amount": r2(amount), "dr_cr": drcr, "period": date.strftime("%Y-%m"), "description": desc}
        return add("erp_accounting", row, rec or date, kind=kind, tag=tag)

    def fx_at(currency, day):
        return mk.usd_per_unit(currency, day)

    # ---------- revenue ----------
    cc_rev = ccfg["cost_center"]["Revenue"]
    for lot in lots:
        s = lot["sell"]
        d0 = lot["bl"] + dt.timedelta(days=_i(rng, *lcfg["accrual_lag_after_bl"]))
        d0 = at_work(d0, "erp")
        r = erp(d0, "Revenue", "Revenue", lot["qty"] * s["prov"], "C", "USD", cc=cc_rev)
        r["vendor_customer"] = customer
        link_cap["rev"].setdefault(lot["no"], []).append(r)
        if s["floating"] and s["final"] != s["prov"]:
            adj = lot["qty"] * (s["final"] - s["prov"])
            r2_ = erp(at_work(s["fdate"], "erp"), "Revenue", "Revenue", abs(adj),
                      "C" if adj > 0 else "D", "USD", cc=cc_rev, tag=":adj")
            r2_["vendor_customer"] = customer
            link_cap["rev"].setdefault(lot["no"], []).append(r2_)

    # ---------- accruals ----------
    accruals = {}   # (service, lot) -> (doc, amount_foreign, ccy)

    def accrue(service, lot_no, day, usd, desc):
        c_ = svc_ccy[service]
        foreign = r2(usd / fx_at(c_, day))
        row = erp(day, service, desc, foreign, "D", c_)
        row["vendor_customer"] = vendor[service]
        accruals[(service, lot_no)] = (row["document_no"], foreign, c_, row)

    for lot in lots:
        d = lot["bl"] + dt.timedelta(days=_i(rng, *lcfg["accrual_lag_after_bl"]))
        accrue("Freight", lot["no"], at_work(d, "erp"), lot["qty"] * fr_est, "Freight accrual")
        if hours[lot["no"]] > laytime and not is_term:
            dem_est = (hours[lot["no"]] - laytime) / 24 * dem_rate
            dd = events[lot["no"]]["complete"].date()
            accrue("Demurrage", lot["no"], place(rng, spec, dd, "erp"), dem_est, "Demurrage accrual")
    d = lots[0]["bl"] + ONE
    accrue("Storage", -1, at_work(d, "erp"), est_storage, "Storage")

    # ---------- invoices ----------
    headers = []   # dicts: no, service, vendor, date, rec, lines, status, ...

    def header(service, line_specs, inv_date, rec_date, tag=""):
        no = ids.invoice_no()
        h = {"no": no, "service": service, "vendor": vendor[service], "ccy": svc_ccy[service], "date": inv_date,
             "rec": rec_date, "lines": [], "disputed": False, "tag": tag, "scan_forced": False}
        for n, (qty_, rate_, contract_, lot_no, deal_override, anomaly) in enumerate(line_specs, start=1):
            amount = r2(qty_ * rate_)
            row = add("invoice_settlement", {
                "invoice_date": inv_date, "invoice_no": no, "vendor": h["vendor"], "deal_id": deal_override or deal_id,
                "invoice_line": n, "service": service, "quantity": qty_, "unit": ccfg["unit"][service], "rate": rate_,
                "amount_usd": amount, "contract_rate": contract_,
                "payment_status": "Open" if rng.random() < 0.6 else "Approved"}, rec_date, tag=tag)
            h["lines"].append({"row": row, "lot": lot_no, "amount": amount, "anomaly": anomaly, "deal": deal_override or deal_id})
        h["total"] = r2(sum(x["amount"] for x in h["lines"]))
        headers.append(h)
        return h

    prompt = bool(forced) or is_term   # scenario deals are invoiced and received promptly so their events land when planned

    def arrival(inv_date):
        late = rng.random() < float(lcfg["late_arrival"]["share"]) and not prompt
        lag = _i(rng, *lcfg["late_arrival"]["days"]) if late else _i(rng, *lcfg["invoice_arrival_lag"])
        return inv_date + dt.timedelta(days=lag)

    def pick_inv_date(base_after, fixed=None):
        if fixed is not None:
            return fixed
        late = rng.random() < float(lcfg["late_invoice"]["share"]) and not prompt
        lag = _i(rng, *lcfg["late_invoice"]["days"]) if late else _i(rng, *lcfg["invoice_lag_after_completion"])
        return place(rng, spec, base_after + dt.timedelta(days=lag), "invoices")

    def line_anomaly(rate_):
        """Roll the per-line anomalies. Each type is its own independent draw, so one line can carry several (the sample files
        have the rate off contract in 60% of lines and the amount off quantity x rate in 98%, mostly together).
        Returns (invoiced rate, [anomaly dicts], deal override or None, period shift)."""
        if not anomalies_on:
            return rate_, [], None, False
        u = [rng.random() for _ in range(4)]                       # rate, amount, wrong deal, wrong period
        sign_r, sign_a = (1 if rng.random() < 0.5 else -1), (1 if rng.random() < 0.5 else -1)
        mag_rate, mag_amt = _u(rng, 0.10, 0.40), _u(rng, 0.03, 0.25)
        wrong_idx = idx - 1 - _i(rng, 0, 3)
        ans, rate2, deal_o, shift = [], rate_, None, False
        if u[0] < spec.anomaly_rate("invoice_rate"):
            rate2 = round(rate_ * (1 + sign_r * mag_rate), 4)
            ans.append({"type": "invoice_rate_vs_contract"})
        if u[1] < spec.anomaly_rate("invoice_amount"):
            ans.append({"type": "invoice_amount_vs_qty_rate", "factor": 1 + sign_a * mag_amt})
        if u[2] < spec.anomaly_rate("wrong_deal") and wrong_idx >= 0:
            deal_o = deal_id_for(wrong_idx)
            ans.append({"type": "wrong_deal", "expected": deal_id})
        if u[3] < spec.anomaly_rate("wrong_period"):
            shift = True
            ans.append({"type": "wrong_period"})
        return rate2, ans, deal_o, shift

    def make_lines(service, specs_):
        built = []
        for qty_, rate_, lot_no in specs_:
            rate2, ans, deal_o, shift = line_anomaly(rate_)
            built.append((qty_, rate2, rate_, lot_no, deal_o, {"ans": ans, "shift": shift}))
        return built

    freight_header = None
    if not never_true_up:
        fixed = tl["freight_invoice"] if is_term else None
        d_inv = pick_inv_date(last_complete, fixed)
        freight_header = header("Freight", make_lines("Freight", [(lot["qty"], fr_final, lot["no"]) for lot in lots]),
                                d_inv, d_inv if is_term else arrival(d_inv))
    dem_lines = [(r2((final_hours[i] - laytime) / 24), dem_rate, i) for i in range(n_lots) if final_hours[i] > laytime]
    if dem_lines:
        fixed = tl["demurrage_invoice"] if is_term else None
        base = max(knowledge_date)
        late = rng.random() < 2 * float(lcfg["late_invoice"]["share"])
        lag = _i(rng, *lcfg["late_invoice"]["days"]) if late else _i(rng, *lcfg["invoice_lag_after_completion"])
        d_inv = fixed or place(rng, spec, base + dt.timedelta(days=lag), "invoices")
        header("Demurrage", make_lines("Demurrage", dem_lines), d_inv, d_inv if is_term else arrival(d_inv))
    other = [("Storage", [(float(st_days_est + st_extra), st_rate, -1)]), ("Inspection", [(1, insp, -1)]),
             ("Agency", [(1, agency, -1)])]
    if is_term:
        other[0] = ("Storage", [(float(st_days_est), st_rate, -1)])
    other_headers = []
    for service, specs_ in other:
        d_inv = pick_inv_date(last_complete)
        if is_term:
            d_inv = tl["freight_invoice"]
        other_headers.append(header(service, make_lines(service, specs_), d_inv, d_inv if is_term else arrival(d_inv)))
    # duplicate invoice (anomaly), small variation, a new invoice number
    dup_forced = "DUP-0001" in forced
    if anomalies_on and freight_header is not None and (dup_forced or rng.random() < spec.anomaly_rate("duplicate_invoice")):
        d_inv = freight_header["date"] + dt.timedelta(days=_i(rng, 1, 3))
        specs_ = [(x["row"]["quantity"], round(x["row"]["rate"] * (1 + _u(rng, -0.005, 0.005)), 4), x["row"]["contract_rate"],
                   x["lot"]) for x in freight_header["lines"]]
        dup = header("Freight", [(q_, r_, c0, lot_no, None, {"ans": [], "shift": False}) for q_, r_, c0, lot_no in specs_],
                     d_inv, arrival(d_inv), tag=":dup")
        out.anomalies.append({"type": "duplicate_invoice", "deal_id": deal_id, "scenario": "DUP-0001" if dup_forced else "",
                              "uids": [x["row"]["_uid"] for x in dup["lines"]], "size_usd": dup["total"],
                              "detail": f"duplicates {freight_header['no']} as {dup['no']}",
                              "_original_no": freight_header["no"], "_duplicate_no": dup["no"]})
    # scan-only (forced scenario) is applied at drop assembly through this flag
    if "SCAN-0001" in forced and headers:
        headers[0]["scan_forced"] = True
        out.facts.append({"scenario": "SCAN-0001", "kind": "scan_only_invoice", "deal_id": deal_id,
                          "data": {"invoice_no": headers[0]["no"]}})

    # apply planted line anomalies to the invoice rows, record truth, route to ERP below
    for h in headers:
        for ln in h["lines"]:
            info = ln["anomaly"]
            ans = info["ans"]
            row = ln["row"]
            qty_, rate_ = row["quantity"], row["rate"]
            invoiced = r2(qty_ * rate_)                       # what quantity x invoiced rate gives, before any amount error
            for an in ans:
                if an["type"] == "invoice_amount_vs_qty_rate":
                    row["amount_usd"] = r2(qty_ * rate_ * an["factor"])
                    ln["amount"] = row["amount_usd"]
            for an in ans:
                if an["type"] == "invoice_rate_vs_contract":
                    size = r2(qty_ * (rate_ - row["contract_rate"]))
                elif an["type"] == "invoice_amount_vs_qty_rate":
                    size = r2(row["amount_usd"] - invoiced)
                else:
                    size = r2(row["amount_usd"])
                out.anomalies.append({"type": an["type"], "deal_id": row["deal_id"], "scenario": "", "uids": [row["_uid"]],
                                      "size_usd": size,
                                      "detail": f"{h['no']} line {row['invoice_line']} {h['service']}" +
                                                (f"; expected deal {deal_id}" if an["type"] == "wrong_deal" else "")})
            if any(a["type"] in ("invoice_rate_vs_contract", "invoice_amount_vs_qty_rate") for a in ans) and \
                    rng.random() < spec.anomaly_rate("dispute_given_rate_or_amount"):
                h["disputed"] = True
            ln["shift"] = bool(info["shift"])
        h["total"] = r2(sum(x["amount"] for x in h["lines"]))
        if not is_term and not h["disputed"] and rng.random() < float(lcfg["dispute_share"]):
            h["disputed"] = True
        if h["disputed"]:
            for ln in h["lines"]:
                ln["row"]["payment_status"] = "Disputed"

    # ERP for invoices: reverse the matching accrual, post the invoice
    for h in headers:
        for ln in h["lines"]:
            row = ln["row"]
            fx_inv = fx_at(h["ccy"], h["date"])
            foreign = r2(ln["amount"] / fx_inv)
            ln["foreign"], ln["fx_inv"] = foreign, fx_inv
            post_day = h["rec"] if not ln["shift"] else h["rec"] + dt.timedelta(days=35)
            key = (h["service"], ln["lot"])
            acc_row = rev_row = None
            if key in accruals and h["tag"] == "":
                doc, f_amt, c_, _row = accruals.pop(key)
                rev = erp(h["rec"], h["service"], f"{_row['description']}", f_amt, "C", c_, doc=f"{doc}-REV", tag=":rev")
                rev["vendor_customer"] = h["vendor"]
                acc_row, rev_row = _row, rev
            desc = f"Final {h['service'].lower()} invoice"
            er = erp(post_day, h["service"], desc, foreign, "D", h["ccy"], rec=post_day, deal=ln["deal"], tag=":inv")
            er["vendor_customer"] = h["vendor"]
            ln["erp_row"] = er
            er["_ref"] = row["_uid"]          # hidden link used by tests: the invoice line this posting books
            link_cap["erp3"][row["_uid"]] = (acc_row, rev_row, er)

    # ---------- payments ----------
    pay_dates = []
    receipts = []

    def bank(day, rec_lag, ccy_, amount, drcr, counterparty, reference, deal=None, kind="base", tag=""):
        row = {"value_date": day, "bank_txn_id": ids.bank_id(), "account": lcfg["bank_accounts"][ccy_], "currency": ccy_,
               "debit_credit": drcr, "amount": r2(amount), "counterparty": counterparty, "reference": reference,
               "deal_id": deal or deal_id}
        return add("bank_statements", row, day + dt.timedelta(days=rec_lag), kind=kind, tag=tag)

    def fx_reval(day, pairs):
        """pairs: (foreign_amount, fx_invoice, currency). Posts the USD revaluation between invoice and payment rates."""
        total = sum(f * (fx_at(c_, day) - fxi) for f, fxi, c_ in pairs)
        if abs(total) >= 0.005:
            return erp(day, "FX", "FX revaluation", abs(total), "D" if total > 0 else "C", "USD", tag=":fx")

    pay_headers = sorted([h for h in headers], key=lambda h: (h["vendor"], h["rec"]))
    groups = {}
    for h in pay_headers:
        groups.setdefault((h["vendor"], h["ccy"]), []).append(h)
    fixed_pay = tl["freight_payment"] if is_term else None
    for (vend, _ccy), hs in groups.items():
        remaining = [h for h in hs if not (h["disputed"] and rng.random() < float(lcfg["dispute_never_resolved_share"]))]
        combine = len(remaining) >= 2 and rng.random() < float(lcfg["combined_payment_share"])
        units = [remaining] if combine else [[h] for h in remaining]
        for unit in units:
            base = max(h["rec"] for h in unit)
            slow = (not is_term) and (rng.random() < float(lcfg["slow_payment"]["share"]) or any(h["disputed"] for h in unit))
            lag = _i(rng, *lcfg["slow_payment"]["days"]) if slow else _i(rng, *lcfg["payment_lag"])
            if fixed_pay and any(h["service"] == "Freight" for h in unit):
                pay = fixed_pay
            else:
                pay = at_work(base + dt.timedelta(days=lag), "bank")
            split = (not is_term) and rng.random() < float(lcfg["partial_payment_share"])
            shares = [0.6, 0.4] if split else [1.0]
            c_ = unit[0]["ccy"]
            tot_foreign = sum(ln["foreign"] for h in unit for ln in h["lines"])
            stmt_lag = _i(rng, *lcfg["bank_statement_lag"]) * (not is_term)    # the scenario's statements arrive the same day
            paid_done = None
            first = r2(tot_foreign * shares[0])
            amounts = [first, r2(tot_foreign - first)] if split else [r2(tot_foreign)]
            for n, share in enumerate(shares):
                day = pay if n == 0 else place(rng, spec, pay + dt.timedelta(days=_i(rng, 3, 8)), "bank")
                brow = bank(day, stmt_lag, c_, amounts[n], "D", vend, "INV settlement")
                brow["_pays"] = [ln["row"]["_uid"] for h in unit for ln in h["lines"]]   # hidden link used by tests
                brow["_share"] = share
                fxr = None
                if c_ != "USD":
                    fxr = fx_reval(day, [(ln["foreign"] * share, ln["fx_inv"], c_) for h in unit for ln in h["lines"]])
                link_cap["pay"].append((brow, [ln["row"] for h in unit for ln in h["lines"]], share))
                if fxr is not None:
                    link_cap["fx"].append((brow, fxr))
                paid_done = brow["_rec"]
            pay_dates.append(paid_done)
            for h in unit:   # status update: the invoice system learns it is paid
                for ln in h["lines"]:
                    upd = dict(ln["row"])
                    upd["payment_status"] = "Paid"
                    u_row = add("invoice_settlement", upd, paid_done, kind="status_update", tag=f":{paid_done.isoformat()}")
                    link_cap["upd"].setdefault(ln["row"]["_uid"], []).append(u_row)

    # purchase payment and sale receipt per lot
    for lot in lots:
        for side, drcr, cp, ref in (("buy", "D", supplier, "Deal settlement"), ("sell", "C", customer, "Deal settlement")):
            s = lot[side]
            known = s["fdate"] or lot["bl"]
            lag_cfg = lcfg["purchase_payment_lag"] if side == "buy" else lcfg["receipt_lag"]
            lagr = _i(rng, 1, 2) if is_term else _i(rng, *lag_cfg)
            day = known + dt.timedelta(days=lagr)
            day = at_work(day, "bank")
            total = lot["qty"] * s["final"]
            split = (side == "sell") and (not is_term) and rng.random() < 0.2
            parts = [total * 0.7, total - r2(total * 0.7)] if split else [total]
            for n, part in enumerate(parts):
                d2 = day if n == 0 else place(rng, spec, day + dt.timedelta(days=_i(rng, 3, 8)), "bank")
                brow = bank(d2, _i(rng, *lcfg["bank_statement_lag"]) * (not is_term), "USD", part, drcr, cp, ref)
                link_cap["settle"].append((brow, lot["no"], side))
                receipts.append(brow["_rec"])

    # ---------- claims ----------
    claim_open = False
    if has_claim:
        cd = place(rng, spec, last_complete + dt.timedelta(days=_i(rng, 3, 10)), "erp")
        row = erp(cd, "Claims", "Claim provision", claim_amt, "D", "USD", tag=":claim")
        row["vendor_customer"] = customer
        if claim_release:
            rd = place(rng, spec, cd + dt.timedelta(days=_i(rng, 10, 30)), "erp")
            erp(rd, "Claims", "Claim provision", claim_amt, "C", "USD", doc=f"{row['document_no']}-REV", tag=":rel")
        else:
            claim_open = True

    # ---------- reallocation ----------
    storage_header = next(h for h in headers if h["service"] == "Storage")
    if is_term and peer:
        rd = tl["reallocation"]
        amount = -tot["usd"]["cost_reallocation"]
        r_a = erp(rd, "Storage", "Cost reallocation", amount, "C", "USD", deal=peer["deal_id"], tag=":realloc-out")
        r_b = erp(rd, "Storage", "Cost reallocation", amount, "D", "USD", tag=":realloc-in")
        out.facts.append({"scenario": "TERM-0001", "kind": "allocation_change", "deal_id": deal_id,
                          "data": {"from_deal": peer["deal_id"], "amount_usd": amount, "basis_from": "v1", "basis_to": "v2",
                                   "uids": [r_a["_uid"], r_b["_uid"]]}})
    elif legit_realloc and idx >= 1:
        rd = place(rng, spec, storage_header["rec"] + dt.timedelta(days=2), "erp")
        amount = round(est_storage * 0.5, -1)
        peer_id = deal_id_for(idx - 1)
        r_a = erp(rd, "Storage", "Cost reallocation", amount, "C", "USD", deal=peer_id, tag=":realloc-out")
        r_b = erp(rd, "Storage", "Cost reallocation", amount, "D", "USD", tag=":realloc-in")
        out.facts.append({"scenario": "", "kind": "allocation_change", "deal_id": deal_id,
                          "data": {"from_deal": peer_id, "amount_usd": amount, "basis_from": "v1", "basis_to": "v2",
                                   "uids": [r_a["_uid"], r_b["_uid"]]}})

    # ---------- final trade statuses ----------
    all_paid = bool(pay_dates) and not never_true_up and not claim_open and not any(h["disputed"] for h in headers)
    if all_paid:
        settle = max([*pay_dates, *receipts]) + ONE
        for lot in lots:
            for side, ttype, cp in (("buy", "Physical Purchase", supplier), ("sell", "Physical Sale", customer)):
                s = lot[side]
                trade_row(trade_ids[(lot["no"], side)], ttype, cp, lot["qty"], s["final"],
                          "Index average" if s["basis"] == "Open" else s["basis"], s["window"], "Settled", settle, tag=":settled")
    if freight_header is not None:
        for lot in lots:
            trade_row(freight_trade[lot["no"]], "Freight", vendor["Freight"], lot["qty"], fr_final, "Fixed", (created, created),
                      "Amended", freight_header["rec"], tag=":amended")
    _emit_links(out, deal_id, lots, trade_ids, freight_trade, headers, link_cap)
    return out
