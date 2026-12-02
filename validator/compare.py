"""Core comparison engine: legacy report vs migrated report.

Joins the two reports on their key columns and classifies every key as
  match | mismatch | missing_in_migrated | extra_in_migrated
then compares numeric measures (with tolerance) and text attributes (exact).
"""
from __future__ import annotations

import datetime
import numbers
from dataclasses import dataclass
from decimal import Decimal

import numpy as np
import pandas as pd

from .profile import profile_columns
from .rules import check_rules

MATCH = "match"
MISMATCH = "mismatch"
MISSING = "missing_in_migrated"
EXTRA = "extra_in_migrated"


@dataclass
class ComparisonResult:
    keys: list[str]
    measures: list[str]
    attributes: list[str]
    rows: pd.DataFrame          # one row per key: status, mismatched_columns, legacy/migrated/diff columns
    measure_totals: pd.DataFrame
    summary: dict
    profile: pd.DataFrame | None = None  # column profile (blanks, distinct values, ranges) - see profile.py
    rule_results: pd.DataFrame | None = None  # data-quality rules on the migrated report - see rules.py

    @property
    def passed(self) -> bool:
        return self.summary["passed"]

    def issues(self) -> pd.DataFrame:
        """Rows that are not a clean match."""
        return self.rows[self.rows["status"] != MATCH].reset_index(drop=True)

    def issue_counts(self, by: str) -> pd.DataFrame:
        """Issue rows per value of `by`, one column per status (for charts)."""
        issues = self.issues()
        # size() rather than pivot_table(values=keys[0]): with a single key, `by` and the value column
        # are the same column and pandas refuses to group by it.
        table = issues.groupby([by, "status"]).size().unstack(fill_value=0)
        for s in (MISMATCH, MISSING, EXTRA):
            if s not in table.columns:
                table[s] = 0
        return table[[MISMATCH, MISSING, EXTRA]].astype(int)


def key_text(value) -> str:
    """One canonical text form for a key value, whatever type the platform stored it as.

    2025, 2025.0, Decimal('2025') and "2025" all become "2025"; a midnight timestamp
    and the same date both become "2025-06-01"; nulls become "".
    """
    if value is None:
        return ""
    if isinstance(value, (pd.Timestamp, datetime.datetime)):
        if pd.isna(value):
            return ""
        ts = pd.Timestamp(value)
        return ts.date().isoformat() if ts == ts.normalize() else ts.isoformat(sep=" ")
    if isinstance(value, datetime.date):
        return value.isoformat()
    if isinstance(value, (numbers.Real, Decimal)) and not isinstance(value, bool):
        if pd.isna(value):
            return ""
        try:
            if value == int(value):
                return str(int(value))
        except (OverflowError, ValueError):  # inf
            pass
        return str(value)
    return str(value).strip()


def key_series(s: pd.Series) -> pd.Series:
    """key_text for a whole column at once. Common dtypes take a vectorised path; the rest fall back."""
    if pd.api.types.is_bool_dtype(s):
        return s.map(key_text).astype(object)
    if pd.api.types.is_integer_dtype(s):
        return s.astype("string").fillna("").astype(object)
    if pd.api.types.is_float_dtype(s):
        out = pd.Series("", index=s.index, dtype=object)
        whole = s.notna() & (s.abs() < 1e15) & (s == s.round())
        out[whole] = s[whole].astype("int64").astype(str).to_numpy(dtype=object)
        rest = s.notna() & ~whole
        if rest.any():
            out[rest] = s[rest].map(key_text).to_numpy(dtype=object)
        return out
    if pd.api.types.is_datetime64_any_dtype(s):
        out = pd.Series("", index=s.index, dtype=object)
        midnight = s.notna() & (s == s.dt.normalize())
        out[midnight] = s[midnight].dt.strftime("%Y-%m-%d").to_numpy(dtype=object)
        rest = s.notna() & ~midnight
        if rest.any():
            out[rest] = s[rest].map(key_text).to_numpy(dtype=object)
        return out
    if pd.api.types.infer_dtype(s, skipna=True) in ("string", "empty"):
        return s.astype("string").str.strip().fillna("").astype(object)
    return s.map(key_text).astype(object)


