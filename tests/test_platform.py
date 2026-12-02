"""Rules, SQL sources, Parquet, run history, the rmv entry point and the vectorised key path."""
import json
import sqlite3
from contextlib import closing
from decimal import Decimal

import numpy as np
import pandas as pd
import pytest

from validator.batch import index_html, progress, run_batch, update_history
from validator.compare import compare_aggregated, compare_reports, key_series, key_text
from validator.entry import main as rmv
from validator.explain import build_findings, to_markdown
from validator.html_report import to_html
from validator.rules import check_rules, load_rules, validate_rules
from validator.sample_data import KEYS, make_reports
from validator.sources import mask_url, read_sql, read_table_file


# ---------------------------------------------------------------- vectorised keys == key_text
@pytest.mark.parametrize("values", [
    [2025, 7, -3],
    [2025.0, 2.5, None, 1e20, float("nan")],
    pd.to_datetime(["2025-06-01", "2025-06-01 13:30", None], format="mixed"),
    [" a ", "b", None],
    [True, False],
    [Decimal("2025.00"), "2025", 2025.0, None],
])
def test_key_series_matches_key_text(values):
    s = pd.Series(values)
    assert key_series(s).tolist() == [key_text(v) for v in s]


def test_key_series_nullable_ints():
    assert key_series(pd.Series([1, None], dtype="Int64")).tolist() == ["1", ""]


# ---------------------------------------------------------------- rules
def _df():
    return pd.DataFrame({"id": [1, 2, 2, 4], "revenue": [10.0, -5.0, 3.0, None],
                         "product": ["A", "B", "TEST", "A"], "email": ["a@x.com", "bad", "c@y.org", None]})


def test_each_rule_check():
    rr = check_rules(_df(), [
        {"column": "id", "unique": True},
        {"column": "revenue", "min": 0, "not_null": True},
        {"column": "product", "allowed": ["A", "B"]},
        {"column": "email", "pattern": r"[^@]+@[^@]+\.\w+"},
        {"column": "revenue", "max": 100},
    ]).set_index("rule")
    assert rr.loc["id is unique", "migrated_violations"] == 2
    assert rr.loc["revenue >= 0", "migrated_violations"] == 1 and "-5.0" in rr.loc["revenue >= 0", "examples"]
    assert rr.loc["revenue is never blank", "migrated_violations"] == 1
    assert rr.loc["product in ['A', 'B']", "examples"] == "'TEST'"
    assert rr.loc[r"email matches /[^@]+@[^@]+\.\w+/", "migrated_violations"] == 1
    assert bool(rr.loc["revenue <= 100", "passed"])


def test_rules_report_missing_column_and_legacy_counts():
    legacy = _df().assign(product="A")
    rr = check_rules(_df(), [{"column": "product", "allowed": ["A"]}, {"column": "nope", "not_null": True}], legacy)
    assert rr.loc[0, "legacy_violations"] == 0 and rr.loc[0, "migrated_violations"] == 2  # 'B' and 'TEST'
    assert rr.loc[1, "examples"] == "column not found in the migrated report" and not rr.loc[1, "passed"]


@pytest.mark.parametrize("bad, msg", [
    ([{"min": 0}], "needs a 'column'"),
    ([{"column": "x"}], "has no check"),
    ([{"column": "x", "minimum": 0}], "unknown setting"),
    ([{"column": "x", "pattern": "("}], "invalid pattern"),
    ([{"column": "x", "allowed": "A"}], "must be a list"),
])
def test_rule_validation(bad, msg):
    with pytest.raises(ValueError, match=msg):
        validate_rules(bad)


