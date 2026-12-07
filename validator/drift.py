"""Two migration defects that row-by-row checks report confusingly.

1. Time-zone / date shift: the same rows show up as "missing" under one date and
   "extra" under a shifted one (UTC vs local time, or a cut-off moved by a day).
   Row matching sees two unrelated problems; this pairs them up and names the shift.
2. Precision loss and type narrowing: a measure loses decimal places
   (DECIMAL(18,4) -> DECIMAL(18,2), a cast to INT truncating) or hits an integer
   limit (overflow). The differences look like random rounding without this check.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from .compare import EXTRA, MISMATCH, MISSING, ComparisonResult

SHIFT_SHARE = 0.6           # the shift must explain >= 60% of the smaller of missing/extra
MAX_CROSS_PAIRS = 1_000_000  # single-key reports: pair every missing with every extra only if small
MAX_DECIMALS = 10
INT_LIMITS = {32767: "SMALLINT", -32768: "SMALLINT", 2147483647: "INT", -2147483648: "INT"}


# ---------- 1. time-zone / date shift

def _as_datetime(s: pd.Series) -> pd.Series | None:
    """Parse a key column as dates/timestamps, or None if it isn't one.

    Pure numbers (2025, 202506) are not treated as dates, and nor are month keys like
    '2025-06': a one-month offset is a fiscal-calendar question, not a time-zone one.
    """
    text = s.astype(str).str.strip()
    looks_like_date = text.str.contains(r"^\d{4}-\d{2}-\d{2}", regex=True)
    if len(text) == 0 or looks_like_date.mean() < 0.9:
        return None
    parsed = pd.to_datetime(text.where(looks_like_date), errors="coerce")
    return parsed if parsed.notna().mean() >= 0.9 else None


def _describe_shift(delta: pd.Timedelta) -> str:
    sign = "+" if delta > pd.Timedelta(0) else "-"
    minutes = int(abs(delta).total_seconds() // 60)
    if minutes % (24 * 60) == 0:
        days = minutes // (24 * 60)
        return f"{sign}{days} day" + ("s" if days > 1 else "")
    h, m = divmod(minutes, 60)
    return f"{sign}{h}h" + (f"{m:02d}m" if m else "")


def _plausible(delta: pd.Timedelta) -> bool:
    """A real time-zone offset (whole quarter-hours, up to 14 h) or exactly one day."""
    if delta == pd.Timedelta(0):
        return False
    if abs(delta) == pd.Timedelta(days=1):
        return True
    return abs(delta) <= pd.Timedelta(hours=14) and abs(delta).total_seconds() % 900 == 0


def time_shift_findings(result: ComparisonResult) -> list[dict]:
    rows, keys = result.rows, result.keys
    missing, extra = rows[rows["status"] == MISSING], rows[rows["status"] == EXTRA]
    if missing.empty or extra.empty:
        return []
    findings = []
    for k in keys:
        lt, mt = _as_datetime(missing[k]), _as_datetime(extra[k])
        if lt is None or mt is None:
            continue
        others = [c for c in keys if c != k]
        a = missing[others].assign(_t=lt.values)
        b = extra[others].assign(_t=mt.values)
        if others:
            pairs = a.merge(b, on=others, suffixes=("_l", "_m"))
        elif len(a) * len(b) <= MAX_CROSS_PAIRS:
            pairs = a.merge(b, how="cross", suffixes=("_l", "_m"))
        else:
            continue
        deltas = (pairs["_t_m"] - pairs["_t_l"]).dropna()
        if deltas.empty:
            continue
        delta, n = deltas.value_counts().index[0], int(deltas.value_counts().iloc[0])
        smaller = min(len(missing), len(extra))
        if not _plausible(delta) or n / smaller < SHIFT_SHARE:
            continue
        shift = _describe_shift(delta)
        why = ("a date cut-off or a UTC vs local-time conversion at the day boundary"
               if abs(delta) == pd.Timedelta(days=1)
               else "a time-zone conversion (UTC vs local time) in the migrated logic")
        findings.append({
            "severity": "high",
            "title": f"'{k}' shifted by {shift} - looks like a time-zone change",
            "detail": (f"{n} missing row(s) reappear as extra rows with {k} {shift}. "
                       f"These are the same rows, not {len(missing)} missing + {len(extra)} extra: "
                       f"check {why}."),
        })
    return findings


# ---------- 2. precision loss / type narrowing

def _decimals(v: pd.Series) -> int:
    """Most decimal places used by any value (0..MAX_DECIMALS)."""
    v = v.dropna().astype(float).to_numpy()
    if v.size == 0:
        return 0
    tol = 1e-9 * np.maximum(1.0, np.abs(v))
    for d in range(MAX_DECIMALS + 1):
        if (np.abs(v - np.round(v, d)) <= tol).all():
            return d
    return MAX_DECIMALS


def precision_findings(result: ComparisonResult) -> list[dict]:
    rows = result.rows
    differs = rows["status"] == MISMATCH
    findings = []
    for m in result.measures:
        lcol, mcol = f"{m}_legacy", f"{m}_migrated"
        if lcol not in rows or mcol not in rows:
            continue
        both = rows[[lcol, mcol]].apply(pd.to_numeric, errors="coerce")
        lv, mv = both[lcol].dropna(), both[mcol].dropna()
        if lv.empty or mv.empty:
            continue
        hit = int((differs & rows["mismatched_columns"].str.split(", ").apply(lambda cs, c=m: c in cs)).sum())

        capped = [(limit, name) for limit, name in INT_LIMITS.items()
                  if (mv == limit).any() and not (lv == limit).any()]
        if capped:
            limit, name = capped[0]
            findings.append({
                "severity": "high",
                "title": f"'{m}' hits the {name} limit - overflow",
                "detail": (f"{int((mv == limit).sum())} migrated value(s) equal {limit:,}, the {name} limit, "
                           f"which the legacy values never do. The column is too narrow - use BIGINT or DECIMAL."),
            })

        ld, md = _decimals(lv), _decimals(mv)
        if md >= ld:
            continue
        what = (f"decimals dropped (legacy up to {ld} place(s), migrated whole numbers) - "
                "looks like a cast to INT/BIGINT truncating values; keep a DECIMAL type"
                if md == 0 else
                f"precision reduced from {ld} to {md} decimal place(s) - check the DECIMAL(p,s) scale, "
                "CAST or ROUND in the migrated logic")
        affected = f"{hit} row(s) differ because of it" if hit else "still within tolerance"
        findings.append({"severity": "medium" if hit else "info",
                         "title": f"'{m}' lost precision", "detail": f"{what} ({affected})."})
    return findings
