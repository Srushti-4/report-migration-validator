"""Column profiling: compare nulls, distinct values and ranges column by column.

Catches problems that row matching can miss or hide - a column that is suddenly blank,
new category values (e.g. 'TEST'), a shifted date range or a type change - and works
even when the rows cannot be matched on keys.
"""
from __future__ import annotations

import pandas as pd

NULL_POINTS = 5.0        # flag a null-rate change of 5 percentage points or more
DISTINCT_CHANGE = 0.10   # flag a 10% change in distinct values
RANGE_CHANGE = 0.01      # flag min/max moving by more than 1% of the legacy range
MAX_VALUE_SAMPLES = 3


def kind(s: pd.Series) -> str:
    if pd.api.types.is_bool_dtype(s):
        return "boolean"
    if pd.api.types.is_numeric_dtype(s):
        return "number"
    if pd.api.types.is_datetime64_any_dtype(s):
        return "date"
    return "text"


def _fmt(v) -> str:
    if v is None or (not isinstance(v, str) and pd.isna(v)):
        return "-"
    if isinstance(v, pd.Timestamp):
        return v.strftime("%Y-%m-%d") if v == v.normalize() else str(v)
    if isinstance(v, float):
        return f"{v:,.2f}" if not v.is_integer() else f"{v:,.0f}"
    if isinstance(v, int):
        return f"{v:,}"
    return str(v)


def _range_flags(l: pd.Series, m: pd.Series) -> list[str]:
    lv, mv = l.dropna(), m.dropna()
    if lv.empty or mv.empty:
        return []
    lmin, lmax, mmin, mmax = lv.min(), lv.max(), mv.min(), mv.max()
    if pd.api.types.is_numeric_dtype(lv):
        span = float(lmax - lmin) or abs(float(lmax)) or 1.0
        moved = abs(float(mmin - lmin)) > RANGE_CHANGE * span or abs(float(mmax - lmax)) > RANGE_CHANGE * span
    else:
        moved = mmin != lmin or mmax != lmax
    return [f"range {_fmt(lmin)}..{_fmt(lmax)} -> {_fmt(mmin)}..{_fmt(mmax)}"] if moved else []


def profile_columns(legacy: pd.DataFrame, migrated: pd.DataFrame) -> pd.DataFrame:
    """One row per column in both reports, with a 'flags' column describing notable changes."""
    out = []
    for c in [c for c in legacy.columns if c in migrated.columns]:
        l, m = legacy[c], migrated[c]
        lk, mk = kind(l), kind(m)
        lnull = round(float(l.isna().mean() * 100), 1) if len(l) else 0.0
        mnull = round(float(m.isna().mean() * 100), 1) if len(m) else 0.0
        ld, md = int(l.nunique()), int(m.nunique())
        flags = []
        if lk != mk:
            flags.append(f"type changed {lk} -> {mk}")
        if len(m) and m.isna().all() and not l.isna().all():
            flags.append("all blank in migrated")
        elif abs(mnull - lnull) >= NULL_POINTS:
            flags.append(f"blanks {lnull:g}% -> {mnull:g}%")
        if ld and abs(md - ld) / ld >= DISTINCT_CHANGE and abs(md - ld) >= 2:
            flags.append(f"distinct values {ld:,} -> {md:,}")
        if lk == mk and lk in ("number", "date"):
            flags += _range_flags(l, m)
        if lk == mk == "text" and ld <= 1000 and md <= 1000:
            lset = {str(v) for v in l.dropna().unique()}
            mset = {str(v) for v in m.dropna().unique()}
            new, gone = sorted(mset - lset), sorted(lset - mset)
            if new:
                flags.append(f"{len(new)} new value(s) e.g. " + ", ".join(repr(v) for v in new[:MAX_VALUE_SAMPLES]))
            if gone:
                flags.append(f"{len(gone)} value(s) gone e.g. " + ", ".join(repr(v) for v in gone[:MAX_VALUE_SAMPLES]))
        out.append({
            "column": c, "legacy_type": lk, "migrated_type": mk,
            "legacy_blank_pct": lnull, "migrated_blank_pct": mnull,
            "legacy_distinct": ld, "migrated_distinct": md,
            "legacy_min": _fmt(l.min()) if lk in ("number", "date") and l.notna().any() else "",
            "legacy_max": _fmt(l.max()) if lk in ("number", "date") and l.notna().any() else "",
            "migrated_min": _fmt(m.min()) if mk in ("number", "date") and m.notna().any() else "",
            "migrated_max": _fmt(m.max()) if mk in ("number", "date") and m.notna().any() else "",
            "flags": "; ".join(flags),
        })
    return pd.DataFrame(out, columns=[
        "column", "legacy_type", "migrated_type", "legacy_blank_pct", "migrated_blank_pct",
        "legacy_distinct", "migrated_distinct", "legacy_min", "legacy_max", "migrated_min", "migrated_max", "flags",
    ])