def test_rules_fail_the_comparison_and_appear_everywhere():
    legacy, migrated = make_reports()
    rules = [{"column": "product", "allowed": ["A", "B", "C", "D", "E"]}]
    same = compare_reports(legacy, legacy, KEYS, rules=rules)
    assert same.passed and same.summary["rules_failed"] == 0
    result = compare_reports(legacy, migrated, KEYS, rules=rules)
    assert result.summary["rules_failed"] == 1 and result.summary["rule_violations"] == 2
    finding = next(f for f in build_findings(result) if f["title"].startswith("Rule failed"))
    assert "'F'" in finding["detail"] and "new in the migrated report" in finding["detail"]
    assert "## Data-quality rules" in to_markdown(result, build_findings(result))
    assert "Data-quality rules" in to_html(result, build_findings(result))
    # a clean comparison still fails when a rule breaks
    broken = legacy.copy()
    broken.loc[0, "revenue"] = -1.0
    assert not compare_reports(broken, broken, KEYS, rules=[{"column": "revenue", "min": 0}]).passed
    assert not compare_aggregated(broken, broken, ["region"], rules=[{"column": "revenue", "min": 0}]).passed


def test_load_rules_toml_and_json(tmp_path):
    t = tmp_path / "r.toml"
    t.write_text('[[rule]]\ncolumn = "revenue"\nmin = 0\n', encoding="utf-8")
    j = tmp_path / "r.json"
    j.write_text(json.dumps([{"column": "region", "not_null": True}]), encoding="utf-8")
    assert load_rules(t) == [{"column": "revenue", "min": 0}]
    assert load_rules(j) == [{"column": "region", "not_null": True}]


# ---------------------------------------------------------------- SQL sources
@pytest.fixture
def sales_db(tmp_path):
    legacy, migrated = make_reports()
    path = tmp_path / "sales.db"
    with closing(sqlite3.connect(path)) as conn:
        legacy.to_sql("legacy_sales", conn, index=False)
        migrated.to_sql("migrated_sales", conn, index=False)
    return path


def test_read_sql_query_and_table(sales_db):
    url = f"sqlite:///{sales_db}"
    df = read_sql(url, query="SELECT * FROM legacy_sales WHERE region = 'North';")
    assert len(df) == 30 and set(df["region"]) == {"North"}
    assert len(read_sql(url, table="migrated_sales")) == len(make_reports()[1])
    with pytest.raises(ValueError, match="either a SQL query or a table"):
        read_sql(url)
    with pytest.raises(ValueError, match="not a valid table name"):
        read_sql(url, table="x; DROP TABLE y")
    with pytest.raises(ValueError, match="Could not read"):
        read_sql(url, query="SELECT * FROM nope")


def test_read_sql_expands_env_vars(sales_db, monkeypatch):
    monkeypatch.setenv("SALES_DB", str(sales_db))
    assert len(read_sql("sqlite:///${SALES_DB}", table="legacy_sales")) == 120


def test_mask_url_hides_passwords():
    assert mask_url("mssql+pyodbc://sa:S3cr@t!@host/db?driver=x") == "mssql+pyodbc://sa:***@host/db?driver=x"
    assert mask_url("postgresql://u:p@h:5432/d") == "postgresql://u:***@h:5432/d"
    assert mask_url("sqlite:///x.db") == "sqlite:///x.db"


def test_cli_reads_legacy_from_database(sales_db, tmp_path):
    _, migrated = make_reports()
    mp = tmp_path / "m.csv"
    migrated.to_csv(mp, index=False)
    url = f"sqlite:///{sales_db}"
    assert rmv(["--legacy-db", url, "--legacy-query", "SELECT * FROM legacy_sales", "--migrated", str(mp),
                "--keys", "month,region,product"]) == 1
    assert rmv(["compare", "--legacy-db", url, "--legacy-query", "SELECT * FROM legacy_sales",
                "--migrated-db", url, "--migrated-query", "SELECT * FROM legacy_sales"]) == 0
    with pytest.raises(SystemExit):
        rmv(["--legacy-db", url, "--migrated", str(mp)])  # missing --legacy-query


