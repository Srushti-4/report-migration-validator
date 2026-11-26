import pandas as pd
import pytest

from validator.compare import EXTRA, MISMATCH, MISSING, compare_reports
from validator.entitlements import ALL, check_entitlements, sample_entitlement_case, summary_frame
from validator.sample_data import KEYS, make_reports
from validator.sources import read_databricks_table, read_table_file, validate_table_name


# ---------- Excel / CSV input

def test_excel_and_csv_round_trip(tmp_path):
    legacy, migrated = make_reports()
    xlsx, csv = tmp_path / "legacy.xlsx", tmp_path / "migrated.csv"
    legacy.to_excel(xlsx, index=False)
    migrated.to_csv(csv, index=False)
    result = compare_reports(read_table_file(xlsx), read_table_file(csv), KEYS)
    assert result.summary["missing_in_migrated"] == 5
    assert result.summary["mismatched"] == 60


def test_unsupported_file_type(tmp_path):
    p = tmp_path / "report.json"
    p.write_text("{}")
    with pytest.raises(ValueError, match="Unsupported"):
        read_table_file(p)


# ---------- Databricks input (fake connection, no workspace needed)

class FakeCursor:
    def __init__(self, log):
        self.log = log
        self.description = [("month",), ("region",), ("revenue",)]

    def execute(self, q):
        self.log.append(q)

    def fetchall(self):
        return [("2025-01", "North", 10.0), ("2025-01", "South", 20.0)]

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class FakeConn(FakeCursor):
    def cursor(self):
        return FakeCursor(self.log)


def test_read_databricks_table_with_fake_connection():
    log, seen = [], {}

    def connect(**kwargs):
        seen.update(kwargs)
        return FakeConn(log)

    df = read_databricks_table("main.sales.legacy_report", "host", "/sql/1.0/warehouses/x", "tok",
                               limit=100, connect=connect)
    assert list(df.columns) == ["month", "region", "revenue"] and len(df) == 2
    assert log == ["SELECT * FROM main.sales.legacy_report LIMIT 100"]
    assert seen == {"server_hostname": "host", "http_path": "/sql/1.0/warehouses/x", "access_token": "tok"}


@pytest.mark.parametrize("bad", ["main.sales.t; DROP TABLE x", "t --", "a.b.c.d", "", "1table"])
def test_table_name_rejects_injection(bad):
    with pytest.raises(ValueError):
        validate_table_name(bad)


def test_table_name_accepts_backticks():
    assert validate_table_name(" main.`my schema`.report ") == "main.`my schema`.report"


def test_databricks_requires_credentials():
    with pytest.raises(ValueError, match="required"):
        read_databricks_table("main.s.t", "", "", "", connect=lambda **k: None)


# ---------- chart data

def test_issue_counts_by_region():
    legacy, migrated = make_reports()
    counts = compare_reports(legacy, migrated, KEYS).issue_counts("region")
    assert list(counts.columns) == [MISMATCH, MISSING, EXTRA]
    assert counts.loc["East", MISMATCH] == 30
    assert counts.loc["West", MISSING] == 5
    assert counts[EXTRA].sum() == 2


# ---------- entitlements

def test_sample_entitlements_find_both_defects():
    full, rules, outputs = sample_entitlement_case()
    results = {r.role: r for r in check_entitlements(full, outputs, rules, KEYS)}
    assert results["north_manager"].passed
    south = results["south_manager"]
    assert len(south.leaked) == 5 and set(south.leaked["region"]) == {"East"} and south.missing.empty
    fin = results["finance"]
    assert len(fin.missing) == 20 and set(fin.missing["month"]) == {"2025-06"} and fin.leaked.empty
    table = summary_frame(list(results.values()))
    assert list(table.loc[table["role"] == "finance", "result"]) == ["FAIL"]


def test_multi_column_rule():
    full = pd.DataFrame({"id": [1, 2, 3, 4], "region": ["N", "N", "S", "S"], "tier": ["A", "B", "A", "B"]})
    rules = pd.DataFrame([
        {"role": "r", "column": "region", "allowed_value": "N"},
        {"role": "r", "column": "tier", "allowed_value": "A"},
        {"role": "all", "column": "region", "allowed_value": ALL},
    ])
    outputs = {"r": full[full["id"] == 1], "all": full}
    assert all(r.passed for r in check_entitlements(full, outputs, rules, ["id"]))


def test_role_without_rules_is_rejected():
    full = pd.DataFrame({"id": [1], "region": ["N"]})
    rules = pd.DataFrame([{"role": "a", "column": "region", "allowed_value": "N"}])
    with pytest.raises(ValueError, match="No rules"):
        check_entitlements(full, {"ghost": full}, rules, ["id"])
