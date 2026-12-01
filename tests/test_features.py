"""Batch runs, key detection, column profiling, summary-level comparison and the HTML report."""
from pathlib import Path

import pandas as pd
import pytest

from validator.batch import main as batch_main
from validator.batch import run_batch
from validator.cli import main as cli_main
from validator.compare import compare_aggregated, compare_reports, rollup
from validator.explain import build_findings
from validator.html_report import to_html
from validator.keys import suggest_keys
from validator.profile import profile_columns
from validator.sample_data import KEYS, make_reports

SAMPLE_CONFIG = Path(__file__).resolve().parent.parent / "sample_data" / "reports.toml"


# ---------------------------------------------------------------- key detection
def test_suggest_keys_on_sample():
    legacy, migrated = make_reports()
    assert suggest_keys(legacy, migrated) == KEYS


def test_suggest_keys_prefers_single_id_and_skips_measures():
    df = pd.DataFrame({"amount": [1.5, 2.5, 3.5], "order_id": [10, 11, 12], "region": ["N", "N", "S"]})
    assert suggest_keys(df) == ["order_id"]


def test_suggest_keys_skips_columns_with_blanks_and_absent_in_migrated():
    df = pd.DataFrame({"code": ["a", None, "c"], "day": ["d1", "d2", "d2"], "shop": ["x", "y", "z"]})
    assert suggest_keys(df) == ["shop"]
    assert suggest_keys(df, df.drop(columns="shop")) == []


# ---------------------------------------------------------------- profiling
def test_profile_flags_blank_column_new_values_and_range():
    legacy = pd.DataFrame({"k": [1, 2, 3, 4], "status": ["open"] * 4, "amount": [10.0, 20.0, 30.0, 40.0],
                           "note": ["a", "b", "c", "d"]})
    migrated = pd.DataFrame({"k": [1, 2, 3, 4], "status": ["open", "open", "TEST", "open"],
                             "amount": [10.0, 20.0, 30.0, 400.0], "note": [None] * 4})
    p = profile_columns(legacy, migrated).set_index("column")["flags"]
    assert "'TEST'" in p["status"]
    assert "range" in p["amount"]
    assert "all blank in migrated" in p["note"]
    assert p["k"] == ""


def test_profile_flags_type_change_and_feeds_findings():
    legacy = pd.DataFrame({"k": ["a", "b"], "amount": [1.0, 2.0]})
    migrated = pd.DataFrame({"k": ["a", "b"], "amount": ["1.00", "2.00"]})
    result = compare_reports(legacy, migrated, ["k"])
    assert "type changed number -> text" in result.profile.set_index("column").loc["amount", "flags"]
    assert any(f["title"] == "Column profile changed: 'amount'" for f in build_findings(result))


# ---------------------------------------------------------------- summary-level comparison
def test_aggregated_matches_daily_vs_monthly():
    daily = pd.DataFrame({"day": ["2025-01-01", "2025-01-15", "2025-02-03"], "region": ["N", "N", "N"],
                          "revenue": [10.0, 5.0, 7.0]})
    monthly = pd.DataFrame({"day": ["2025-01-31", "2025-02-28"], "region": ["N", "N"], "revenue": [15.0, 7.0]})
    result = compare_aggregated(daily, monthly, ["region"], ["revenue"], date_col="day", grain="month")
    assert result.keys == ["day", "region"]
    # totals agree; the row_count per month differs (2 daily rows vs 1 monthly row) and is reported
    assert result.rows.set_index("day").loc["2025-01", "mismatched_columns"] == "row_count"
    assert compare_aggregated(daily, daily, ["region"], date_col="day", grain="quarter").passed


def test_aggregated_finds_regional_drift_on_sample():
    legacy, migrated = make_reports()
    rows = compare_aggregated(legacy, migrated, ["region"]).rows.set_index("region")
    assert "revenue" in rows.loc["East", "mismatched_columns"]
    assert "row_count" in rows.loc["West", "mismatched_columns"]


