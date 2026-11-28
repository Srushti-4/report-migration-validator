"""Entitlement (row-level access) testing.

Given the full report, the access rules per role, and the report as each role
actually sees it, check that every role sees exactly its allowed rows:
  leaked rows    - returned to the role but not allowed  (security defect)
  missing rows   - allowed but not returned               (over-restriction)

Rules file format (CSV/Excel), one row per allowed value:
    role,column,allowed_value
    north_manager,region,North
    finance,region,*            <- '*' means every value
"""
from __future__ import annotations

from dataclasses import dataclass

import pandas as pd

from .compare import key_text, normalise_keys

ALL = "*"


@dataclass
class RoleResult:
    role: str
    rule_text: str
    expected_rows: int
    returned_rows: int
    leaked: pd.DataFrame
    missing: pd.DataFrame
    duplicate_rows: int = 0      # same key returned more than once (join fan-out)
    no_output: bool = False      # rules exist but no report was supplied for this role

    @property
    def passed(self) -> bool:
        return not self.no_output and self.duplicate_rows == 0 and self.leaked.empty and self.missing.empty


def parse_rules(rules: pd.DataFrame) -> dict[str, dict[str, set[str]]]:
    need = {"role", "column", "allowed_value"}
    if not need.issubset(rules.columns):
        raise ValueError(f"Rules need columns {sorted(need)}; got {list(rules.columns)}")
    out: dict[str, dict[str, set[str]]] = {}
    for r in rules.itertuples(index=False):
        out.setdefault(str(r.role).strip(), {}).setdefault(str(r.column).strip(), set()).add(
            str(r.allowed_value).strip()
        )
    return out


def allowed_rows(full: pd.DataFrame, rule: dict[str, set[str]]) -> pd.DataFrame:
    mask = pd.Series(True, index=full.index)
    for col, values in rule.items():
        if col not in full.columns:
            raise ValueError(f"Rule column '{col}' is not in the report.")
        if ALL not in values:
            mask &= full[col].map(key_text).isin({key_text(v) for v in values})
    return full[mask]


_keyed = normalise_keys


def check_entitlements(
    full: pd.DataFrame,
    role_outputs: dict[str, pd.DataFrame],
    rules: pd.DataFrame | dict[str, dict[str, set[str]]],
    keys: list[str],
) -> list[RoleResult]:
    parsed = parse_rules(rules) if isinstance(rules, pd.DataFrame) else rules
    unknown = sorted(set(role_outputs) - set(parsed))
    if unknown:
        raise ValueError(f"No rules defined for role(s): {unknown}")

    full = _keyed(full, keys)
    results = []
    for role, rule in parsed.items():
        expected = allowed_rows(full, rule)[keys].drop_duplicates()
        rule_text = "; ".join(
            f"{c} = {'all' if ALL in v else ', '.join(sorted(v))}" for c, v in rule.items()
        )
        if role not in role_outputs:  # a forgotten file must not look like a pass
            results.append(RoleResult(role, rule_text, len(expected), 0,
                                      full.iloc[0:0], full.iloc[0:0], no_output=True))
            continue
        returned = _keyed(role_outputs[role], keys)
        got = returned[keys].drop_duplicates()
        merged = expected.merge(got, on=keys, how="outer", indicator=True)
        leaked_keys = merged[merged["_merge"] == "right_only"][keys]
        missing_keys = merged[merged["_merge"] == "left_only"][keys]
        results.append(RoleResult(
            duplicate_rows=int(returned.duplicated(subset=keys).sum()),
            role=role,
            rule_text=rule_text,
            expected_rows=len(expected),
            returned_rows=len(got),
            leaked=returned.merge(leaked_keys, on=keys).sort_values(keys).reset_index(drop=True),
            missing=full.merge(missing_keys, on=keys).sort_values(keys).reset_index(drop=True),
        ))
    return results


def summary_frame(results: list[RoleResult]) -> pd.DataFrame:
    return pd.DataFrame([{
        "role": r.role,
        "access rule": r.rule_text,
        "expected rows": r.expected_rows,
        "returned rows": r.returned_rows,
        "leaked rows": len(r.leaked),
        "missing rows": len(r.missing),
        "duplicate rows": r.duplicate_rows,
        "result": "PASS" if r.passed else ("FAIL - no report supplied" if r.no_output else "FAIL"),
    } for r in results])


def sample_entitlement_case() -> tuple[pd.DataFrame, pd.DataFrame, dict[str, pd.DataFrame]]:
    """Sample: three roles, two planted defects.

    north_manager - correct
    south_manager - East rows for 2025-01 leak in (row filter defect)
    finance       - should see everything, but 2025-06 rows are missing (over-restrictive filter)
    """
    from .sample_data import make_reports

    full, _ = make_reports()
    rules = pd.DataFrame([
        {"role": "north_manager", "column": "region", "allowed_value": "North"},
        {"role": "south_manager", "column": "region", "allowed_value": "South"},
        {"role": "finance", "column": "region", "allowed_value": ALL},
    ])
    north = full[full["region"] == "North"]
    south = pd.concat([
        full[full["region"] == "South"],
        full[(full["region"] == "East") & (full["month"] == "2025-01")],
    ])
    finance = full[full["month"] != "2025-06"]
    outputs = {"north_manager": north, "south_manager": south, "finance": finance}
    return full, rules, {k: v.reset_index(drop=True) for k, v in outputs.items()}
