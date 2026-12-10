"""Bank and ERP deal ids from links (frozen policy: config linkage.deal_ids_from_links, log row 28).

A bank payment takes its deal id from the ERP postings its AUTO L4 link assigns it, a settlement from the trade line of its AUTO
L6 link, and
an ERP invoice posting from the invoice line of its AUTO L3 link. Rules:
  - ONLY a blank or not-established deal id is derived. An ESTABLISHED id that conflicts with the link is flagged and never
  changed (planted
    reallocations look exactly like this).
  - the source must be ESTABLISHED and UNANIMOUS (every linked record that has an established deal id says the same one); a
  blank source is
    "missing", never a disagreement.
  - ONE HOP, ORIGINAL IDS ONLY: the sources are the deal ids as they stood when linking ran; a derived id is never the source of
  another
    derivation (a payment whose postings have no established original id stays unresolved).
  - applied AFTER all linking: the engine reads the frames and writes nothing, so a derived id cannot feed back into linking in
  the same pass.
  - a REVIEW link proposes (review item) and changes nothing.
  - ERP FX revaluation rows (no party) are never derived: those without an established deal id are listed as unresolved.
"""

from __future__ import annotations

from collections import Counter

import pandas as pd

# link type -> (target table, source table, which link side is the target)
RULES = {
    "L3": ("erp_accounting", "invoice_settlement", "right"),
    "L4": ("bank_statements", "erp_accounting", "left"),
    "L6": ("bank_statements", "ctrm_etrm_trades", "left"),
}


def _row_of(std: dict, table: str):
    df = std[table]
    return {sid: i for i, sid in zip(df.index, df["source_id"])}


def derive_deal_ids(std: dict, cfg: dict, links: pd.DataFrame, established: set, ledger, queue) -> dict:
    """Derive deal ids from links. Writes to `std` only after every decision is made, from a snapshot of the original ids."""
    orig = {t: df["deal_id"].copy() for t, df in std.items() if "deal_id" in df.columns}
    pos = {t: _row_of(std, t) for t in orig}
    counts: Counter = Counter()
    sources: dict = {}  # (target table, target source_id) -> {"link_type", "ids": [(deal id or "", band, link_id, p)]}
    if len(links):
        own = links[~links["inherited"].astype(bool)]
        for r in own.itertuples(index=False):
            if r.link_type not in RULES:
                continue
            target_t, source_t, side = RULES[r.link_type]
            t_sid = r.left_source_id if side == "left" else r.right_source_id
            s_sid = r.right_source_id if side == "left" else r.left_source_id
            if t_sid not in pos[target_t] or s_sid not in pos[source_t]:
                continue
            src = str(orig[source_t].loc[pos[source_t][s_sid]])
            e = sources.setdefault((target_t, t_sid), {"link_type": r.link_type, "ids": []})
            e["ids"].append((src, r.band, r.link_id, float(r.p_used), r.estimator))
    decisions: dict = {}
    for (table, sid), e in sources.items():
        idx = pos[table][sid]
        cur = str(orig[table].loc[idx])
        bands = {b for _, b, *_ in e["ids"]}
        est_ids = {s for s, *_ in e["ids"] if s in established}
        lt = e["link_type"]
        if cur in established and cur != "":
            if est_ids and est_ids != {cur}:
                ledger.add(
                    table,
                    sid,
                    std[table].at[idx, "row_key"],
                    "deal_id",
                    cur,
                    cur,
                    "flag",
                    "deals.link_conflict",
                    0.0,
                    {
                        "link_type": lt,
                        "linked_deal_ids": sorted(est_ids),
                        "note": "an established deal id that the link contradicts is never changed",
                    },
                )
                queue.add(
                    "deal",
                    table,
                    sid,
                    "deal_id",
                    cur,
                    sorted(est_ids)[0],
                    "an established deal id conflicts with its linked record's",
                    0.0,
                    0.0,
                    {"link_type": lt, "linked_deal_ids": sorted(est_ids)},
                )
                counts[f"{lt}_conflict_flagged"] += 1
            continue
        if bands != {"auto"}:
            if est_ids:
                queue.add(
                    "deal",
                    table,
                    sid,
                    "deal_id",
                    cur,
                    sorted(est_ids)[0],
                    "a REVIEW link proposes this deal id",
                    0.0,
                    0.0,
                    {"link_type": lt, "linked_deal_ids": sorted(est_ids), "bands": sorted(bands)},
                )
                counts[f"{lt}_review_proposed"] += 1
            continue
        if len(est_ids) == 1:
            decisions[(table, idx)] = (est_ids.pop(), cur, sid, lt, e["ids"])
        elif len(est_ids) > 1:
            queue.add(
                "deal",
                table,
                sid,
                "deal_id",
                cur,
                "",
                "the linked records carry different established deal ids",
                0.0,
                0.0,
                {"link_type": lt, "linked_deal_ids": sorted(est_ids)},
            )
            counts[f"{lt}_sources_disagree"] += 1
        else:
            counts[f"{lt}_no_established_source"] += 1  # a derived id is never a source: nothing to derive from
    # ---- apply, once, after every decision is made
    for (table, idx), (new, cur, sid, lt, ids) in sorted(decisions.items(), key=lambda kv: (kv[0][0], kv[0][1])):
        std[table].at[idx, "deal_id"] = new
        p = min(x[3] for x in ids)
        ledger.add(
            table,
            sid,
            std[table].at[idx, "row_key"],
            "deal_id",
            cur,
            new,
            "derive",
            "deals.link",
            p,
            {
                "link_type": lt,
                "link_ids": sorted({x[2] for x in ids}),
                "bands": ["auto"],
                "estimator": ids[0][4],
                "diagnostic_probability": round(p, 4),
                "one_hop_from_original_ids": True,
            },
        )
        counts[f"{lt}_derived"] += 1
    # ---- FX revaluation rows: never derived; the unresolved ones are the reconciling item "FX rows whose deal id could not be
    # resolved"
    erp = std["erp_accounting"]
    fx = erp[erp["dq_use"] & (erp["description"] == "FX revaluation")]
    unresolved = []
    for idx in fx.index:
        d = str(orig["erp_accounting"].loc[idx])
        if d == "" or d not in established:
            sid = erp.at[idx, "source_id"]
            unresolved.append(
                {
                    "table": "erp_accounting",
                    "source_id": sid,
                    "deal_id": d,
                    "amount": erp.at[idx, "amount"],
                    "currency": erp.at[idx, "currency"],
                    "posting_date": erp.at[idx, "posting_date"],
                }
            )
            queue.add(
                "fx_unresolved_deal",
                "erp_accounting",
                sid,
                "deal_id",
                d,
                "",
                "an FX revaluation row has no party: its deal id cannot be derived from a link",
                0.0,
            )
    counts["fx_rows"] = int(len(fx))
    counts["fx_rows_unresolved"] = len(unresolved)
    return {"counts": dict(counts), "fx_unresolved": pd.DataFrame(unresolved)}
