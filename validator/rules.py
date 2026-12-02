"""Data-quality rules for a report: checks the migrated report must pass on its own.

Row matching proves the new report equals the old one - including the old report's own
mistakes. Rules catch those too: negative revenue, blank regions, unknown products.

A rule is a dict with a `column` and one or more checks:

    {"column": "revenue", "min": 0}
    {"column": "region", "not_null": true}
    {"column": "order_id", "unique": true}
    {"column": "product", "allowed": ["A", "B", "C"]}
    {"column": "email", "pattern": "[^@]+@[^@]+"}
    {"column": "discount", "min": 0, "max": 0.5}
"""
from __future__ import annotations

import json
import re
import tomllib
from pathlib import Path

import pandas as pd

CHECKS = ("not_null", "unique", "min", "max", "allowed", "pattern")
MAX_EXAMPLES = 3


def _describe(column: str, check: str, value) -> str:
    if check == "not_null":
        return f"{column} is never blank"
    if check == "unique":
        return f"{column} is unique"
    if check == "min":
        return f"{column} >= {value}"
    if check == "max":
        return f"{column} <= {value}"
    if check == "allowed":
        return f"{column} in {list(value)}"
    return f"{column} matches /{value}/"


def _violations(s: pd.Series, check: str, value) -> pd.Series:
    """Boolean mask of rows that break one check."""
    blank = s.isna() | (s.astype(str).str.strip() == "")
    if check == "not_null":
        return blank if value else pd.Series(False, index=s.index)
    if check == "unique":
        return (s.duplicated(keep=False) & ~blank) if value else pd.Series(False, index=s.index)
    if check in ("min", "max"):
        num = pd.to_numeric(s, errors="coerce")
        not_number = num.isna() & ~blank   # text in a numeric column breaks the rule too
        return not_number | (num < float(value) if check == "min" else num > float(value))
    if check == "allowed":
        return ~blank & ~s.astype(str).isin({str(v) for v in value})
    if check == "pattern":
        rx = re.compile(str(value))
        # str(v) per value: pandas keeps blanks as NaN even after astype(str); those are excluded by ~blank.
        return ~blank & ~s.map(lambda v: bool(rx.fullmatch(str(v))))
    raise ValueError(f"Unknown check '{check}'.")


def validate_rules(rules: list[dict]) -> list[dict]:
    for i, rule in enumerate(rules, 1):
        if not isinstance(rule, dict) or not rule.get("column"):
            raise ValueError(f"Rule {i} needs a 'column'.")
        unknown = set(rule) - {"column", *CHECKS}
        if unknown:
            raise ValueError(f"Rule {i} has unknown setting(s): {', '.join(sorted(unknown))}. "
                             f"Use: {', '.join(CHECKS)}.")
        if not set(rule) & set(CHECKS):
            raise ValueError(f"Rule {i} ({rule['column']}) has no check. Use: {', '.join(CHECKS)}.")
        if "pattern" in rule:
            try:
                re.compile(str(rule["pattern"]))
            except re.error as e:
                raise ValueError(f"Rule {i} has an invalid pattern: {e}") from e
        if "allowed" in rule and not isinstance(rule["allowed"], (list, tuple)):
            raise ValueError(f"Rule {i}: 'allowed' must be a list.")
    return rules


def check_rules(migrated: pd.DataFrame, rules: list[dict] | None,
                legacy: pd.DataFrame | None = None) -> pd.DataFrame:
    """One row per check: violations in the migrated (and legacy) report, with example values.

    Only the migrated report decides pass/fail; the legacy count shows whether a problem is new.
    """
    cols = ["rule", "column", "migrated_violations", "legacy_violations", "examples", "passed"]
    if not rules:
        return pd.DataFrame(columns=cols)
    out = []
    for rule in validate_rules(rules):
        c = rule["column"]
        for check in CHECKS:
            if check not in rule:
                continue
            row = {"rule": _describe(c, check, rule[check]), "column": c}
            if c not in migrated.columns:
                row.update(migrated_violations=len(migrated), legacy_violations=None,
                           examples="column not found in the migrated report", passed=False)
                out.append(row)
                continue
            bad = _violations(migrated[c], check, rule[check])
            n = int(bad.sum())
            examples = migrated.loc[bad, c].drop_duplicates().head(MAX_EXAMPLES).tolist()
            legacy_n = (int(_violations(legacy[c], check, rule[check]).sum())
                        if legacy is not None and c in legacy.columns else None)
            row.update(migrated_violations=n, legacy_violations=legacy_n,
                       examples=", ".join("blank" if pd.isna(v) else repr(v) for v in examples), passed=n == 0)
            out.append(row)
    return pd.DataFrame(out, columns=cols)


def load_rules(path: str | Path) -> list[dict]:
    """Rules from a TOML file ([[rule]] tables) or a JSON list."""
    path = Path(path)
    text = path.read_text(encoding="utf-8")
    rules = json.loads(text) if path.suffix.lower() == ".json" else tomllib.loads(text).get("rule", [])
    if not isinstance(rules, list):
        raise ValueError(f"{path} must hold a list of rules.")
    return validate_rules(rules)
