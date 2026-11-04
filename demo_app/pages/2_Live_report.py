"""The Live report page of the demo deployment: runs the real pages/2_Live_report.py (see ../streamlit_app.py).

The page itself never writes to the demo snapshot: each report runs in a subprocess with its own scratch store."""
import os
import runpy
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
os.environ["DEMO_MODE"] = "true"  # must be set before `config` is imported
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

runpy.run_path(str(ROOT / "pages" / "2_Live_report.py"), run_name="__main__")