def normalise_keys(df: pd.DataFrame, keys: list[str]) -> pd.DataFrame:
    # Migrations often change key types (2025 vs 2025.0 vs "2025"), so compare keys as canonical text.
    out = df.copy()
    for k in keys:
        out[k] = key_series(out[k])
    return out


def coerce_decimals(df: pd.DataFrame) -> pd.DataFrame:
    """Turn object columns holding only Decimal values (how Databricks returns DECIMAL) into floats."""
    out = df
    for c in df.columns:
        if df[c].dtype == object:
            values = df[c].dropna()
            if not values.empty and values.map(lambda v: isinstance(v, Decimal)).all():
                if out is df:
                    out = df.copy()
                out[c] = df[c].astype(float)
    return out


def parse_rename(text: str | None) -> dict[str, str]:
    """Parse "old=new, old2=new2" (legacy name = migrated name) into a dict."""
    mapping: dict[str, str] = {}
    for part in (text or "").split(","):
        if not part.strip():
            continue
        old, sep, new = part.partition("=")
        if not sep or not old.strip() or not new.strip():
            raise ValueError(f"Bad rename '{part.strip()}': use legacy_name=migrated_name.")
        mapping[old.strip()] = new.strip()
    return mapping


def apply_rename(migrated: pd.DataFrame, rename: dict[str, str] | None) -> pd.DataFrame:
    """Give renamed migrated columns their legacy names so they are compared."""
    if not rename:
        return migrated
    unknown = [new for new in rename.values() if new not in migrated.columns]
    if unknown:
        raise ValueError(f"Renamed column(s) {unknown} not found in the migrated report.")
    return migrated.rename(columns={new: old for old, new in rename.items()})


def _check_inputs(legacy: pd.DataFrame, migrated: pd.DataFrame, keys: list[str]) -> None:
    if not keys:
        raise ValueError("At least one key column is required.")
    for name, df in (("legacy", legacy), ("migrated", migrated)):
        missing = [k for k in keys if k not in df.columns]
        if missing:
            raise ValueError(f"Key column(s) {missing} not found in the {name} report.")
        dupes = df.duplicated(subset=keys).sum()
        if dupes:
            raise ValueError(
                f"The {name} report has {dupes} duplicate row(s) for keys {keys}; "
                "choose keys that identify one row each."
            )


def _values_equal(a: pd.Series, b: pd.Series) -> pd.Series:
    both_null = a.isna() & b.isna()
    return both_null | (a == b)


