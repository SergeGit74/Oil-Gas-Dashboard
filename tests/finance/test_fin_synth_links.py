"""Link truth (checkpoint 3b): additive, nothing else changes by a byte, and what it records is consistent with the clean rows."""
import datetime as dt
import hashlib
from pathlib import Path

import pandas as pd
import pytest
from synth_helpers import END, SEED, small_spec

from deal_finance.evaluation import truth_reader as tr
from deal_finance.evaluation.link_truth import ROLE_PAIRS, base_uid, link_pairs
from deal_finance.synthetic.runner import Engine


@pytest.fixture(scope="module")
def without_links(tmp_path_factory):
    """The same world as the session fixture `built` (same spec, seed and days) but with link writing switched off."""
    root = tmp_path_factory.mktemp("synth_nolinks")
    eng = Engine(small_spec(), seed=SEED, synth_root=root / "synth", registry_root=root / "reg", write_links=False)
    eng.build_through(END + dt.timedelta(days=2))
    return eng


def _files(root: Path) -> dict:
    out = {}
    for p in sorted(x for x in Path(root).rglob("*") if x.is_file()):
        out[p.relative_to(root).as_posix()] = hashlib.sha256(p.read_bytes()).hexdigest()
    return out


def test_link_truth_changes_no_existing_byte(built, without_links):
    """Every file the engine wrote before link truth existed (the drop CSVs and scans, mess truth, anomalies, facts, locations, clean
    rows, baseline counts, global files) is byte-identical with link writing on and off; the only difference is links.parquet."""
    eng, _ = built
    on, off = _files(eng.root), _files(without_links.root)
    only_on = {k for k in on if k not in off}
    assert only_on and all(k.endswith("/links.parquet") for k in only_on)
    assert {k for k in off if k not in on} == set()
    assert {k: v for k, v in on.items() if k not in only_on} == off
    assert len(off) > 100                                                # a real world, not an empty comparison


