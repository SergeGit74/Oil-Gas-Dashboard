"""Phase 7: the one results file the dashboard shows must agree with the documents (every needle appears in its document)."""
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RES = json.loads((ROOT / "finance_views" / "measured_results.json").read_text(encoding="utf-8"))


def entries(node):
    if isinstance(node, dict):
        if "doc" in node and any(k.startswith("needle") for k in node):
            yield node
        for v in node.values():
            yield from entries(v)
    elif isinstance(node, list):
        for v in node:
            yield from entries(v)


def test_every_number_in_the_results_file_appears_in_its_document():
    n = 0
    for e in entries(RES):
        text = (ROOT / e["doc"]).read_text(encoding="utf-8")
        for key in (k for k in e if k.startswith("needle")):
            assert e[key] in text, (e["doc"], e[key])
            n += 1
    assert n >= 30


def test_ratios_carry_counts_and_the_unmet_and_stress_rows_are_present():
    for e in RES["anomaly_realistic"] + RES["anomaly_stress"]:
        assert isinstance(e["found"], int) and isinstance(e["of"], int) and e["found"] <= e["of"]
    r6 = [e for e in RES["anomaly_realistic"] if e["label"].startswith("R6")][0]
    assert (r6["found"], r6["of"], r6["verdict"]) == (22, 29, "NOT MET")
    assert len(RES["anomaly_stress"]) == 8 and any("below" in e["verdict"] for e in RES["anomaly_stress"])
    assert RES["walks_closing"]["rows"][2]["closing"] == 3 and RES["walks_closing"]["rows"][2]["of"] == 32


def test_the_json_is_up_to_date_with_the_generator():
    import importlib.util

    spec = importlib.util.spec_from_file_location("mfr", ROOT / "scripts" / "make_finance_results.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert json.loads(json.dumps(mod.RESULTS)) == RES
