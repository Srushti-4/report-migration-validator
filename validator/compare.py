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

    @property
    def passed(self) -> bool:
        return self.summary["passed"]

    def issues(self) -> pd.DataFrame:
        """Rows that are not a clean match."""
        return self.rows[self.rows["status"] != MATCH].reset_index(drop=True)

    def issue_counts(self, by: str) -> pd.DataFrame:
        """Issue rows per value of `by`, one column per status (for charts)."""
        issues = self.issues()
        table = issues.pivot_table(index=by, columns="status", values=self.keys[0], aggfunc="count", fill_value=0)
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


def normalise_keys(df: pd.DataFrame, keys: list[str]) -> pd.DataFrame:
    # Migrations often change key types (2025 vs 2025.0 vs "2025"), so compare keys as canonical text.
    out = df.copy()
    for k in keys:
        out[k] = out[k].map(key_text).astype(object)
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
) -> ComparisonResult:
    """Compare two report extracts.

    abs_tol / rel_tol: a measure counts as equal when |migrated - legacy| <= max(abs_tol, rel_tol * |legacy|).
    rename: {legacy_name: migrated_name} for columns renamed during the migration.
    A legacy column that is absent from the migrated report fails the comparison.
    """
    migrated = apply_rename(migrated, rename)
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

    both = merged["_merge"] == "both"
    mismatched_cols: list[list[str]] = [[] for _ in range(len(merged))]

    for m in measures:
        l, r = merged[f"{m}_legacy"].astype(float), merged[f"{m}_migrated"].astype(float)
        diff = r - l
        merged[f"{m}_diff"] = diff
        allowed = np.maximum(abs_tol, rel_tol * l.abs())
        ok = (l.isna() & r.isna()) | (diff.abs() <= allowed)
        for i in np.flatnonzero((both & ~ok).to_numpy()):
            mismatched_cols[i].append(m)

    for a in attributes:
        ok = _values_equal(merged[f"{a}_legacy"], merged[f"{a}_migrated"])
        for i in np.flatnonzero((both & ~ok).to_numpy()):
            mismatched_cols[i].append(a)

    merged["mismatched_columns"] = [", ".join(c) for c in mismatched_cols]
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
        "passed": matched == total_keys and not dropped,
        "tolerance": {"abs_tol": abs_tol, "rel_tol": rel_tol},
    }
    return ComparisonResult(keys, measures, attributes, merged, measure_totals, summary)