def test_links_are_written_for_every_day_and_are_deterministic(built):
    eng, infos = built
    for info in infos:
        assert (eng.root / "_truth" / info.day.isoformat() / "links.parquet").exists()
    world = eng.world()
    day = infos[len(infos) // 2].day
    again = world.clean_drop(day).links
    assert again == world.clean_drop(day).links and len(again) >= 0


@pytest.fixture(scope="module")
def links(built):
    eng, _ = built
    return eng, tr.read_links(eng.root / "_truth")


def test_every_link_type_is_present_and_complete_groups_have_paired_roles(links):
    """Groups are COMPLETE only once every member day has been built: a payment or a voyage event recorded after the last built day
    is not there yet. So a group may hold fewer roles than its type has; the ones that hold a pair must pair as declared."""
    _, df = links
    assert set(df["link_type"]) == set(ROLE_PAIRS)
    roles_of_type = {t: {r for pair in pairs for r in pair} for t, pairs in ROLE_PAIRS.items()}
    complete = 0
    for (ltype, lid), g in df.groupby(["link_type", "link_id"]):
        roles = set(g["role"])
        assert roles <= roles_of_type[ltype] | {"invoice_line"}, (lid, roles)
        complete += any(a in roles and b in roles for a, b in ROLE_PAIRS[ltype])
    assert complete > 100
    assert df["deal_id"].str.startswith("DL-").all()


def test_every_member_is_a_clean_row_and_belongs_to_the_deal_that_created_it(links):
    eng, df = links
    truth = eng.root / "_truth"
    for table, g in df.groupby("table"):
        clean = tr.read_clean(truth, table).set_index("_uid")
        assert set(g["uid"]) <= set(clean.index), table
        assert (clean.loc[g["uid"], "_deal"].to_numpy() == g["deal_id"].to_numpy()).all()


def test_payment_shares_add_up_to_one_for_every_paid_invoice_line(links):
    """A line is paid in one payment (share 1.0) or two (0.6 + 0.4); a line with a "Paid" update has exactly its whole amount paid."""
    _, df = links
    l4 = df[(df["link_type"] == "L4") & (df["role"] == "invoice_line")]
    paid_lines = set(df[(df["link_type"] == "L3") & (df["role"] == "invoice_update")]["link_id"].str.removeprefix("L3|"))
    by_line = l4.groupby("uid")["share"].sum()
    assert (by_line <= 1.0 + 1e-9).all()
    assert (by_line[by_line.index.isin(paid_lines)] > 1.0 - 1e-9).all() and len(by_line[by_line.index.isin(paid_lines)]) > 0
    assert set(l4["share"].round(2)) <= {0.4, 0.6, 1.0}


def test_the_generator_regularity_linkage_will_depend_on_is_stated_and_true(built_no_scans):
    """Documented in docs/FINANCE_MODEL.md: a USD payment equals the invoices it settles to the cent; there are no short-pays or fee
    deductions. If this ever fails, the generator changed and the linkage results and docs must be re-examined. Runs on the larger
    32-day world: the small one holds too few complete USD payments to say anything."""
    eng, _ = built_no_scans
    truth = eng.root / "_truth"
    df = tr.read_links(truth)
    bank = tr.read_clean(truth, "bank_statements").set_index("_uid")
    inv = tr.read_clean(truth, "invoice_settlement").set_index("_uid")
    l4 = df[df["link_type"] == "L4"]
    checked = split = 0
    for lid, g in l4.groupby("link_id"):
        if not (g["role"] == "payment").any() or (g["role"] == "invoice_line").sum() == 0:
            continue                                                       # a member not yet recorded by the last built day
        pay = g[g["role"] == "payment"].iloc[0]
        b = bank.loc[pay["uid"]]
        if b["currency"] != "USD" or pay["share"] < 1.0:
            split += int(pay["share"] < 1.0)
            continue
        lines = g[g["role"] == "invoice_line"]["uid"]
        total = round(sum(float(inv.loc[u, "amount_usd"]) for u in lines), 2)
        assert abs(float(b["amount"]) - total) <= 0.011 * max(1, len(lines)), (lid, b["amount"], total)
        checked += 1
    assert checked >= 20 and split > 0, (checked, split)


def test_voyage_events_and_trade_lines_of_a_lot_carry_the_same_quantity(links):
    eng, df = links
    truth = eng.root / "_truth"
    trades = tr.read_clean(truth, "ctrm_etrm_trades").set_index("_uid")
    term = tr.read_clean(truth, "terminal_events").set_index("_uid")
    l1 = df[df["link_type"] == "L1"]
    n = 0
    for lid, g in l1.groupby("link_id"):
        tq = {float(trades.loc[u, "quantity_mt"]) for u in g[g["table"] == "ctrm_etrm_trades"]["uid"]}
        vq = {float(term.loc[u, "quantity_mt"]) for u in g[g["table"] == "terminal_events"]["uid"]}
        if not tq or not vq:
            continue                                                       # the voyage (or the trade) is not recorded yet
        assert len(tq) == 1 and tq == vq, lid
        n += 1
    assert n > 10


def test_link_pairs_expand_roles_into_row_pairs_and_copies_map_to_their_original():
    members = pd.DataFrame([
        {"link_type": "L4", "link_id": "L4|b1", "uid": "bank|1", "table": "bank_statements", "role": "payment", "share": 0.6, "deal_id": "DL-1"},
        {"link_type": "L4", "link_id": "L4|b1", "uid": "inv|1-1", "table": "invoice_settlement", "role": "invoice_line", "share": 0.6, "deal_id": "DL-1"},
        {"link_type": "L4", "link_id": "L4|b1", "uid": "inv|1-2", "table": "invoice_settlement", "role": "invoice_line", "share": 0.6, "deal_id": "DL-1"}])
    pairs = link_pairs(members)
    assert len(pairs) == 2 and set(pairs["uid_a"]) == {"bank|1"} and set(pairs["uid_b"]) == {"inv|1-1", "inv|1-2"}
    assert (pairs["share"] == 0.6).all()
    assert base_uid("bank|1#dupx3") == "bank|1" and base_uid("bank|1") == "bank|1"
    assert link_pairs(members.iloc[0:0]).empty