def test_rollup_errors():
    df = pd.DataFrame({"day": ["2025-01-01", "oops"], "v": [1.0, 2.0]})
    with pytest.raises(ValueError, match="not dates"):
        rollup(df, [], ["v"], "day", "month")
    with pytest.raises(ValueError, match="Unknown grain"):
        rollup(df, [], ["v"], "day", "week")
    with pytest.raises(ValueError, match="group by"):
        compare_aggregated(df, df, [])


# ---------------------------------------------------------------- HTML report
def test_html_report_is_self_contained_and_escaped():
    legacy, migrated = make_reports()
    migrated.loc[migrated.index[0], "owner"] = "<script>alert(1)</script>"
    result = compare_reports(legacy, migrated, KEYS)
    html = to_html(result, build_findings(result), narrative="AI <b>says</b>", title="Sales & co")
    assert html.startswith("<!doctype html>") and "FAIL" in html
    assert "<script>" not in html and "&lt;script&gt;" in html
    assert "Sales &amp; co" in html and "What to check" in html and "Column profile" in html
    assert "suggestion" in html and "http" not in html.split("<main>")[0]  # no external assets


def test_cli_detects_keys_and_writes_html(tmp_path, capsys):
    legacy, migrated = make_reports()
    lp, mp, hp = tmp_path / "l.csv", tmp_path / "m.csv", tmp_path / "r.html"
    legacy.to_csv(lp, index=False)
    migrated.to_csv(mp, index=False)
    assert cli_main(["--legacy", str(lp), "--migrated", str(mp), "--html", str(hp)]) == 1
    assert "[keys detected] month, region, product" in capsys.readouterr().err
    assert hp.read_text(encoding="utf-8").startswith("<!doctype html>")
    assert cli_main(["--legacy", str(lp), "--migrated", str(lp), "--group-by", "region"]) == 0


# ---------------------------------------------------------------- batch
def test_batch_on_sample_config(tmp_path):
    summary = run_batch(SAMPLE_CONFIG, tmp_path).set_index("report")
    assert list(summary["verdict"]) == ["FAIL", "FAIL", "FAIL", "PASS"]
    assert summary.loc["Monthly sales - keys detected", "keys"] == "month, region, product (detected)"
    index = (tmp_path / "index.html").read_text(encoding="utf-8")
    assert "monthly-sales-row-by-row.html" in index and "3 fail" in index
    assert (tmp_path / "summary.csv").exists()
    assert batch_main([str(SAMPLE_CONFIG)]) == 1


def test_batch_reports_errors_without_stopping(tmp_path):
    good = tmp_path / "a.csv"
    pd.DataFrame({"k": ["x"], "v": [1.0]}).to_csv(good, index=False)
    cfg = tmp_path / "c.toml"
    cfg.write_text('[[report]]\nname = "missing file"\nlegacy = "nope.csv"\nmigrated = "a.csv"\n'
                   '[[report]]\nname = "typo"\nlegacy = "a.csv"\nmigrated = "a.csv"\nkey = ["k"]\n'
                   '[[report]]\nname = "ok"\nlegacy = "a.csv"\nmigrated = "a.csv"\n', encoding="utf-8")
    summary = run_batch(cfg).set_index("report")
    assert summary.loc["missing file", "verdict"] == "ERROR"
    assert "Unknown setting" in summary.loc["typo", "detail"]
    assert summary.loc["ok", "verdict"] == "PASS"
    assert batch_main([str(cfg)]) == 1


def test_issue_counts_with_a_single_key():
    legacy, migrated = make_reports()
    counts = compare_aggregated(legacy, migrated, ["region"]).issue_counts("region")
    assert counts.loc["West"].sum() == 1
    assert list(counts.columns) == ["mismatch", "missing_in_migrated", "extra_in_migrated"]
