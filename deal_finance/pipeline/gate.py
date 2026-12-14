# ruff: noqa: E501
"""The publish gate (brief 6.4 as code). A pure function of an evidence dict and the frozen thresholds (config finance.yaml, pipeline.gate; log row 59).

A passing gate means the data is STRUCTURALLY sound: keys unique, one-to-one layers without fan-out, the as-of snapshot reproducible and free of future rows, the
reconciliation floors met, the forecast and anomaly outputs valid, and the bridge and the GL reconciliation RAN. It does NOT mean every deal walk closes: the
TERM-0001 residual is written to the manifest and shown, never gated. Light module: standard library only."""

from __future__ import annotations

FORECAST_COLUMNS = ["series", "model", "origin_date", "target_date", "step", "pred", "lo", "hi", "interval_basis", "selected"]
ANOMALY_COLUMNS = [
    "transaction_id",
    "deal_id",
    "anomaly_type",
    "anomaly_score",
    "detection_method",
    "explanation",
    "investigation_priority",
    "run_id",
]


def evaluate(evidence: dict, cfg: dict) -> dict:
    """evidence keys: layers (list of dicts with link_type, population, matched, fan_out_one_to_one), uniqueness (dict of counts), snapshot_regression (bool or None),
    leaks (dict), bridge_ran, recon_gl_ran (bool), forecast_columns, anomaly_columns (lists), control_totals_ok (bool). Returns {passed, reasons, checks}."""
    g = cfg["gate"] if "gate" in cfg else cfg
    checks, reasons = [], []

    def check(name: str, ok: bool, detail=None, required: bool = True):
        checks.append({"check": name, "status": "pass" if ok else "fail", "detail": detail})
        if required and not ok:
            reasons.append(f"{name}: {detail}")

    for layer in evidence.get("layers", []):
        lt, pop, matched = layer["link_type"], int(layer["population"]), int(layer["matched"])
        if layer.get("fan_out_one_to_one", 0) > g["max_fan_out_one_to_one"]:
            check(f"fan_out_{lt}", False, f"{layer['fan_out_one_to_one']} records with more than one AUTO link")
        floor = g["reconciliation_floor"].get(lt)
        if floor is None:
            continue
        if pop < g["reconciliation_min_population"]:
            check(f"recon_floor_{lt}", True, f"not gated: population {pop} below {g['reconciliation_min_population']}")
        else:
            share = matched / pop
            check(f"recon_floor_{lt}", share >= floor, f"matched {matched} of {pop} = {share:.2f}, floor {floor}")
    rep = evidence.get("uniqueness", {})
    bad = {k: v for k, v in rep.items() if v > g["max_uniqueness_repeats"]}
    check("keys_unique", not bad, bad or "all keys unique")
    if g["require_snapshot_regression"]:
        check("as_of_regression", evidence.get("snapshot_regression") is True, evidence.get("snapshot_regression"))
    if g["require_no_future_data"]:
        leaks = evidence.get("leaks")
        check("no_future_data", leaks is not None and not leaks, leaks)
    check("control_totals", evidence.get("control_totals_ok") is True, evidence.get("control_totals_ok"))
    if g["require_bridge_ran"]:
        check("bridge_ran", evidence.get("bridge_ran") is True, evidence.get("bridge_ran"))
    if g["require_recon_to_gl_ran"]:
        check("recon_to_gl_ran", evidence.get("recon_gl_ran") is True, evidence.get("recon_gl_ran"))
    if g["require_schema_valid_outputs"]:
        for name, need, have in (
            ("forecast_schema", FORECAST_COLUMNS, evidence.get("forecast_columns")),
            ("anomaly_schema", ANOMALY_COLUMNS, evidence.get("anomaly_columns")),
        ):
            missing = [c for c in need if c not in (have or [])]
            check(name, have is not None and not missing, missing or "valid")
    return {"passed": not reasons, "reasons": reasons, "checks": checks}