def test_batch_with_database_source_and_rules(sales_db, tmp_path):
    cfg = tmp_path / "c.toml"
    cfg.write_text(f'''
[[report]]
name = "from db"
legacy_db = "sqlite:///{sales_db.as_posix()}"
legacy_query = "SELECT * FROM legacy_sales"
migrated_db = "sqlite:///{sales_db.as_posix()}"
migrated_query = "SELECT * FROM legacy_sales"
keys = ["month", "region", "product"]
rules = [{{ column = "revenue", min = 0 }}]
''', encoding="utf-8")
    assert run_batch(cfg)["verdict"].tolist() == ["PASS"]


# ---------------------------------------------------------------- Parquet
def test_parquet_files(tmp_path):
    pytest.importorskip("pyarrow")
    legacy, _ = make_reports()
    p = tmp_path / "legacy.parquet"
    legacy.to_parquet(p, index=False)
    assert read_table_file(p).equals(legacy)
    assert rmv(["--legacy", str(p), "--migrated", str(p)]) == 0


# ---------------------------------------------------------------- run history
def test_history_trend(tmp_path):
    hist = tmp_path / "history.csv"
    first = pd.DataFrame({"report": ["a", "b"], "verdict": ["FAIL", "FAIL"], "match_rate_pct": [50.0, 60.0]})
    second = pd.DataFrame({"report": ["a", "b"], "verdict": ["PASS", "FAIL"], "match_rate_pct": [100.0, 70.0]})
    update_history(first, hist, run_at="2026-11-01 09:00:00 UTC")
    full = update_history(second, hist, run_at="2026-11-08 09:00:00 UTC")
    assert progress(full)["passing"].tolist() == [0, 1]
    html = index_html(second.assign(compared_keys=1, mismatched=0, missing_in_migrated=0, extra_in_migrated=0,
                                    columns_missing="", keys="k", detail="", file=""), full)
    assert "1 of 2 reports passing, up from 0 last run" in html
    assert "was FAIL" in html and "same" in html


def test_history_rejects_other_csv(tmp_path):
    other = tmp_path / "h.csv"
    other.write_text("x,y\n1,2\n", encoding="utf-8")
    with pytest.raises(ValueError, match="not a validator history file"):
        update_history(pd.DataFrame({"report": ["a"], "verdict": ["PASS"], "match_rate_pct": [100.0]}), other)


def test_batch_cli_history(tmp_path):
    from pathlib import Path
    cfg = Path(__file__).resolve().parent.parent / "sample_data" / "reports.toml"
    hist = tmp_path / "h.csv"
    assert rmv(["batch", str(cfg), "--out-dir", str(tmp_path / "out"), "--history", str(hist)]) == 1
    assert rmv(["batch", str(cfg), "--out-dir", str(tmp_path / "out"), "--history", str(hist)]) == 1
    assert len(pd.read_csv(hist)) == 8
    assert "Migration progress" in (tmp_path / "out" / "index.html").read_text(encoding="utf-8")


# ---------------------------------------------------------------- rmv entry point
def test_rmv_version_and_dispatch(capsys):
    assert rmv(["--version"]) == 0 and capsys.readouterr().out.startswith("rmv ")
    assert rmv(["--sample"]) == 1
    assert rmv(["compare", "--sample"]) == 1


def test_large_frame_keys_stay_correct():
    n = 50_000
    rng = np.random.default_rng(1)
    legacy = pd.DataFrame({"id": np.arange(n), "v": rng.uniform(0, 100, n).round(2)})
    migrated = legacy.assign(id=legacy["id"].astype(float))  # 1.0 vs 1 must still match
    migrated.loc[::1000, "v"] += 5
    r = compare_reports(legacy, migrated, ["id"])
    assert r.summary["mismatched"] == 50 and r.summary["missing_in_migrated"] == 0
    assert set(r.issues()["mismatched_columns"]) == {"v"}