def compare_reports(
    legacy: pd.DataFrame,
    migrated: pd.DataFrame,
    keys: list[str],
    measures: list[str] | None = None,
    abs_tol: float = 0.01,
    rel_tol: float = 0.0,
    rename: dict[str, str] | None = None,
    rules: list[dict] | None = None,
) -> ComparisonResult:
    """Compare two report extracts.

    abs_tol / rel_tol: a measure counts as equal when |migrated - legacy| <= max(abs_tol, rel_tol * |legacy|).
    rename: {legacy_name: migrated_name} for columns renamed during the migration.
    A legacy column that is absent from the migrated report fails the comparison.
    rules: data-quality rules the migrated report must pass (see rules.py); a broken rule fails the run.
    """
    migrated = apply_rename(migrated, rename)
    profile = profile_columns(coerce_decimals(legacy), coerce_decimals(migrated))
    rule_results = check_rules(coerce_decimals(migrated), rules, coerce_decimals(legacy))
    _check_inputs(legacy, migrated, keys)
    legacy = normalise_keys(coerce_decimals(legacy), keys)
    migrated = normalise_keys(coerce_decimals(migrated), keys)
    for name, df in (("legacy", legacy), ("migrated", migrated)):
        n = int(df.duplicated(subset=keys).sum())
        if n:  # e.g. 2025 and "2025.0" in one report collapse to the same key
            raise ValueError(
                f"The {name} report has {n} duplicate row(s) for keys {keys} once key types are normalised."
            )

    dropped = [c for c in legacy.columns if c not in migrated.columns and c not in keys]
    added = [c for c in migrated.columns if c not in legacy.columns and c not in keys]
    common = [c for c in legacy.columns if c in migrated.columns and c not in keys]
    if measures is None:
        measures = [
            c for c in common
            if pd.api.types.is_numeric_dtype(legacy[c]) and pd.api.types.is_numeric_dtype(migrated[c])
        ]
    attributes = [c for c in common if c not in measures]

    merged = legacy.merge(
        migrated, on=keys, how="outer", suffixes=("_legacy", "_migrated"), indicator=True
    )

    both = (merged["_merge"] == "both").to_numpy()
    labels = np.full(len(merged), "", dtype=object)

    def flag(column: str, ok: pd.Series) -> None:
        idx = np.flatnonzero(both & ~ok.to_numpy(dtype=bool, na_value=False))
        if len(idx):
            cur = labels[idx]
            labels[idx] = np.where(cur == "", column, cur + ", " + column)

    for m in measures:
        l, r = merged[f"{m}_legacy"].astype(float), merged[f"{m}_migrated"].astype(float)
        diff = r - l
        merged[f"{m}_diff"] = diff
        allowed = np.maximum(abs_tol, rel_tol * l.abs())
        flag(m, (l.isna() & r.isna()) | (diff.abs() <= allowed))

    for a in attributes:
        flag(a, _values_equal(merged[f"{a}_legacy"], merged[f"{a}_migrated"]))

    merged["mismatched_columns"] = labels
    merged["status"] = np.select(
        [merged["_merge"] == "left_only", merged["_merge"] == "right_only", merged["mismatched_columns"] != ""],
        [MISSING, EXTRA, MISMATCH],
        default=MATCH,
    )
    merged = merged.drop(columns="_merge").sort_values(keys).reset_index(drop=True)

    totals = []
    for m in measures:
        lt, mt = float(legacy[m].sum()), float(migrated[m].sum())
        totals.append({
            "measure": m,
            "legacy_total": round(lt, 2),
            "migrated_total": round(mt, 2),
            "difference": round(mt - lt, 2),
            "difference_pct": round((mt - lt) / lt * 100, 2) if lt else None,
        })
    measure_totals = pd.DataFrame(totals)

    counts = merged["status"].value_counts().to_dict()
    total_keys = len(merged)
    matched = counts.get(MATCH, 0)
    summary = {
        "legacy_rows": len(legacy),
        "migrated_rows": len(migrated),
        "compared_keys": total_keys,
        "matched": matched,
        "mismatched": counts.get(MISMATCH, 0),
        "missing_in_migrated": counts.get(MISSING, 0),
        "extra_in_migrated": counts.get(EXTRA, 0),
        "match_rate_pct": round(matched / total_keys * 100, 2) if total_keys else 100.0,
        "columns_missing_in_migrated": dropped,
        "columns_extra_in_migrated": added,
        "rule_violations": int(rule_results["migrated_violations"].sum()) if len(rule_results) else 0,
        "rules_failed": int((~rule_results["passed"].astype(bool)).sum()) if len(rule_results) else 0,
        "passed": matched == total_keys and not dropped and bool(rule_results["passed"].all()),
        "tolerance": {"abs_tol": abs_tol, "rel_tol": rel_tol},
    }
    return ComparisonResult(keys, measures, attributes, merged, measure_totals, summary, profile, rule_results)


# ---------------------------------------------------------------- summary-level comparison

