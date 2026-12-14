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


def test_readme_headline_numbers_come_from_the_results_file():
    import re

    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    a, b = readme.index("## The three headline results"), readme.index("## What is synthetic")
    sec = readme[a:b]
    allowed = set()
    for e in RES["anomaly_realistic"] + RES["anomaly_stress"]:
        allowed.add((e["found"], e["of"]))
    for r in RES["data_quality"]["deal_level_within_tolerance"]:
        allowed.add((r["deals"], r["of"]))
    for r in RES["walks_closing"]["rows"]:
        allowed.add((r["closing"], r["of"]))
    rl = RES["data_quality"]["relink"]
    allowed |= {(rl["right"], rl["changes"]), (rl["orphans_right"], rl["orphans"])}
    found = [(int(x.replace(",", "")), int(y.replace(",", ""))) for x, y in re.findall(r"(\d[\d,]*) of (\d[\d,]*)", sec)]
    assert len(found) >= 15
    assert not [f for f in found if f not in allowed], [f for f in found if f not in allowed]
    for must in ("53 of 64", "22 of 29", "1,196 of 1,694", "3 of 32", "30 of 72"):
        assert must in sec
    pct = {v["improvement_pct"] for v in RES["forecast"]["value_claim"]}
    for p in re.findall(r"(\d+\.\d)%", sec):
        assert float(p) in pct, p
    assert "459m of 505m = 0.91" in sec and RES["anomaly_impact"]["with_r8"] in sec
    assert "KNOWN_GAPS" in readme and "[TODO" in readme


def test_readme_says_which_numbers_are_fresh_and_explains_the_tolerance_once():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    heading = [ln for ln in readme.splitlines() if ln.startswith("## The three headline results")][0]
    assert "16 synthetic worlds pooled" in heading and "development" in heading and "71-73" in heading and "51-53" in heading
    assert "fresh seeds 41-43" in readme and "about 0.70 in each world" in readme
    assert readme.count("25 cents a tonne") == 1
    for todo in ("[TODO: demo URL]", "[TODO: video URL]", "[TODO: confirm the wording]", "[TODO: your name, and a link to LinkedIn or your portfolio]"):
        assert todo in readme
