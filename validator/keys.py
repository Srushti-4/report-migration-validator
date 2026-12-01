"""Suggest key columns: the smallest set of columns that identifies one row."""
from __future__ import annotations

from itertools import combinations

import pandas as pd

MAX_KEY_COLUMNS = 4
MAX_CANDIDATES = 12


def _is_whole_number(s: pd.Series) -> bool:
    if pd.api.types.is_integer_dtype(s):
        return True
    if pd.api.types.is_float_dtype(s):
        v = s.dropna()
        return bool(len(v)) and bool((v == v.round()).all())
    return False


def _candidates(df: pd.DataFrame) -> list[str]:
    """Columns that could be part of a key, most key-like first.

    Text, date and boolean columns come first (names, codes, months), then whole-number
    columns (ids, years). Columns with blanks or fractional numbers (measures) are skipped.
    """
    text, whole = [], []
    for c in df.columns:
        s = df[c]
        if s.isna().any():
            continue
        if pd.api.types.is_bool_dtype(s) or not pd.api.types.is_numeric_dtype(s):
            text.append(c)
        elif _is_whole_number(s):
            whole.append(c)
    return (text + whole)[:MAX_CANDIDATES]


def suggest_keys(legacy: pd.DataFrame, migrated: pd.DataFrame | None = None,
                 max_columns: int = MAX_KEY_COLUMNS) -> list[str]:
    """Smallest column combination that is unique (and never blank) in the legacy report.

    Only columns present in both reports are considered when `migrated` is given.
    Returns [] when no combination of up to `max_columns` columns is unique.
    """
    if legacy.empty:
        return []
    df = legacy if migrated is None else legacy[[c for c in legacy.columns if c in migrated.columns]]
    cands = _candidates(df)
    for size in range(1, max_columns + 1):
        for combo in combinations(cands, size):
            if not df.duplicated(subset=list(combo)).any():
                return list(combo)
    return []