GRAINS = {"day": "D", "month": "M", "quarter": "Q", "year": "Y"}
ROW_COUNT = "row_count"


def rollup(df: pd.DataFrame, group_by: list[str], measures: list[str],
           date_col: str | None = None, grain: str | None = None) -> pd.DataFrame:
    """Sum `measures` per `group_by` (plus a row_count), optionally truncating `date_col` to a grain."""
    df = coerce_decimals(df)
    group_by = list(group_by)
    if date_col and grain:
        if grain not in GRAINS:
            raise ValueError(f"Unknown grain '{grain}': use one of {', '.join(GRAINS)}.")
        if date_col not in df.columns:
            raise ValueError(f"Date column '{date_col}' not found.")
        dates = pd.to_datetime(df[date_col], errors="coerce")
        bad = int((dates.isna() & df[date_col].notna()).sum())
        if bad:
            raise ValueError(f"{bad} value(s) in '{date_col}' are not dates.")
        df = df.assign(**{date_col: dates.dt.to_period(GRAINS[grain]).astype(str)})
        if date_col not in group_by:
            group_by = [date_col] + group_by
    missing = [c for c in group_by + list(measures) if c not in df.columns]
    if missing:
        raise ValueError(f"Column(s) {missing} not found.")
    grouped = df.groupby(group_by, dropna=False)
    out = grouped[list(measures)].sum(min_count=1) if measures else pd.DataFrame(index=grouped.size().index)
    out[ROW_COUNT] = grouped.size()
    return out.reset_index()


def compare_aggregated(
    legacy: pd.DataFrame,
    migrated: pd.DataFrame,
    group_by: list[str],
    measures: list[str] | None = None,
    date_col: str | None = None,
    grain: str | None = None,
    abs_tol: float = 0.01,
    rel_tol: float = 0.0,
    rename: dict[str, str] | None = None,
    rules: list[dict] | None = None,
) -> ComparisonResult:
    """Compare the reports on totals per group instead of row by row.

    Use it when the two reports are built at different levels of detail (e.g. daily vs monthly)
    or have no shared row key: both sides are summed per `group_by` (dates optionally truncated
    to `grain`) and the totals, plus a row count per group, are compared.
    """
    migrated = apply_rename(migrated, rename)
    if not group_by and not (date_col and grain):
        raise ValueError("Choose at least one column to group by.")
    excluded = set(group_by) | {date_col}
    if measures is None:
        measures = [c for c in legacy.columns if c in migrated.columns and c not in excluded
                    and pd.api.types.is_numeric_dtype(coerce_decimals(legacy[[c]])[c])
                    and pd.api.types.is_numeric_dtype(coerce_decimals(migrated[[c]])[c])]
    lost = [m for m in measures if m not in migrated.columns]
    if lost:
        raise ValueError(f"Measure(s) {lost} not found in the migrated report.")
    lr = rollup(legacy, group_by, measures, date_col, grain)
    mr = rollup(migrated, group_by, measures, date_col, grain)
    keys = [c for c in lr.columns if c not in measures and c != ROW_COUNT]
    result = compare_reports(lr, mr, keys, list(measures) + [ROW_COUNT], abs_tol=abs_tol, rel_tol=rel_tol)
    result.summary["level"] = "summary"
    result.summary["group_by"] = keys
    result.profile = profile_columns(coerce_decimals(legacy), coerce_decimals(migrated))
    # Rules apply to the detailed migrated report, not the rolled-up totals.
    rr = check_rules(coerce_decimals(migrated), rules, coerce_decimals(legacy))
    result.rule_results = rr
    s = result.summary
    s["rule_violations"] = int(rr["migrated_violations"].sum()) if len(rr) else 0
    s["rules_failed"] = int((~rr["passed"].astype(bool)).sum()) if len(rr) else 0
    s["passed"] = s["matched"] == s["compared_keys"] and not s["columns_missing_in_migrated"] and not s["rules_failed"]
    return result
