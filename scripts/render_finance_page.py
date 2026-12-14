# ruff: noqa: E501
"""Renders pages/3_Deal_Finance.py headlessly (Streamlit AppTest, no server, no network) and writes the rendered text of every element to a file: the checkable artefact for the manual checklist.
Usage: python scripts/render_finance_page.py [out.txt]   (uses FINANCE_SNAPSHOT_DIR or demo/finance)"""
import sys
from pathlib import Path

from streamlit.testing.v1 import AppTest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
at = AppTest.from_file(str(ROOT / "pages" / "3_Deal_Finance.py"), default_timeout=90).run()
lines = [f"exception: {[str(e.value) for e in at.exception]}", f"tabs: {[t.label for t in at.tabs]}"]
for kind in ("title", "subheader", "warning", "info", "caption", "markdown", "metric", "dataframe"):
    for e in getattr(at, kind):
        v = e.value
        lines.append(f"[{kind}] " + (v.head(8).to_string() if hasattr(v, "head") else f"{getattr(e, 'label', '')} {v}"))
Path(sys.argv[1] if len(sys.argv) > 1 else "PHASE7_PAGE_TEXT.txt").write_text("\n".join(lines), encoding="utf-8")
print("written", len(lines), "elements; exceptions:", len(at.exception))
