"""Scanned documents: invoices and bank advices drawn as images, then saved as PNG or image-only PDF (what a scanner
produces). Records chosen for scanning are withheld from the structured files, so the scan is their only copy.

The font is DejaVu Sans, bundled with its licence (deal_finance/synthetic/fonts/). File names are messy and carry no key.
"""
from __future__ import annotations

import hashlib
import time
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from deal_finance.synthetic.lifecycle import rng_for

PDF_DATE = time.gmtime(946684800)   # 2000-01-01 00:00:00 UTC, the form Pillow expects
FONT_PATH = Path(__file__).resolve().parent / "fonts" / "DejaVuSans.ttf"


def scan_decision(seed: int, kind: str, key: str, share: float) -> bool:
    """Deterministic and the same for every version of a record, so a scanned invoice stays scanned."""
    h = hashlib.sha256(f"{seed}|scan|{kind}|{key}".encode()).hexdigest()
    return int(h[:8], 16) / 0xFFFFFFFF < share


def _font(size: int):
    try:
        return ImageFont.truetype(str(FONT_PATH), size)
    except OSError:  # pragma: no cover - the font ships with the package
        return ImageFont.load_default()


def invoice_lines(rows: list) -> list:
    head = rows[0]
    lines = ["INVOICE", "", f"Vendor: {head['vendor']}", f"Invoice no: {head['invoice_no']}",
             f"Invoice date: {head['invoice_date']}", f"Deal ref: {head['deal_id']}", "Currency: USD", "",
             "Line  Service      Qty        Unit  Rate         Amount (USD)"]
    total = 0.0
    for r in rows:
        lines.append(f"{r['invoice_line']:<5} {r['service']:<11} {r['quantity']:<10} {r['unit']:<5} {r['rate']:<12} "
                     f"{r['amount_usd']}")
        total += float(r["amount_usd"])
    lines += ["", f"TOTAL DUE (USD): {total:.2f}", f"Payment status: {head['payment_status']}"]
    return lines


def bank_lines(row: dict) -> list:
    return ["BANK ADVICE", "", f"Transaction ref: {row['bank_txn_id']}", f"Value date: {row['value_date']}",
            f"Account: {row['account']}", f"Debit/Credit: {row['debit_credit']}", f"Amount: {row['amount']} {row['currency']}",
            f"Counterparty: {row['counterparty']}", f"Reference: {row['reference']}", f"Deal ref: {row['deal_id']}"]


def render(lines: list, spec, rng) -> Image.Image:
    cfg = spec["scan_render"]
    w, h = int(cfg["page"][0]), int(cfg["page"][1])
    img = Image.new("L", (w, h), 255)
    draw = ImageDraw.Draw(img)
    font, big = _font(int(cfg["font_size"])), _font(int(cfg["font_size"]) + 14)
    y = 90
    for i, text in enumerate(lines):
        draw.text((90, y), text, fill=20, font=big if i == 0 else font)
        y += int(cfg["font_size"]) * 2 if i else 70
    angle = float(rng.uniform(-1, 1)) * float(cfg["rotate_deg"])
    img = img.rotate(angle, resample=Image.BICUBIC, fillcolor=255)
    noise = rng.normal(0, float(cfg["noise"]), (h, w))
    return Image.fromarray(np.clip(np.asarray(img, dtype=float) + noise, 0, 255).astype("uint8"))


_NAMES = ("scan_{n:04d}", "IMG_{n:04d}", "Document ({n})", "scan {n} final", "SKM_{n}", "doc{n}_copy", "Scan{n}")


def messy_name(rng, taken: set, ext: str) -> str:
    for _ in range(100):
        name = _NAMES[int(rng.integers(0, len(_NAMES)))].format(n=int(rng.integers(1, 9999))) + "." + ext
        if name not in taken:
            taken.add(name)
            return name
    raise RuntimeError("could not find a free scan file name")


def write_scan(lines: list, spec, seed: int, day, key: str, scan_dir: Path, taken: set) -> str:
    rng = rng_for(seed, "scan-render", day.isoformat(), key)
    img = render(lines, spec, rng)
    ext = "png" if rng.random() < 0.5 else "pdf"
    name = messy_name(rng, taken, ext)
    scan_dir.mkdir(parents=True, exist_ok=True)
    if ext == "png":
        img.save(scan_dir / name, format="PNG")
    else:
        # fixed metadata dates: Pillow would stamp the current time, which would make the same seed produce different bytes
        img.convert("RGB").save(scan_dir / name, format="PDF", resolution=150.0, creationDate=PDF_DATE, modDate=PDF_DATE)
    return name
