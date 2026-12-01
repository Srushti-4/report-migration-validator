import pandas as pd
import pytest

from validator.compare import EXTRA, MATCH, MISMATCH, MISSING, compare_reports
from validator.explain import build_findings, to_markdown
from validator.sample_data import KEYS, make_reports


@pytest.fixture(scope="module")
def sample_result():
    legacy, migrated = make_reports()
    return compare_reports(legacy, migrated, KEYS)


def test_sample_counts(sample_result):
    s = sample_result.summary
    assert s["legacy_rows"] == 120
    assert s["migrated_rows"] == 117          # 120 - 5 missing West rows + 2 extra F rows
    assert s["missing_in_migrated"] == 5
    assert s["extra_in_migrated"] == 2
    assert s["mismatched"] == 60              # 30 East revenue rows + 30 South owner rows
    assert s["matched"] == 55
    assert not s["passed"]


def test_missing_rows_are_west_june(sample_result):
    missing = sample_result.rows[sample_result.rows["status"] == MISSING]
    assert set(missing["region"]) == {"West"}
    assert set(missing["month"]) == {"2025-06"}


def test_findings_explain_each_planted_defect(sample_result):
    text = " ".join(f["title"] + " " + f["detail"] for f in build_findings(sample_result))
    assert "region = West (5 of 5)" in text
    assert "18.0% higher" in text and "region = East" in text
    assert "case/whitespace" in text
    assert "product = F (2 of 2)" in text


def test_identical_reports_pass():
    legacy, _ = make_reports()
    result = compare_reports(legacy, legacy.copy(), KEYS)
    assert result.passed
    assert build_findings(result)[0]["title"] == "Reports match"
    assert "**Verdict: PASS**" in to_markdown(result, build_findings(result))


def test_tolerance_absorbs_small_differences():
    legacy = pd.DataFrame({"id": [1, 2], "amount": [10.00, 20.00]})
    migrated = pd.DataFrame({"id": [1, 2], "amount": [10.004, 20.5]})
    result = compare_reports(legacy, migrated, ["id"], abs_tol=0.01)
    status = dict(zip(result.rows["id"], result.rows["status"], strict=True))
    assert status == {"1": MATCH, "2": MISMATCH}


def test_key_type_change_is_not_a_false_mismatch():
    legacy = pd.DataFrame({"year": [2024, 2025], "v": [1, 2]})
    migrated = pd.DataFrame({"year": ["2024", " 2025"], "v": [1, 2]})
    assert compare_reports(legacy, migrated, ["year"]).passed


def test_nulls_on_both_sides_match():
    legacy = pd.DataFrame({"id": [1], "amount": [None], "name": [None]})
    migrated = pd.DataFrame({"id": [1], "amount": [None], "name": [None]})
    assert compare_reports(legacy, migrated, ["id"], measures=["amount"]).passed


def test_duplicate_keys_are_rejected():
    df = pd.DataFrame({"id": [1, 1], "v": [1, 2]})
    with pytest.raises(ValueError, match="duplicate"):
        compare_reports(df, df, ["id"])


def test_extra_and_missing_statuses():
    legacy = pd.DataFrame({"id": [1, 2], "v": [1, 2]})
    migrated = pd.DataFrame({"id": [2, 3], "v": [2, 3]})
    status = dict(zip(*compare_reports(legacy, migrated, ["id"]).rows[["id", "status"]].T.values, strict=True))
    assert status == {"1": MISSING, "2": MATCH, "3": EXTRA}
