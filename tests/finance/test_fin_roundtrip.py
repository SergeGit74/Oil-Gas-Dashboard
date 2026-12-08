"""Parquet round trip under pandas 3.0 string dtypes, with and without DuckDB."""
import datetime as dt
from decimal import Decimal

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import pytest


def sample_frame():
    return pd.DataFrame({
        "deal_id": pd.Series(["DL-1001", "DL-1002", None, "DL-1004"], dtype="string"),
        "name": ["Halvorsen Basin Energy", "", "Zoë ñ", "Quillon Ridge Trading"],       # default string dtype in pandas 3
        "qty": pd.array([100, None, 300, 400], dtype="Int64"),
        "price": [1.5, float("nan"), 3.25, 4.0],
        "valid_date": pd.to_datetime(["2026-07-23", "2026-07-24", None, "2026-09-22"]),
        "flag": pd.array([True, False, None, True], dtype="boolean"),
    })


def test_pandas_version_and_default_string_dtype_are_what_we_assume():
    assert int(pd.__version__.split(".")[0]) >= 3
    assert pd.Series(["a"]).dtype == pd.StringDtype(na_value=float("nan")) or str(pd.Series(["a"]).dtype) == "str"


def test_parquet_round_trip_with_pandas_and_pyarrow(tmp_path):
    df = sample_frame()
    path = tmp_path / "t.parquet"
    df.to_parquet(path, engine="pyarrow")
    back = pd.read_parquet(path, engine="pyarrow")
    pd.testing.assert_frame_equal(back, df)
    assert str(back["name"].dtype) == str(df["name"].dtype)
    assert back["qty"].dtype == pd.Int64Dtype() and back["valid_date"].isna().sum() == 1


def test_decimal_and_date_columns_survive(tmp_path):
    table = pa.table({"amount": pa.array([Decimal("12.345"), None], pa.decimal128(18, 3)),
                      "d": pa.array([dt.date(2026, 9, 1), None], pa.date32())})
    path = tmp_path / "d.parquet"
    pq.write_table(table, path)
    back = pq.read_table(path)
    assert back.schema == table.schema and back.to_pylist() == table.to_pylist()
    assert pd.read_parquet(path, engine="pyarrow")["amount"].iloc[0] == Decimal("12.345")


def test_duckdb_reads_what_pandas_wrote_and_agrees(tmp_path):
    duckdb = pytest.importorskip("duckdb")
    df = sample_frame()
    path = tmp_path / "t.parquet"
    df.to_parquet(path, engine="pyarrow")
    con = duckdb.connect()
    got = con.execute(f"SELECT * FROM read_parquet('{path.as_posix()}') ORDER BY deal_id NULLS LAST").df()
    assert len(got) == len(df) and list(got.columns) == list(df.columns)
    assert con.execute(f"SELECT count(*) FROM read_parquet('{path.as_posix()}') WHERE deal_id IS NULL").fetchone()[0] == 1
    assert con.execute(f"SELECT sum(qty), count(price), max(valid_date) FROM read_parquet('{path.as_posix()}')").fetchone() == (
        800, 3, dt.datetime(2026, 9, 22))
    assert sorted(x for x in got["name"]) == sorted(df["name"])
    con.close()


def test_duckdb_written_parquet_reads_back_in_pandas(tmp_path):
    duckdb = pytest.importorskip("duckdb")
    path = tmp_path / "w.parquet"
    con = duckdb.connect()
    con.execute(f"COPY (SELECT 'DL-1' AS deal_id, 5::BIGINT AS qty, DATE '2026-09-01' AS d, NULL::VARCHAR AS note) "
                f"TO '{path.as_posix()}' (FORMAT parquet)")
    back = pd.read_parquet(path, engine="pyarrow")
    assert back["deal_id"].iloc[0] == "DL-1" and back["qty"].iloc[0] == 5 and back["note"].isna().iloc[0]
    assert pd.Timestamp(back["d"].iloc[0]) == pd.Timestamp("2026-09-01")
    con.close()
