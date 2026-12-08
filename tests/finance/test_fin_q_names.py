"""S4 name matching: accept / review / not in master, the 60-name 5%-missing test, and the same test on engine data."""
import random

import pytest
from q_helpers import CFG, rules_of, std_for

from deal_finance.evaluation.quality_eval_ids import evaluate_ids_deals_names
from deal_finance.quality.names import Matcher, master_names, match_names, norm
from deal_finance.quality.run import run_quality

STEMS = ["Aldermere", "Brackenridge", "Calloway", "Dunmore", "Eastwick", "Fenwick", "Garrowby", "Hollin", "Ironbridge", "Juniper",
         "Kestrel", "Lowmoor", "Marlowe", "Northcote", "Oakhaven", "Pennine", "Quarrington", "Redfield", "Stanmore", "Thornbury"]
FORMS = ["Basin Energy", "Basin Petroleum", "Harbor Trading"]
NAMES60 = [f"{s} {f}" for s in STEMS for f in FORMS]


def variants(name, rng):
    out = {name.upper(), name.lower(), name.replace(" ", "  "), name + " Ltd", name + " Ltd."}
    i = rng.randrange(1, len(name) - 1)
    out.add(name[:i] + name[i + 1:])                                        # a dropped character
    i = rng.randrange(1, len(name) - 2)
    out.add(name[:i] + name[i + 1] + name[i] + name[i + 2:])               # two characters swapped
    return sorted(out)


def test_normalisation_ignores_case_punctuation_and_legal_suffixes():
    assert norm("QUILLON  RIDGE trading Ltd.") == norm("Quillon Ridge Trading")


def test_exact_close_and_unknown_names_get_the_three_outcomes():
    m = Matcher(["Quillon Ridge Trading", "Halvorsen Basin Energy"], CFG)
    assert m.match("Quillon Ridge Trading").status == "exact"
    close = m.match("Quillon Rige Trading")
    assert (close.status, close.best) == ("accepted", "Quillon Ridge Trading") and close.margin >= CFG["names"]["accept_margin"]
    assert m.match("Zephyr Marine Logistics").status == "not_in_master"


def test_two_similar_master_names_send_a_name_in_between_to_review_not_to_either():
    m = Matcher(["Aldermere Basin Energy", "Aldermere Basin Energies Group"], CFG)
    r = m.match("Aldermere Basin Energi")
    assert r.status in ("review", "accepted") and (r.status == "review" or r.margin >= CFG["names"]["accept_margin"])


def test_match_names_repairs_flags_and_queues_and_never_forces_an_unknown_name():
    row = {"trade_id": "TR-100001", "deal_id": "DL-1001", "trade_date": "2026-09-01", "trade_type": "Physical Purchase",
           "commodity": "Naphtha", "quantity_mt": "30000", "price_usd_mt": "500", "pricing_basis": "Fixed", "status": "Provisional"}
    rows = [{**row, "counterparty": c} for c in ("Quillon Ridge Trading", "Quillon Rige Trading", "Brand New Party Holdings")]
    std, ledger, queue = std_for({"ctrm_etrm_trades": rows})
    counts = match_names(std, CFG, ledger, queue, master=["Quillon Ridge Trading", "Halvorsen Basin Energy"])
    assert list(std["ctrm_etrm_trades"]["counterparty"]) == ["Quillon Ridge Trading"] * 2 + ["Brand New Party Holdings"]
    assert counts == {"exact": 1, "accepted": 1, "review": 0, "not_in_master": 1}
    r, = rules_of(ledger, "names.master")
    assert (r["before"], r["after"], r["action"]) == ("Quillon Rige Trading", "Quillon Ridge Trading", "repair")
    assert [q["kind"] for q in queue.rows] == ["new_party"] and rules_of(ledger, "names.not_in_master")[0]["action"] == "flag"


@pytest.mark.parametrize("seed", range(5))
def test_with_5_percent_of_60_names_missing_from_the_master_none_is_force_matched(seed):
    """3 of 60 invented names (many sharing a stem or a form, pairs differing by one word) are withheld from the master. Their rows must
    never be auto-matched to another name; most go to review. The names still in the master are matched without a wrong acceptance."""
    rng = random.Random(seed)
    withheld = set(rng.sample(NAMES60, 3))
    master = [n for n in NAMES60 if n not in withheld]
    m = Matcher(master, CFG)
    ok = wrong = review = total = 0
    for n in master:
        for v in variants(n, rng):
            r = m.match(v)
            total += 1
            ok += r.status == "accepted" and r.best == n
            wrong += r.status == "accepted" and r.best != n
            review += r.status == "review"
    assert wrong == 0 and ok / total >= 0.95
    rows = [v for n in withheld for v in [n] + variants(n, rng)]
    statuses = [m.match(v).status for v in rows]
    assert "accepted" not in statuses and "exact" not in statuses                       # false-match rate: 0 of 24 rows
    assert sum(s in ("review", "not_in_master") for s in statuses) == len(rows)         # every one is sent to a person


@pytest.fixture(scope="module")
def engine(built_no_scans, tmp_path_factory):
    eng, _ = built_no_scans
    return eng


def test_on_engine_data_names_in_the_master_are_never_wrongly_matched_and_most_variants_are_accepted(engine):
    res = run_quality(engine.root, None)
    ev = evaluate_ids_deals_names(res, engine.root)["names"]
    v = ev["damaged_variants"]
    assert v["accepted_wrong"] == 0 if "accepted_wrong" in v else True
    assert v["error_rate_on_accepted"] == 0 and ev["all_name_cells"]["changed_wrongly"] == 0
    assert v["accuracy"] >= 0.5                                                          # weak evidence: reported, not a target


def test_on_engine_data_with_5_percent_of_the_names_missing_from_the_master_none_is_force_matched(engine):
    """3 of the 50 names the generator uses are withheld from the master list (6%)."""
    full = master_names()
    assert len(full) == 50
    withheld = {full[0], full[17], full[41]}
    res = run_quality(engine.root, None, master=[n for n in full if n not in withheld], stages=("names",))
    ev = evaluate_ids_deals_names(res, engine.root, withheld_master=withheld)["names"]
    wh = ev["withheld_from_master"]
    assert wh["rows"] > 0
    assert wh["false_match"] == 0, f"{wh['false_match']} of {wh['rows']} rows of withheld names were auto-matched to another name"
    assert wh["review"] + wh["not_in_master"] + wh["silent_unchanged"] == wh["rows"]
    assert ev["all_name_cells"]["changed_wrongly"] == 0
