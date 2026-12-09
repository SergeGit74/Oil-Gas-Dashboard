"""Builds the synthetic raw files, one recorded day ("drop") at a time. SYNTHETIC DATA ONLY.

Layout under the synth folder (gitignored):
  history/<day>/, baseline/<day>/, batches/<day>/   the six CSVs in the sample layout (+ deal_id in trades) and scans/
  _truth/<day>/                        mess_truth, anomalies, facts, scans, clean rows (write-only; see truth.py)
  baseline_counts.json                 frozen row counts of history + baseline, written once; n_rows is the cap base

The baseline is anchored once: fixed (the configured end date) or first_run (the day before the first desk date), then
stored in the registry together with the warm-up length; later changes to the configuration are ignored. Rows reach a drop by
their recorded_at date, so a late invoice is a row in a later drop than its invoice_date. The warm-up days before the baseline
are ordinary drops of kind "history" (each row sits in the drop of its true recorded date; there is no opening load). Re-running
a day returns the stored drop (checksum verified).

Cap (SYNTH_MAX_TOTAL_MULTIPLIER): all rows ever generated may not exceed multiplier x the frozen baseline count. That count
is every row recorded from the history start through the baseline end (history and baseline drops together; baseline_counts.json
"n_rows"). Once the running total reaches the cap, new days are "events-only": no new deals, only the remaining lifecycle of
existing deals. The baseline is counted once, at its frozen size, and no days are back-filled before the anchor.
"""
from __future__ import annotations

import copy
import csv
import datetime as dt
import hashlib
import json
import shutil
from dataclasses import dataclass
from pathlib import Path

from deal_finance import registry
from deal_finance.settings import registry_dir, synth_dir
from deal_finance.synthetic import documents, tables
from deal_finance.synthetic.mess import MessLog, apply_mess
from deal_finance.synthetic.spec import Spec, load_spec
from deal_finance.synthetic.truth import TruthWriter
from deal_finance.synthetic.world import ALL_TABLES, World

ONE = dt.timedelta(days=1)


class IntegrityError(RuntimeError):
    pass


@dataclass
class DropInfo:
    day: dt.date
    kind: str
    path: Path
    n_rows: int
    n_documents: int
    checksum: str
    events_only: bool
    reused: bool = False


def _checksum(folder: Path) -> str:
    h = hashlib.sha256()
    for p in sorted(x for x in folder.rglob("*") if x.is_file()):
        h.update(p.relative_to(folder).as_posix().encode())
        h.update(p.read_bytes())
    return h.hexdigest()


def dashboard_price_provider(store=None):
    """Real Brent closes from the dashboard store (indicative public proxies) as {date: price}.get, read-only."""
    from deal_finance.assumptions.dashboard_reader import market_context

    frame = market_context(store, days=400)["prices"]
    table = {r.valid_date.date(): float(r.price) for r in frame.itertuples()} if len(frame) else {}
    return table.get


