"""Phase 8: the verification log is complete and consistent: rows numbered 1..N without gaps, each with a date and a phase, and every 'log row N' cited in a finance config exists."""
import glob
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ROWS = [(int(m.group(1)), m.group(2), m.group(3)) for line in (ROOT / "docs" / "VERIFICATION_LOG.md").read_text(encoding="utf-8").splitlines()
        for m in [re.match(r"\| (\d+) \| (\d{4}-\d{2}-\d{2}) \| ([^|]+) \|", line)] if m]


def test_rows_are_numbered_without_gaps_and_have_a_date_and_a_phase():
    nums = [r[0] for r in ROWS]
    # row 52 sits before row 51 in the file (the log is append-only, so the order was not corrected): numbering is checked as a set
    assert sorted(nums) == list(range(1, len(nums) + 1)) and len(nums) >= 64
    assert all(r[2].strip() for r in ROWS)


def test_every_log_row_cited_in_a_finance_config_exists():
    nums = {r[0] for r in ROWS}
    cited = set()
    for f in glob.glob(str(ROOT / "deal_finance" / "config" / "*.yaml")):
        for m in re.finditer(r"log rows? (\d+)(?:[ ,and-]+(\d+))?", Path(f).read_text(encoding="utf-8"), re.I):
            cited |= {int(g) for g in m.groups() if g}
    assert cited and cited <= nums


def test_frozen_rows_name_their_freeze_or_decision_or_result():
    words = ("FROZEN", "DECISION", "RESULT")
    for n, _, _ in sorted(ROWS)[48:]:
        text = [ln for ln in (ROOT / "docs" / "VERIFICATION_LOG.md").read_text(encoding="utf-8").splitlines() if ln.startswith(f"| {n} |")][0]
        assert any(w in text for w in words), n
