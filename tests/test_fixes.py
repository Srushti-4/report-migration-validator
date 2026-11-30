"""Regression tests for key normalisation, Decimal measures, entitlement gaps and the CLI."""
from decimal import Decimal

import numpy as np
import pandas as pd
import pytest

from validator.cli import main
from validator.compare import compare_reports, key_text, parse_rename
from validator.explain import build_findings
from validator.entitlements import check_entitlements, summary_frame
from validator.sources import read_databricks_table


@pytest.mark.parametrize("value, expected", [
    (2025, "2025"), (2025.0, "2025"), (np.int64(2025), "2025"), (Decimal("2025.00"), "2025"),
    (" 2025 ", "2025"), (2.5, "2.5"), (pd.Timestamp("2025-06-01"), "2025-06-01"),
    (pd.Timestamp("2025-06-01 13:30"), "2025-06-01 13:30:00"), (None, ""), (np.nan, ""),
])
def test_key_text(value, expected):
    assert key_text(value) == expected


def test_int_vs_float_keys_match():
    # A blank anywhere in a column makes pandas load whole numbers as floats (2025.0).
    legacy = pd.DataFrame({"year": [2025, 2026], "v": [1.0, 2.0]})
    migrated = pd.DataFrame({"year": [2025.0, 2026.0], "v": [1.0, 2.0]})
    assert compare_reports(legacy, migrated, ["year"]).passed


def test_timestamp_vs_date_text_keys_match():
    legacy = pd.DataFrame({"day": ["2025-06-01"], "v": [1.0]})
    migrated = pd.DataFrame({"day": [pd.Timestamp("2025-06-01")], "v": [1.0]})
    assert compare_reports(legacy, migrated, ["day"]).passed


def test_decimal_columns_are_numeric_measures():
    legacy = pd.DataFrame({"k": ["a", "b"], "revenue": [1.0, 2.1]})
    migrated = pd.DataFrame({"k": ["a", "b"], "revenue": [Decimal("1.00"), Decimal("2.10")]})
    result = compare_reports(legacy, migrated, ["k"])
    assert result.measures == ["revenue"]
    assert result.passed
    assert result.measure_totals.loc[0, "migrated_total"] == pytest.approx(3.1)


def test_databricks_reader_converts_decimals():
    class Cursor:
        description = [("k",), ("amount",)]
        def __enter__(self): return self
        def __exit__(self, *a): pass
        def execute(self, q): pass
        def fetchall(self): return [("a", Decimal("1.50")), ("b", Decimal("2.00"))]

    class Conn:
        def __enter__(self): return self
        def __exit__(self, *a): pass
        def cursor(self): return Cursor()

    df = read_databricks_table("main.default.t", "h", "/p", "tok", connect=lambda **kw: Conn())
    assert pd.api.types.is_float_dtype(df["amount"])


def _full():
    return pd.DataFrame({"id": [1, 2, 3, 4], "region": ["North", "North", "South", "South"]})


def _rules():
    return pd.DataFrame([
        {"role": "north", "column": "region", "allowed_value": "North"},
        {"role": "south", "column": "region", "allowed_value": "South"},
    ])


def test_role_without_output_fails():
    full = _full()
    results = check_entitlements(full, {"north": full[full.region == "North"]}, _rules(), ["id"])
    south = next(r for r in results if r.role == "south")
    assert south.no_output and not south.passed
    assert "no report" in summary_frame(results).set_index("role").loc["south", "result"]


def test_duplicate_rows_in_role_output_fail():
    full = _full()
    north = full[full.region == "North"]
    outputs = {"north": pd.concat([north, north.head(1)]), "south": full[full.region == "South"]}
    results = {r.role: r for r in check_entitlements(full, outputs, _rules(), ["id"])}
    assert results["north"].duplicate_rows == 1 and not results["north"].passed
    assert results["south"].passed


def test_cli_reads_excel_and_rel_tol(tmp_path):
    legacy = pd.DataFrame({"k": ["a", "b"], "v": [1000.0, 2000.0]})
    migrated = pd.DataFrame({"k": ["a", "b"], "v": [1000.5, 2001.0]})  # 0.05% off
    lp, mp = tmp_path / "legacy.xlsx", tmp_path / "migrated.csv"
    legacy.to_excel(lp, index=False)
    migrated.to_csv(mp, index=False)
    base = ["--legacy", str(lp), "--migrated", str(mp), "--keys", "k"]
    assert main(base) == 1
    assert main(base + ["--rel-tol", "0.001"]) == 0


