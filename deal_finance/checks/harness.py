"""Verification checks. Every check records its result in a CheckLog (which becomes part of the run manifest) and a
failed check raises CheckFailure: nothing passes silently and nothing fails silently."""
from __future__ import annotations

from dataclasses import dataclass, field

import pandas as pd

from deal_finance.settings import finance_config


class CheckFailure(AssertionError):
    pass


@dataclass
class CheckLog:
    """Collects check results for one run."""

    results: list = field(default_factory=list)

    def record(self, name: str, status: str, detail: dict) -> dict:
        row = {"check": name, "status": status, "detail": detail}
        self.results.append(row)
        return row

    @property
    def failed(self) -> list:
        return [r for r in self.results if r["status"] == "fail"]

    @property
    def ok(self) -> bool:
        return not self.failed

    def to_manifest(self) -> dict:
        return {"checks": list(self.results), "n_checks": len(self.results), "n_failed": len(self.failed)}

    def raise_if_failed(self) -> None:
        if self.failed:
            raise CheckFailure("; ".join(f"{r['check']}: {r['detail']}" for r in self.failed))


def _finish(log: CheckLog | None, name: str, ok: bool, detail: dict) -> dict:
    row = {"check": name, "status": "pass" if ok else "fail", "detail": detail}
    if log is not None:
        log.record(name, row["status"], detail)
    if not ok:
        raise CheckFailure(f"{name}: {detail}")
    return row


def assert_unique_key(df: pd.DataFrame, keys, label: str, log: CheckLog | None = None) -> dict:
    keys = [keys] if isinstance(keys, str) else list(keys)
    dup_rows = int(df.duplicated(keys, keep=False).sum())
    null_keys = int(df[keys].isna().any(axis=1).sum())
    detail = {"keys": keys, "rows": len(df), "rows_in_duplicate_groups": dup_rows, "rows_with_null_key": null_keys}
    return _finish(log, f"unique_key:{label}", dup_rows == 0, detail)


def assert_rowcount(label: str, actual: int, expected: int | None = None, minimum: int | None = None,
                    maximum: int | None = None, tolerance: int | None = None, log: CheckLog | None = None) -> dict:
    if expected is None and minimum is None and maximum is None:
        raise ValueError("assert_rowcount needs expected, minimum or maximum")
    if tolerance is None:
        tolerance = finance_config()["checks"]["rowcount_tolerance"]
    ok = True
    if expected is not None:
        ok = ok and abs(actual - expected) <= tolerance
    if minimum is not None:
        ok = ok and actual >= minimum
    if maximum is not None:
        ok = ok and actual <= maximum
    detail = {"actual": int(actual), "expected": expected, "minimum": minimum, "maximum": maximum, "tolerance": tolerance}
    return _finish(log, f"rowcount:{label}", ok, detail)


def population_report(label: str, before: int, after: int, log: CheckLog | None = None) -> dict:
    """Records how many rows a filter or dropna removed. Informational: it never fails, but it is always logged."""
    detail = {"before": int(before), "after": int(after), "removed": int(before - after)}
    row = {"check": f"population:{label}", "status": "info", "detail": detail}
    if log is not None:
        log.record(row["check"], "info", detail)
    return row


def assert_no_future_data(df: pd.DataFrame, date_column: str, as_of, label: str, log: CheckLog | None = None) -> dict:
    """Fails if any row is dated after as_of (a date or timestamp)."""
    as_of_ts = pd.Timestamp(as_of)
    dates = pd.to_datetime(df[date_column], errors="coerce")
    if dates.dt.tz is not None and as_of_ts.tzinfo is None:
        as_of_ts = as_of_ts.tz_localize(dates.dt.tz)
    late = int((dates > as_of_ts).sum())
    detail = {"column": date_column, "as_of": str(as_of_ts), "rows_after_as_of": late, "rows": len(df)}
    return _finish(log, f"no_future_data:{label}", late == 0, detail)


def control_total(label: str, computed: float, expected: float, abs_tol: float | None = None,
                  rel_tol: float | None = None, log: CheckLog | None = None) -> dict:
    cfg = finance_config()["checks"]
    abs_tol = cfg["control_total_abs_tolerance"] if abs_tol is None else abs_tol
    rel_tol = cfg["control_total_rel_tolerance"] if rel_tol is None else rel_tol
    diff = float(computed) - float(expected)
    allowed = max(abs_tol, rel_tol * abs(float(expected)))
    detail = {"computed": float(computed), "expected": float(expected), "difference": diff, "allowed": allowed}
    return _finish(log, f"control_total:{label}", abs(diff) <= allowed, detail)


def checked_merge(left: pd.DataFrame, right: pd.DataFrame, on, label: str, expect: str = "many_to_one",
                  how: str = "left", log: CheckLog | None = None) -> pd.DataFrame:
    """A join that asserts its cardinality before and its row count after. `expect` is "many_to_one" (the right side
    must be unique on the key) or "one_to_one" (both sides unique). A left join must return exactly len(left) rows."""
    keys = [on] if isinstance(on, str) else list(on)
    if expect not in ("many_to_one", "one_to_one"):
        raise ValueError("expect must be many_to_one or one_to_one")
    assert_unique_key(right, keys, f"{label}:right", log)
    if expect == "one_to_one":
        assert_unique_key(left, keys, f"{label}:left", log)
    merged = left.merge(right, on=keys, how=how)
    if how == "left":
        assert_rowcount(f"{label}:after_join", len(merged), expected=len(left), tolerance=0, log=log)
    return merged
