"""Scans: bundled open font with its licence, deterministic rendering, image-only PDFs, and an OCR legibility spot check."""
import datetime as dt
import os
import shutil
import subprocess
import time
from pathlib import Path

import pytest
from PIL import Image

from deal_finance.synthetic import documents as docs
from deal_finance.synthetic.spec import load_spec

SPEC = load_spec(use_env=False)
DAY = dt.date(2026, 9, 10)
INVOICE = [{"invoice_no": "INV-247641", "vendor": "Corvane Shipping Agency", "invoice_date": "2026-09-08", "deal_id": "DL-1042",
            "invoice_line": "1", "service": "Freight", "quantity": "30000", "unit": "MT", "rate": "15.5", "amount_usd": "465000.00",
            "payment_status": "Open"},
           {"invoice_no": "INV-247641", "vendor": "Corvane Shipping Agency", "invoice_date": "2026-09-08", "deal_id": "DL-1042",
            "invoice_line": "2", "service": "Freight", "quantity": "30000", "unit": "MT", "rate": "15.5", "amount_usd": "465000.00",
            "payment_status": "Open"}]
BANK = {"bank_txn_id": "BNK-900123", "value_date": "2026-09-09", "account": "EUR-OPER", "debit_credit": "D",
        "amount": "412345.67", "currency": "EUR", "counterparty": "Sunderhay Freight", "reference": "INV settlement",
        "deal_id": "DL-1042"}


def test_the_font_is_bundled_with_its_licence():
    folder = Path(docs.__file__).parent / "fonts"
    assert (folder / "DejaVuSans.ttf").stat().st_size > 500_000
    licence = (folder / "LICENSE-DejaVu.txt").read_text(encoding="utf-8")
    assert "Bitstream Vera" in licence and "Permission is hereby granted, free of charge" in licence


def test_the_bundled_font_is_the_one_that_was_downloaded():
    import hashlib
    digest = hashlib.sha256((Path(docs.__file__).parent / "fonts" / "DejaVuSans.ttf").read_bytes()).hexdigest()
    assert digest == "7da195a74c55bef988d0d48f9508bd5d849425c1770dba5d7bfc6ce9ed848954"   # dejavu-fonts-ttf-2.37.zip


def test_the_scan_decision_is_stable_and_follows_the_share():
    keys = [f"INV-{n}" for n in range(4000)]
    a = [docs.scan_decision(1, "invoice", k, 0.25) for k in keys]
    assert a == [docs.scan_decision(1, "invoice", k, 0.25) for k in keys]
    assert sum(a) / len(a) == pytest.approx(0.25, abs=0.03)
    assert a != [docs.scan_decision(2, "invoice", k, 0.25) for k in keys]
    assert not any(docs.scan_decision(1, "invoice", k, 0.0) for k in keys[:200])
    assert all(docs.scan_decision(1, "invoice", k, 1.0) for k in keys[:200])


def test_invoice_and_bank_text_carry_the_fields_a_reader_needs():
    inv = "\n".join(docs.invoice_lines(INVOICE))
    for token in ("INV-247641", "Corvane Shipping Agency", "2026-09-08", "DL-1042", "465000.00", "TOTAL DUE (USD): 930000.00"):
        assert token in inv
    bank = "\n".join(docs.bank_lines(BANK))
    for token in ("BNK-900123", "EUR-OPER", "412345.67 EUR", "Sunderhay Freight"):
        assert token in bank


def test_rendering_is_deterministic_and_pdfs_are_image_only(tmp_path):
    def make(tag):
        out, taken = tmp_path / tag, set()
        names = [docs.write_scan(docs.invoice_lines(INVOICE), SPEC, 5, DAY, f"INV-{k}", out, taken) for k in range(8)]
        return {n: (out / n).read_bytes() for n in names}
    a = make("a")
    time.sleep(1.1)                                  # a wall-clock timestamp inside a PDF would make the second run differ
    b = make("b")
    assert a == b
    assert any(n.endswith(".pdf") for n in a) and any(n.endswith(".png") for n in a)
    for name, data in a.items():
        if name.endswith(".pdf"):
            assert data.startswith(b"%PDF") and b"INV-247641" not in data and b"/Font" not in data
        else:
            assert Image.open(tmp_path / "a" / name).size == tuple(SPEC["scan_render"]["page"])


def test_file_names_are_unique_messy_and_keyless():
    import numpy as np
    rng, taken = np.random.default_rng(0), set()
    names = [docs.messy_name(rng, taken, "pdf") for _ in range(300)]
    assert len(set(names)) == 300 and not any("INV" in n or "BNK" in n or "DL-" in n for n in names)
    assert len({n.split("_")[0].split(" ")[0] for n in names}) >= 4              # several naming styles


def tesseract_path():
    for candidate in (os.environ.get("TESSERACT_CMD"), shutil.which("tesseract"), r"C:\Program Files\Tesseract-OCR\tesseract.exe",
                      r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe"):
        if candidate and Path(candidate).exists():
            return candidate
    return None


@pytest.mark.ocr
def test_ocr_can_read_the_key_fields_of_a_rendered_scan(tmp_path):
    """A spot check, not a claim of OCR accuracy on real documents: Tesseract reads the invoice and bank scans well enough
    for Phase 2B to recover the key fields (it will need the confusable-character repair described in the brief)."""
    exe = tesseract_path()
    if exe is None:
        pytest.skip("Tesseract is not installed (set TESSERACT_CMD or put it on PATH)")
    taken = set()
    inv = tmp_path / docs.write_scan(docs.invoice_lines(INVOICE), SPEC, 5, DAY, "k1", tmp_path, taken)
    bank = tmp_path / docs.write_scan(docs.bank_lines(BANK), SPEC, 5, DAY, "k2", tmp_path, taken)
    results = {}
    for path, tokens in ((inv, ["247641", "Corvane", "465000.00", "930000.00", "DL-1042", "2026-09-08"]),
                         (bank, ["900123", "412345.67", "Sunderhay", "EUR-OPER", "2026-09-09"])):
        target = path
        if path.suffix == ".pdf":                     # Tesseract reads images: use the PNG of the same page
            target = tmp_path / (path.stem + ".png")
            from deal_finance.synthetic.lifecycle import rng_for
            docs.render(docs.invoice_lines(INVOICE) if path is inv else docs.bank_lines(BANK), SPEC,
                        rng_for(5, "scan-render", DAY.isoformat(), "k1" if path is inv else "k2")).save(target)
        out = subprocess.run([exe, str(target), "stdout", "--psm", "6"], capture_output=True, text=True, timeout=120).stdout
        found = [t for t in tokens if t in out]
        results[path.name] = (len(found), len(tokens), out[:200])
        assert len(found) >= len(tokens) - 1, results[path.name]