def _pair():
    legacy = pd.DataFrame({"k": ["a", "b"], "revenue": [1.0, 2.0], "discount": [0.1, 0.2]})
    migrated = pd.DataFrame({"k": ["a", "b"], "net_revenue": [1.0, 2.0], "discount": [0.1, 0.2]})
    return legacy, migrated


def test_dropped_or_renamed_column_fails():
    legacy, migrated = _pair()
    result = compare_reports(legacy, migrated, ["k"])
    assert not result.passed
    assert result.summary["columns_missing_in_migrated"] == ["revenue"]
    assert result.summary["columns_extra_in_migrated"] == ["net_revenue"]
    assert "Columns missing in migrated report" in [f["title"] for f in build_findings(result)]


def test_rename_maps_column_and_compares_it():
    legacy, migrated = _pair()
    result = compare_reports(legacy, migrated, ["k"], rename={"revenue": "net_revenue"})
    assert result.passed and "revenue" in result.measures
    migrated.loc[0, "net_revenue"] = 5.0
    assert not compare_reports(legacy, migrated, ["k"], rename={"revenue": "net_revenue"}).passed


def test_new_column_in_migrated_is_info_only():
    legacy, migrated = _pair()
    migrated["revenue"] = migrated.pop("net_revenue")
    migrated["load_ts"] = "2025-01-01"
    result = compare_reports(legacy, migrated, ["k"])
    assert result.passed
    assert [f["severity"] for f in build_findings(result)] == ["info", "info"]


def test_parse_rename():
    assert parse_rename(" a=b , c = d ,") == {"a": "b", "c": "d"}
    assert parse_rename(None) == {}
    with pytest.raises(ValueError):
        parse_rename("a")
    with pytest.raises(ValueError):
        compare_reports(*_pair(), ["k"], rename={"revenue": "nope"})


def test_cli_rename_flag(tmp_path):
    legacy, migrated = _pair()
    lp, mp = tmp_path / "l.csv", tmp_path / "m.csv"
    legacy.to_csv(lp, index=False)
    migrated.to_csv(mp, index=False)
    base = ["--legacy", str(lp), "--migrated", str(mp), "--keys", "k"]
    assert main(base) == 1
    assert main(base + ["--rename", "revenue=net_revenue"]) == 0


def test_row_suggestions_per_status():
    from validator.explain import issues_with_suggestions
    legacy = pd.DataFrame({"k": ["a", "b", "c", "d", "e", "f"],
                           "v": [100.0, 50.0, 10.0, 0.25, 7.0, 1.0],
                           "owner": ["Ann", "Bob", "Cy", "Di", "Ed", "Flo"]})
    migrated = pd.DataFrame({"k": ["a", "b", "c", "d", "e", "g"],
                             "v": [118.0, -50.0, 10.4, 25.0, 7.0, 1.0],
                             "owner": ["Ann", "Bob", "Cy", "Di", " ED ", "Gus"]})
    issues = issues_with_suggestions(compare_reports(legacy, migrated, ["k"])).set_index("k")
    assert "+18.0%" in issues.loc["a", "suggestion"]
    assert "sign flipped" in issues.loc["b", "suggestion"]
    assert "rounding" in issues.loc["c", "suggestion"]
    assert "percent vs fraction" in issues.loc["d", "suggestion"]
    assert "case/whitespace" in issues.loc["e", "suggestion"]
    assert issues.loc["f", "suggestion"].startswith("Not in migrated")
    assert issues.loc["g", "suggestion"].startswith("Only in migrated")


def test_markdown_has_checklists_only_for_present_problems():
    from validator.explain import to_markdown
    legacy = pd.DataFrame({"k": ["a", "b"], "v": [1.0, 2.0]})
    migrated = pd.DataFrame({"k": ["a"], "v": [1.0]})
    result = compare_reports(legacy, migrated, ["k"])
    md = to_markdown(result, build_findings(result))
    assert "## What to check" in md and "Missing in migrated" in md
    assert "Extra in migrated - rows" not in md and "Data mismatch - same row" not in md
    passed = compare_reports(legacy, legacy, ["k"])
    assert "What to check" not in to_markdown(passed, build_findings(passed))
