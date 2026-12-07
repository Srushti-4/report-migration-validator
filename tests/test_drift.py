import pandas as pd

from validator.compare import compare_reports
from validator.explain import build_findings
from validator.sample_data import KEYS, make_reports


def _titles(result):
    return [f["title"] for f in build_findings(result)]


def _orders(times, amounts=None):
    return pd.DataFrame({"order_time": times, "store": ["A"] * len(times),
                         "amount": amounts or [10.0] * len(times)})


# ---------- time-zone / date shift

def test_timezone_shift_pairs_missing_and_extra_rows():
    legacy = _orders(["2025-06-01 10:00:00", "2025-06-01 12:00:00", "2025-06-02 09:15:00"])
    migrated = legacy.assign(order_time=(pd.to_datetime(legacy["order_time"]) + pd.Timedelta(hours=5, minutes=30))
                             .dt.strftime("%Y-%m-%d %H:%M:%S"))
    result = compare_reports(legacy, migrated, ["order_time", "store"])
    shift = [f for f in build_findings(result) if "shifted" in f["title"]]
    assert len(shift) == 1 and shift[0]["severity"] == "high"
    assert "+5h30m" in shift[0]["title"] and "3 missing row(s)" in shift[0]["detail"]


def test_one_day_shift_is_reported_as_cut_off():
    legacy = pd.DataFrame({"day": ["2025-06-01", "2025-06-02"], "region": ["N", "S"], "sales": [1.0, 2.0]})
    migrated = legacy.assign(day=["2025-05-31", "2025-06-01"])
    detail = [f for f in build_findings(compare_reports(legacy, migrated, ["day", "region"]))
              if "shifted" in f["title"]]
    assert detail and "-1 day" in detail[0]["title"] and "cut-off" in detail[0]["detail"]


def test_unrelated_missing_and_extra_rows_are_not_called_a_shift():
    legacy = _orders(["2025-06-01 10:00:00", "2025-06-03 08:00:00"])
    migrated = _orders(["2025-06-07 17:20:00", "2025-06-20 01:00:00"])
    assert not any("shifted" in t for t in _titles(compare_reports(legacy, migrated, ["order_time", "store"])))


def test_month_keys_are_not_treated_as_time_zones():
    # the sample data has month keys and planted missing/extra rows: no shift finding
    legacy, migrated = make_reports()
    assert not any("shifted" in t for t in _titles(compare_reports(legacy, migrated, KEYS)))


# ---------- precision loss / type narrowing

def _prices(legacy_vals, migrated_vals):
    keys = [f"P{i}" for i in range(len(legacy_vals))]
    return (pd.DataFrame({"product": keys, "price": legacy_vals}),
            pd.DataFrame({"product": keys, "price": migrated_vals}))


def test_reduced_scale_is_reported():
    legacy, migrated = _prices([1.2345, 2.5, 3.1], [1.23, 2.5, 3.1])
    f = [f for f in build_findings(compare_reports(legacy, migrated, ["product"], abs_tol=0.001))
         if "lost precision" in f["title"]]
    assert f and "from 4 to 2 decimal" in f[0]["detail"] and f[0]["severity"] == "medium"


def test_truncation_to_int_is_reported():
    legacy, migrated = _prices([10.75, 20.5, 30.0], [10, 20, 30])
    f = [f for f in build_findings(compare_reports(legacy, migrated, ["product"]))
         if "lost precision" in f["title"]]
    assert f and "cast to INT" in f[0]["detail"]


def test_precision_loss_within_tolerance_is_info_on_a_passing_report():
    legacy, migrated = _prices([1.0001, 2.0], [1.0, 2.0])
    result = compare_reports(legacy, migrated, ["product"], abs_tol=0.01)
    assert result.passed
    f = [f for f in build_findings(result) if "lost precision" in f["title"]]
    assert f and f[0]["severity"] == "info" and "within tolerance" in f[0]["detail"]


def test_integer_overflow_is_reported():
    legacy, migrated = _prices([5_000_000_000.0, 7.0], [2147483647, 7])
    titles = _titles(compare_reports(legacy, migrated, ["product"]))
    assert any("INT limit" in t for t in titles)


def test_same_precision_gives_no_finding():
    legacy, migrated = _prices([1.25, 2.5], [1.25, 2.75])
    assert not any("lost precision" in t for t in _titles(compare_reports(legacy, migrated, ["product"])))
