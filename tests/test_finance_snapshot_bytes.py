"""The committed finance snapshot must match its checksums as git stores it (a Linux checkout gets those bytes)."""
import hashlib
import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


def blob(name):
    return subprocess.run(["git", "show", f":demo/finance/{name}"], cwd=ROOT, capture_output=True, check=True).stdout


def test_committed_snapshot_bytes_match_checksums():
    if not shutil.which("git") or not (ROOT / ".git").exists():
        pytest.skip("not a git checkout")
    meta = json.loads(blob("finance_snapshot_meta.json"))
    wrong = [n for n, digest in meta["files"].items() if hashlib.sha256(blob(n)).hexdigest() != digest]
    assert wrong == []
