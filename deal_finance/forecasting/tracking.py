r"""MLflow logging for the forecasting study (local ./mlruns; experiment oil_gas_forecasting). The Windows detail from SRC_Project_B is kept: a bare drive-letter path is read as a
URI scheme, so a local path is turned into a file:// URI. Nothing here makes a network call; tests pass a temporary directory."""

# ruff: noqa: E501

from __future__ import annotations

from pathlib import Path

EXPERIMENT = "oil_gas_forecasting"


def tracking_uri(value) -> str:
    v = str(value)
    return v if "://" in v else Path(v).resolve().as_uri()


def log_world(mlruns, run_name: str, params: dict, series_results: dict, artifacts: list | None = None) -> str:
    """One parent run per world; one nested run per (series, model) with its metrics. Returns the parent run id."""
    import os

    os.environ.setdefault("MLFLOW_ALLOW_FILE_STORE", "true")      # mlflow 3.18 puts the ./mlruns file store in maintenance mode; the brief asks for a local ./mlruns (decision D4)
    import mlflow

    mlflow.set_tracking_uri(tracking_uri(mlruns))
    mlflow.set_experiment(EXPERIMENT)
    with mlflow.start_run(run_name=run_name) as parent:
        mlflow.log_params({k: str(v)[:250] for k, v in params.items()})
        for series, res in series_results.items():
            for row in res["leaderboard"]:
                with mlflow.start_run(run_name=f"{series}/{row['model']}", nested=True):
                    mlflow.log_params({"series": series, "model": row["model"], "selected": str(res["selection"].get("selected") == row["model"])})
                    mlflow.log_metrics({k: float(v) for k, v in row.items() if isinstance(v, (int, float)) and v == v})
        for a in artifacts or []:
            mlflow.log_artifact(str(a))
        return parent.info.run_id
