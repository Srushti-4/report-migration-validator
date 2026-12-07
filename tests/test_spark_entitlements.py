"""Runs the Unity Catalog entitlement notebooks on local Spark and checks they agree with the pandas engine.

Local Spark has no Unity Catalog, so each role's "view" is a table holding the rows that role would see,
and the group-membership check is switched off. Skipped unless PySpark (and Java) are installed.
"""
import math
import os
import sys
from pathlib import Path

import pytest

from validator.entitlements import check_entitlements, sample_entitlement_case
from validator.sample_data import KEYS

pyspark = pytest.importorskip("pyspark")
if sys.platform == "win32" and not os.environ.get("HADOOP_HOME"):
    pytest.skip("Spark on Windows needs Hadoop's winutils.exe (HADOOP_HOME) to write tables; CI runs this on Linux.",
                allow_module_level=True)
from pyspark.sql import SparkSession  # noqa: E402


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
    """pandas -> Spark table, blanks as NULL."""
    rows = [{k: (None if isinstance(v, float) and math.isnan(v) else v) for k, v in r.items()}
            for r in df.to_dict("records")]
    spark.createDataFrame(rows).select(*df.columns).write.mode("overwrite").saveAsTable(name)

HERE = Path(__file__).resolve().parent.parent / "databricks"
CAPTURE, CHECK = HERE / "capture_role_view.py", HERE / "check_uc_entitlements.py"
SETUP, VALIDATE = HERE / "setup_sample_tables.py", HERE / "validate_report_migration.py"
SAMPLES = Path(__file__).resolve().parent.parent / "sample_data"


@pytest.fixture(scope="module")
def spark(tmp_path_factory):
    session = (SparkSession.builder.master("local[1]").appName("rmv-entitlements-test")
               .config("spark.sql.warehouse.dir", str(tmp_path_factory.mktemp("warehouse")))
               .config("spark.sql.shuffle.partitions", "2")
               .config("spark.ui.enabled", "false")
               .getOrCreate())
    yield session
    session.stop()


def _run(spark, notebook, **widgets):
    displayed = []
    ns = {"spark": spark, "display": displayed.append, "dbutils": _DbUtils(widgets)}
    exec(compile(notebook.read_text(encoding="utf-8"), str(notebook), "exec"), ns)
    return ns


def _setup(spark, prefix):
    full, rules, outputs = sample_entitlement_case()
    _save(spark, full, f"{prefix}_full")
    _save(spark, rules, f"{prefix}_rules")
    for role, rows in outputs.items():
        _save(spark, rows, f"{prefix}_view_{role}")
    return full, rules, outputs


def _capture(spark, prefix, role):
    _run(spark, CAPTURE, report_table=f"{prefix}_view_{role}", role=role, keys=",".join(KEYS),
         captures_table=f"{prefix}_captures", check_identity="false")


def _check(spark, prefix, **extra):
    return _run(spark, CHECK, full_table=f"{prefix}_full", rules_table=f"{prefix}_rules",
                captures_table=f"{prefix}_captures", keys=",".join(KEYS),
                results_table=f"{prefix}_results", **extra)


def test_check_matches_pandas_engine(spark, capsys):
    full, rules, outputs = _setup(spark, "ent")
    for role in outputs:
        _capture(spark, "ent", role)
    ns = _check(spark, "ent")

    by_role = {r["role"]: r for r in spark.table("ent_results").collect()}
    for r in check_entitlements(full, outputs, rules, KEYS):
        got = by_role[r.role]
        assert (got["leaked_rows"], got["missing_rows"], got["expected_rows"]) == \
               (len(r.leaked), len(r.missing), r.expected_rows), r.role
        assert (got["result"] == "PASS") == r.passed
    assert ns["passed"] is False and sorted(ns["failed"]) == ["finance", "south_manager"]
    assert capsys.readouterr().out.rstrip().endswith("FAIL - role(s): finance, south_manager")


def test_uncaptured_role_fails_and_latest_capture_wins(spark, capsys):
    full, rules, outputs = _setup(spark, "ent2")
    _capture(spark, "ent2", "north_manager")
    _capture(spark, "ent2", "south_manager")  # leaks East rows...
    # ...then the row filter is fixed and the role re-captured: only the latest capture counts
    _save(spark, full[full["region"] == "South"], "ent2_view_south_manager")
    _capture(spark, "ent2", "south_manager")
    ns = _check(spark, "ent2")
    results = {r["role"]: r["result"] for r in spark.table("ent2_results").collect()}
    assert results == {"north_manager": "PASS", "south_manager": "PASS", "finance": "FAIL - role not captured"}
    with pytest.raises(Exception, match="Entitlement check failed for role\\(s\\): finance"):
        _check(spark, "ent2", fail_job="true")
    assert ns["passed"] is False
    capsys.readouterr()


def test_role_that_sees_nothing_is_still_captured(spark, capsys):
    full, rules, _ = _setup(spark, "ent3")
    spark.table("ent3_full").limit(0).write.mode("overwrite").saveAsTable("ent3_view_north_manager")
    _capture(spark, "ent3", "north_manager")
    _check(spark, "ent3")
    row = {r["role"]: r for r in spark.table("ent3_results").collect()}["north_manager"]
    assert row["returned_rows"] == 0 and row["missing_rows"] == row["expected_rows"] > 0
    assert row["result"] == "FAIL"
    capsys.readouterr()


def test_setup_notebook_feeds_the_bundle_job(spark, capsys):
    """Setup -> compare -> entitlement check, the same sequence as the bundle's jobs (minus Unity Catalog)."""
    _run(spark, SETUP, catalog="", sample_dir=str(SAMPLES), apply_row_filter="false")
    keys = ",".join(KEYS)
    ns = _run(spark, VALIDATE, legacy_table="legacy_sales_report", migrated_table="migrated_sales_report",
              keys=keys, results_table="setup_results", runs_table="setup_runs")
    assert ns["passed"] is False and ns["counts"]["missing_in_migrated"] == 5
    ns = _run(spark, CHECK, full_table="migrated_sales_report", rules_table="entitlement_rules",
              captures_table="entitlement_captures", keys=keys, results_table="setup_ent_results")
    results = {r["role"]: (r["result"], r["captured_by"]) for r in spark.table("setup_ent_results").collect()}
    assert {k: v[0] for k, v in results.items()} == {"north_manager": "PASS", "south_manager": "FAIL",
                                                     "finance": "FAIL"}
    assert all(v[1] == "simulated (setup notebook)" for v in results.values())
    capsys.readouterr()
