"""Runs the Databricks notebook on a local Spark session and checks it agrees with the pandas engine.

Skipped unless PySpark (and Java) are installed; CI runs it in a separate `spark` job.
"""
import math
import os
import sys
from pathlib import Path

import pytest

from validator.compare import compare_reports
from validator.sample_data import KEYS, make_reports

pyspark = pytest.importorskip("pyspark")
if sys.platform == "win32" and not os.environ.get("HADOOP_HOME"):
    pytest.skip("Spark on Windows needs Hadoop's winutils.exe (HADOOP_HOME) to write tables; CI runs this on Linux.",
                allow_module_level=True)
from pyspark.sql import SparkSession  # noqa: E402

NOTEBOOK = Path(__file__).resolve().parent.parent / "databricks" / "validate_report_migration.py"


@pytest.fixture(scope="module")
def spark(tmp_path_factory):
    warehouse = tmp_path_factory.mktemp("warehouse")
    session = (SparkSession.builder.master("local[1]").appName("rmv-notebook-test")
               .config("spark.sql.warehouse.dir", str(warehouse))
               .config("spark.sql.shuffle.partitions", "2")
               .config("spark.ui.enabled", "false")
               .getOrCreate())
    yield session
    session.stop()


class _Widgets:
    def __init__(self, values):
        self.values = dict(values)

    def text(self, name, default):
        self.values.setdefault(name, default)

    def get(self, name):
        return self.values[name]


class _DbUtils:
    def __init__(self, values):
        self.widgets = _Widgets(values)


def _save(spark, df, name):
    """pandas -> Spark table, blanks as NULL (works with any pandas version)."""
    rows = [{k: (None if isinstance(v, float) and math.isnan(v) else v) for k, v in r.items()}
            for r in df.to_dict("records")]
    spark.createDataFrame(rows).select(*df.columns).write.mode("overwrite").saveAsTable(name)


def _run_notebook(spark, legacy_table, migrated_table, results_table, **widgets):
    displayed = []
    ns = {
        "spark": spark,
        "display": displayed.append,
        "dbutils": _DbUtils({"legacy_table": legacy_table, "migrated_table": migrated_table,
                             "results_table": results_table, "runs_table": f"{results_table}_runs",
                             "keys": ",".join(KEYS), **widgets}),
    }
    exec(compile(NOTEBOOK.read_text(encoding="utf-8"), str(NOTEBOOK), "exec"), ns)
    return ns


def test_notebook_matches_pandas_engine(spark, capsys):
    legacy, migrated = make_reports()
    _save(spark, legacy, "legacy_sales_report")
    _save(spark, migrated, "migrated_sales_report")

    ns = _run_notebook(spark, "legacy_sales_report", "migrated_sales_report", "validation_results")
    out = capsys.readouterr().out

    counts = {r["status"]: r["count"] for r in spark.table("validation_results").groupBy("status").count().collect()}
    expected = compare_reports(legacy, migrated, KEYS).summary
    assert counts == {"match": expected["matched"], "mismatch": expected["mismatched"],
                      "missing_in_migrated": expected["missing_in_migrated"],
                      "extra_in_migrated": expected["extra_in_migrated"]}
    assert ns["passed"] is False and out.rstrip().endswith("FAIL")
    assert f"Match rate: {expected['match_rate_pct']:.2f}%" in out

    # every problem row carries a suggestion; matched rows carry none
    rows = spark.table("validation_results").select("status", "suggestion").collect()
    assert all(r["suggestion"] for r in rows if r["status"] != "match")
    assert not any(r["suggestion"] for r in rows if r["status"] == "match")
    assert any("Not in migrated" in r["suggestion"] for r in rows if r["status"] == "missing_in_migrated")


def test_notebook_passes_identical_reports(spark, capsys):
    legacy, _ = make_reports()
    _save(spark, legacy, "legacy_copy")
    ns = _run_notebook(spark, "legacy_copy", "legacy_copy", "validation_results_same")
    assert ns["passed"] is True and capsys.readouterr().out.rstrip().endswith("PASS")


def test_notebook_renames_and_dropped_columns(spark, capsys):
    legacy, _ = make_reports()
    _save(spark, legacy.rename(columns={"revenue": "net_revenue"}), "renamed_report")
    _save(spark, legacy, "legacy_for_rename")

    # without the mapping, the renamed column counts as dropped -> FAIL
    ns = _run_notebook(spark, "legacy_for_rename", "renamed_report", "validation_results_rn")
    assert ns["columns_missing"] == ["revenue"] and ns["passed"] is False
    # with the mapping, revenue is compared again -> PASS
    ns = _run_notebook(spark, "legacy_for_rename", "renamed_report", "validation_results_rn",
                       renames="revenue=net_revenue")
    assert ns["columns_missing"] == [] and "revenue" in ns["measures"] and ns["passed"] is True
    capsys.readouterr()


def test_notebook_records_run_history_and_gates_the_job(spark, capsys):
    legacy, migrated = make_reports()
    _save(spark, legacy, "legacy_gate")
    _save(spark, migrated, "migrated_gate")
    _run_notebook(spark, "legacy_gate", "legacy_gate", "results_gate")             # PASS run
    with pytest.raises(Exception, match="Report validation FAILED"):
        _run_notebook(spark, "legacy_gate", "migrated_gate", "results_gate", fail_job="true")
    runs = spark.table("results_gate_runs").orderBy("validated_at").collect()
    expected = compare_reports(legacy, migrated, KEYS).summary
    assert [r["verdict"] for r in runs] == ["PASS", "FAIL"]
    assert runs[1]["missing_in_migrated"] == expected["missing_in_migrated"]
    assert runs[1]["match_rate_pct"] == expected["match_rate_pct"]
    capsys.readouterr()