class Engine:
    def __init__(self, spec: Spec | None = None, seed: int | None = None, synth_root=None, registry_root=None,
                 real_price_provider=None, write_links: bool = True):
        from deal_finance.settings import seed as default_seed

        self.spec = spec or load_spec()
        self.seed = default_seed() if seed is None else int(seed)
        self.root = Path(synth_root) if synth_root else synth_dir()
        self.reg = Path(registry_root) if registry_root else registry_dir()
        self.truth = TruthWriter(self.root / "_truth")
        self.real_prices = real_price_provider
        self.write_links = bool(write_links)       # link truth is additive: False reproduces the old truth store exactly
        self._world: World | None = None
        self._baseline: dict | None = None

    # ---- baseline anchoring -------------------------------------------------
    def ensure_baseline(self, desk_date: dt.date | None = None) -> dict:
        """The frozen baseline {baseline_id, start, end, days, history_start, warmup_days}. Created on the first call and
        never changed afterwards: the registry wins over later configuration."""
        if self._baseline:
            return self._baseline
        rows = registry.read("synthetic_baseline", self.reg)
        if len(rows):
            r = rows.iloc[0]
            start, end = dt.date.fromisoformat(r["baseline_start"]), dt.date.fromisoformat(r["baseline_end"])
            stored_warm = r["warmup_days"]
            warm = int(stored_warm) if stored_warm is not None and stored_warm == stored_warm else self.spec.warmup_days
            self._baseline = {"baseline_id": r["baseline_id"], "start": start, "end": end, "days": int(r["baseline_days"]),
                              "warmup_days": warm, "history_start": start - dt.timedelta(days=warm)}
            return self._baseline
        days = self.spec.baseline_days
        if self.spec.anchor_mode == "first_run":
            end = (desk_date or dt.date.today()) - ONE
        else:
            end = self.spec.configured_end()
        start = end - dt.timedelta(days=days - 1)
        bid = f"B{end:%Y%m%d}-s{self.seed}"
        warm = self.spec.warmup_days
        registry.upsert("synthetic_baseline", {
            "baseline_id": bid, "baseline_start": start.isoformat(), "baseline_end": end.isoformat(), "baseline_days": days,
            "history_start": (start - dt.timedelta(days=warm)).isoformat(), "warmup_days": warm,
            "seed": self.seed, "profile": self.spec.profile, "spec_fingerprint": self.spec.fingerprint,
            "anchor_mode": self.spec.anchor_mode, "created_at": dt.datetime.now(dt.timezone.utc).isoformat()}, self.reg)
        self._baseline = {"baseline_id": bid, "start": start, "end": end, "days": days, "warmup_days": warm,
                          "history_start": start - dt.timedelta(days=warm)}
        return self._baseline

    def world(self) -> World:
        if self._world is None:
            b = self.ensure_baseline()
            if b["warmup_days"] != self.spec.warmup_days:
                raise IntegrityError(f"the warm-up was {b['warmup_days']} days when the baseline was anchored and is now "
                                     f"{self.spec.warmup_days}; the registry wins, so restore the setting")
            flags = [dt.date.fromisoformat(r.batch_id) for r in registry.read("synthetic_batches", self.reg).itertuples()
                     if r.events_only]
            self._world = World(self.spec, self.seed, b["start"], flags)
        return self._world

    # ---- registry views ------------------------------------------------------
    def _batches(self):
        return registry.read("synthetic_batches", self.reg)

    def _row_for(self, day: dt.date):
        rows = self._batches()
        match = rows[rows["batch_id"] == day.isoformat()]
        return match.iloc[0] if len(match) else None

    def baseline_rows(self) -> int:
        b = self.ensure_baseline()
        rows = self._batches()
        return int(rows[rows["batch_id"] <= b["end"].isoformat()]["n_rows"].sum())

    def cap_rows(self) -> float:
        return self.spec.max_total_multiplier * self.baseline_rows()

    def total_rows_before(self, day: dt.date) -> int:
        rows = self._batches()
        return int(rows[rows["batch_id"] < day.isoformat()]["n_rows"].sum())

    # ---- building ------------------------------------------------------------
    def build_through(self, until: dt.date, desk_date: dt.date | None = None) -> list:
        """Build every missing day from the baseline start through `until`, in order. Returns the DropInfo list."""
        b = self.ensure_baseline(desk_date)
        out, day = [], b["history_start"]
        while day <= until:
            out.append(self.build_day(day))
            day += ONE
        return out

    def build_day(self, day: dt.date) -> DropInfo:
        b = self.ensure_baseline()
        if day < b["history_start"]:
            raise ValueError(f"{day} is before the history start {b['history_start']}")
        kind = "history" if day < b["start"] else ("baseline" if day <= b["end"] else "batch")
        folder = self.root / {"history": "history", "baseline": "baseline", "batch": "batches"}[kind] / day.isoformat()
        stored = self._row_for(day)
        if stored is not None:
            if not folder.exists() or _checksum(folder) != stored["checksum"]:
                raise IntegrityError(f"stored drop {day} is missing or was changed (checksum differs); refusing to rebuild")
            return DropInfo(day, kind, folder, int(stored["n_rows"]), int(stored["n_documents"]), stored["checksum"],
                            bool(stored["events_only"]), reused=True)
        if day > b["history_start"] and self._row_for(day - ONE) is None:
            raise ValueError(f"build the days in order: {day - ONE} has not been built")
        events_only = kind == "batch" and self.total_rows_before(day) >= self.cap_rows()
        world = self.world()
        if (day in world.events_only) != events_only:
            world.set_events_only(day, events_only)
        info = self._write_drop(day, kind, folder, world, events_only)
        if day == b["end"]:
            self._freeze_baseline_counts()
        return info

    def _write_drop(self, day, kind, folder: Path, world: World, events_only: bool) -> DropInfo:
        spec, seed = self.spec, self.seed
        clean = world.clean_drop(day)
        facts = list(clean.facts)
        # real prices (after the baseline only): the crude reference row, each marked by source
        if kind == "batch" and self.real_prices is not None:
            from deal_finance.assumptions.market_assumptions import assumptions
            crude = assumptions()["crude_reference"]["benchmark"]
            px = self.real_prices(day)
            if px is not None:
                carry = float(spec["lifecycle"]["curve_carry_per_month"])
                for row in clean.tables["price_feeds"]:
                    if row["benchmark"] == crude:
                        m = 1 if row["curve_month"] == "M+1" else 0
                        row.update({"price_usd_bbl_or_mt": round(px * (1 + carry * m), 2), "source": spec["vocabulary_extra"][
                            "price_source_real"], "assessment_type": "Indicative"})
                facts.append({"scenario": "", "kind": "price_source", "deal_id": "",
                              "data": {"date": day.isoformat(), "benchmark": crude, "price_source": "real_proxy"}})
        raw = {t: [tables.to_raw(t, r) for r in clean.tables[t]] for t in ALL_TABLES}
        # scans: withheld from the structured files (the scan is their only copy)
        taken: set = set()
        scans_truth: list = []
        forced_nos = world.forced_scan_invoice_nos()
        withheld: dict = {t: set() for t in ALL_TABLES}
        share_inv, share_bank = float(spec["scan_share"]["invoices"]), float(spec["scan_share"]["bank"])
        shadow = copy.deepcopy(raw)
        folder_tmp = folder.with_name(folder.name + ".tmp")
        if folder_tmp.exists():
            shutil.rmtree(folder_tmp)
        by_no: dict = {}
        for row in raw["invoice_settlement"]:
            no = row["invoice_no"]
            if no in forced_nos or documents.scan_decision(seed, "invoice", no, share_inv):
                withheld["invoice_settlement"].add(row["_uid"])
                if row["_kind"] != "status_update":
                    by_no.setdefault(no, []).append(row)
        for no, rows in sorted(by_no.items()):
            name = documents.write_scan(documents.invoice_lines(rows), spec, seed, day, no, folder_tmp / "scans", taken)
            scans_truth.append({"file": name, "doc_type": "invoice", "key": no, "fields": {"rows": [
                {k: v for k, v in r.items() if not k.startswith("_")} for r in rows]}})
        for row in raw["bank_statements"]:
            if documents.scan_decision(seed, "bank", row["bank_txn_id"], share_bank):
                withheld["bank_statements"].add(row["_uid"])
                name = documents.write_scan(documents.bank_lines(row), spec, seed, day, row["bank_txn_id"], folder_tmp / "scans",
                                            taken)
                scans_truth.append({"file": name, "doc_type": "bank_advice", "key": row["bank_txn_id"], "fields": {"rows": [
                    {k: v for k, v in row.items() if not k.startswith("_")}]}})
        scan_of = {}
        for s in scans_truth:
            for r in s["fields"]["rows"]:
                scan_of[(s["doc_type"], s["key"])] = s["file"]
        for t in ("invoice_settlement", "bank_statements"):
            raw[t] = [r for r in raw[t] if r["_uid"] not in withheld[t]]
        log = apply_mess(raw, spec, seed, day, MessLog())
        # write files
        folder_tmp.mkdir(parents=True, exist_ok=True)
        row_numbers, locations, n_rows = {}, {}, 0
        for t in ALL_TABLES:
            path = folder_tmp / tables.FILE_NAMES[t]
            cols = tables.columns(t)
            with open(path, "w", newline="", encoding="utf-8") as f:
                w = csv.writer(f, lineterminator="\n")
                w.writerow(cols)
                for n, r in enumerate(raw[t], start=1):
                    w.writerow([r[c] for c in cols])
                    row_numbers[(t, r["_uid"])] = n
                    locations[r["_uid"]] = {"file": tables.FILE_NAMES[t], "row": n}
                n_rows += len(raw[t])
        for t, uids in withheld.items():
            for u in uids:
                key = u.split("|")[1].rsplit("-", 1)[0] if t == "invoice_settlement" else u.split("|")[1]
                f = scan_of.get(("invoice" if t == "invoice_settlement" else "bank_advice", key))
                locations[u] = {"scan": f}
        clean_rows = {}
        for t in ALL_TABLES:
            clean_rows[t] = [{**{c: r[c] for c in tables.columns(t)}, "_uid": r["_uid"], "_kind": r["_kind"],
                              "_withheld": "1" if r["_uid"] in withheld[t] else "0", "_deal": r["_deal"]} for r in shadow[t]]
        # swap the finished folder in, then truth, then registry
        if folder.exists():
            shutil.rmtree(folder)
        folder.parent.mkdir(parents=True, exist_ok=True)
        folder_tmp.rename(folder)
        self.truth.write_drop(day, log.rows, clean.anomalies, facts, clean_rows, scans_truth, row_numbers, locations)
        if self.write_links:
            self.truth.write_links(day, clean.links)
        if day == self.ensure_baseline()["history_start"]:
            self.truth.write_global("weekday_multipliers", {"tables": spec["weekday_multipliers"], "profile": spec.profile,
                                                            "seed": self.seed, "fingerprint": spec.fingerprint})
        checksum = _checksum(folder)
        registry.upsert("synthetic_batches", {
            "batch_id": day.isoformat(), "batch_date": day.isoformat(), "seed": self.seed, "n_rows": n_rows,
            "n_documents": len(scans_truth), "checksum": checksum, "kind": kind, "events_only": events_only,
            "created_at": dt.datetime.now(dt.timezone.utc).isoformat()}, self.reg)
        return DropInfo(day, kind, folder, n_rows, len(scans_truth), checksum, events_only)

    def _freeze_baseline_counts(self) -> None:
        b = self.ensure_baseline()
        rows = self._batches()
        rows = rows[rows["batch_id"] <= b["end"].isoformat()]
        hist = rows[rows["kind"] == "history"]
        counts = {"baseline_id": b["baseline_id"], "days": int(len(rows)), "n_rows": int(rows["n_rows"].sum()),
                  "definition": "n_rows = every row recorded from the history start through the baseline end (the cap base)",
                  "history_days": int(len(hist)), "history_rows": int(hist["n_rows"].sum()),
                  "baseline_days": int(len(rows) - len(hist)), "baseline_rows": int(rows["n_rows"].sum() - hist["n_rows"].sum()),
                  "n_documents": int(rows["n_documents"].sum()),
                  "per_day": {r.batch_id: int(r.n_rows) for r in rows.itertuples()}}
        path = self.root / "baseline_counts.json"
        if path.exists():
            if json.loads(path.read_text(encoding="utf-8")) != counts:
                raise IntegrityError("baseline_counts.json exists and differs from the rebuilt baseline")
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(counts, indent=2, sort_keys=True), encoding="utf-8")
        stored = registry.read("synthetic_baseline", self.reg).iloc[0]
        registry.upsert("synthetic_baseline", {
            "baseline_id": b["baseline_id"], "baseline_start": b["start"].isoformat(), "baseline_end": b["end"].isoformat(),
            "baseline_days": b["days"], "history_start": b["history_start"].isoformat(), "warmup_days": b["warmup_days"],
            "seed": self.seed, "profile": stored["profile"],
            "spec_fingerprint": stored["spec_fingerprint"], "anchor_mode": stored["anchor_mode"],
            "created_at": stored["created_at"], "n_rows": counts["n_rows"]}, self.reg)
