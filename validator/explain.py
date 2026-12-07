"""Turn a ComparisonResult into findings a reviewer can act on.

1. Rule-based findings (always available, no API key needed): where problems
   cluster, constant multipliers/offsets, rounding, and text-formatting drift.
2. Optional AI narrative from Claude that explains likely root causes and the
   next checks to run, grounded only in the findings and sample rows.
"""
from __future__ import annotations

import json

import numpy as np
import pandas as pd

from .compare import EXTRA, MISMATCH, MISSING, ComparisonResult
from .drift import precision_findings, time_shift_findings

CONCENTRATION = 0.6  # a key value holding >= 60% of a problem's rows is called out
MODEL = "claude-opus-5-5"


def _concentration(rows: pd.DataFrame, keys: list[str]) -> list[str]:
    notes = []
    if len(rows) < 2:
        return notes
    for k in keys:
        counts = rows[k].value_counts()
        top, n = counts.index[0], int(counts.iloc[0])
        if n / len(rows) >= CONCENTRATION:
            notes.append(f"{k} = {top} ({n} of {len(rows)})")
    return notes


def _measure_pattern(rows: pd.DataFrame, m: str) -> str | None:
    l, r = rows[f"{m}_legacy"].astype(float), rows[f"{m}_migrated"].astype(float)
    valid = l.notna() & r.notna()
    l, r = l[valid], r[valid]
    if l.empty:
        return "values are null on one side"
    if ((r + l).abs() < 1e-9).all():
        return "sign is flipped (migrated = -legacy)"
    nonzero = l != 0
    if nonzero.any():
        ratio = (r[nonzero] / l[nonzero]).round(4)
        if ratio.nunique() == 1 and ratio.iloc[0] != 1:
            pct = (ratio.iloc[0] - 1) * 100
            return (f"migrated is consistently {abs(pct):.1f}% {'higher' if pct > 0 else 'lower'} "
                    f"(x{ratio.iloc[0]}) - looks like a multiplier, e.g. tax, FX or unit conversion")
    diff = (r - l).round(6)
    if diff.nunique() == 1:
        return f"constant offset of {diff.iloc[0]:+g} on every affected row"
    if (diff.abs() < 1).all():
        return "differences are all below 1 - likely rounding or precision changes"
    return None


def _text_pattern(rows: pd.DataFrame, a: str) -> str | None:
    l = rows[f"{a}_legacy"].astype(str)
    r = rows[f"{a}_migrated"].astype(str)
    if (l.str.strip().str.lower() == r.str.strip().str.lower()).all():
        return "only case/whitespace differs - a formatting change, not a data change"
    return None


# What to check for each kind of problem, most common causes first.
CHECKLIST = {
    MISSING: {
        "title": "Missing in migrated - rows the legacy report has but the migrated one does not",
        "checks": [
            "Filters: compare the WHERE clauses (status, region, product, active/deleted flags).",
            "Joins: an INNER JOIN to a lookup table drops rows with no match - try a LEFT JOIN.",
            "Dates: check the date range, cut-off day, fiscal vs calendar month and time zone (UTC vs local).",
            "Load: confirm the source table was fully loaded for this period (row counts per day/month).",
            "Keys: check the key columns were not reformatted (e.g. '2025-06' vs '2025-06-01', leading zeros).",
        ],
    },
    EXTRA: {
        "title": "Extra in migrated - rows only the migrated report has",
        "checks": [
            "Test or dummy data: look for test customers/products or values like 'TEST', 'X', 'Dummy'.",
            "Missing filter: the legacy report may exclude cancelled, deleted or inactive rows.",
            "Join fan-out: a one-to-many join can create new key combinations - check join cardinality.",
            "Dates: the migrated date range may be wider, or include future/open periods.",
            "Keys: the same row may appear under a changed key value (trimmed, re-cased, re-coded).",
        ],
    },
    MISMATCH: {
        "title": "Data mismatch - same row in both reports, different values",
        "checks": [
            "Constant % difference: tax, FX rate, discount or unit conversion applied differently.",
            "Small differences (< 1): rounding - compare ROUND/CAST precision and when rounding happens.",
            "Sign flipped: debit/credit or returns sign convention.",
            "x100 / x1000: percent vs fraction, cents vs units, or thousands scaling.",
            "Null vs 0 or blank: check COALESCE / NULL handling and lookup joins with no match.",
            "Text only differs in case/spaces: formatting (TRIM/UPPER), not a data defect.",
            "Otherwise: aggregation level (SUM vs AVG, double counting), business-rule changes, "
            "or a different source of truth for the column.",
        ],
    },
}


def _num_hint(l, r) -> str:
    if pd.isna(l) or pd.isna(r):
        side = "legacy" if pd.isna(l) else "migrated"
        return f"blank on the {side} side - check NULL handling or a lookup join"
    l, r = float(l), float(r)
    if l == 0 or r == 0:
        return f"{l:g} vs {r:g} - check NULL-vs-0 handling or a missing component in the calculation"
    if abs(r + l) < 1e-9:
        return "sign flipped - check debit/credit or returns sign convention"
    diff, ratio = r - l, r / l
    for scale, why in ((100, "percent vs fraction or cents vs units"), (1000, "thousands scaling")):
        if abs(ratio - scale) / scale < 1e-6 or abs(ratio - 1 / scale) * scale < 1e-6:
            return f"x{ratio:g} - looks like {why}"
    if abs(diff) < 1:
        return f"off by {diff:+.4g} - likely rounding or precision"
    pct = (ratio - 1) * 100
    return (f"{pct:+.1f}% - check tax, FX, discount or unit conversion; "
            "if it varies by row, check aggregation (double counting) or the calculation logic")


def _text_hint(l, r) -> str:
    if pd.isna(l) or pd.isna(r) or str(l).strip() == "" or str(r).strip() == "":
        return "blank on one side - check the lookup join or default value"
    if str(l).strip().lower() == str(r).strip().lower():
        return "case/whitespace only - formatting (TRIM/UPPER), not a data defect"
    return f"'{l}' vs '{r}' - check the mapping/lookup table or which system is the source of truth"


def row_suggestion(row: pd.Series, result: ComparisonResult) -> str:
    """A short likely-cause / next-check for one non-matching row."""
    if row["status"] == MISSING:
        return "Not in migrated - check filters, INNER joins and the date cut-off for this slice."
    if row["status"] == EXTRA:
        return "Only in migrated - check for test data, a missing exclusion filter or join fan-out."
    if row["status"] != MISMATCH:
        return ""
    hints = []
    for col in [c for c in str(row["mismatched_columns"]).split(", ") if c]:
        l, r = row.get(f"{col}_legacy"), row.get(f"{col}_migrated")
        hint = _num_hint(l, r) if col in result.measures else _text_hint(l, r)
        hints.append(f"{col}: {hint}")
    return "; ".join(hints)


def issues_with_suggestions(result: ComparisonResult) -> pd.DataFrame:
    """result.issues() plus a 'suggestion' column."""
    issues = result.issues()
    issues["suggestion"] = [row_suggestion(r, result) for _, r in issues.iterrows()] if len(issues) else []
    return issues


def build_findings(result: ComparisonResult) -> list[dict]:
    """Return findings ordered by severity: high, medium, info."""
    s, rows, keys = result.summary, result.rows, result.keys
    findings: list[dict] = []

    dropped, added = s.get("columns_missing_in_migrated", []), s.get("columns_extra_in_migrated", [])
    if dropped:
        findings.append({"severity": "high", "title": "Columns missing in migrated report",
                         "detail": f"{', '.join(dropped)} - dropped, or renamed (map renamed columns "
                                   "so they are compared)."})
    if added:
        findings.append({"severity": "info", "title": "New columns in migrated report",
                         "detail": f"{', '.join(added)} - not compared."})
    rr = result.rule_results
    if rr is not None and len(rr):
        for _, r in rr[~rr["passed"].astype(bool)].iterrows():
            was = r["legacy_violations"]
            legacy_note = ("" if was is None or pd.isna(was)
                           else " - also broken in legacy" if was else " - new in the migrated report")
            ex = f" e.g. {r['examples']}" if r["examples"] else ""
            findings.append({"severity": "high", "title": f"Rule failed: {r['rule']}",
                             "detail": f"{int(r['migrated_violations'])} row(s){ex}{legacy_note}."})

    if s["passed"]:
        findings.insert(0, {"severity": "info", "title": "Reports match",
                            "detail": f"All {s['compared_keys']} keys match within tolerance."})
        findings += precision_findings(result)
        return findings

    if s["legacy_rows"] != s["migrated_rows"]:
        findings.append({"severity": "high", "title": "Row count differs",
                         "detail": f"Legacy has {s['legacy_rows']} rows, migrated has {s['migrated_rows']}."})

    for status, title, sev in ((MISSING, "Rows missing in migrated report", "high"),
                               (EXTRA, "Unexpected extra rows in migrated report", "medium")):
        sub = rows[rows["status"] == status]
        if not sub.empty:
            where = _concentration(sub, keys)
            detail = f"{len(sub)} row(s)."
            if where:
                detail += (" Concentrated in " + "; ".join(where)
                           + " - check filters, joins or date cut-offs for this slice.")
            findings.append({"severity": sev, "title": title, "detail": detail})

    findings += time_shift_findings(result)
    findings += precision_findings(result)

    mism = rows[rows["status"] == MISMATCH]
    for col in result.measures + result.attributes:
        hit = mism[mism["mismatched_columns"].str.split(", ").apply(lambda cs, c=col: c in cs)]
        if hit.empty:
            continue
        is_measure = col in result.measures
        pattern = _measure_pattern(hit, col) if is_measure else _text_pattern(hit, col)
        where = _concentration(hit, keys)
        detail = f"{len(hit)} row(s) differ."
        if pattern:
            detail += f" Pattern: {pattern}."
        if where:
            detail += " Concentrated in " + "; ".join(where) + "."
        severity = "high" if is_measure else ("info" if pattern and "formatting" in pattern else "medium")
        findings.append({"severity": severity, "title": f"Column '{col}' does not match", "detail": detail})

    if result.profile is not None:
        for _, p in result.profile[result.profile["flags"] != ""].iterrows():
            if p["column"] in keys:
                continue
            findings.append({"severity": "medium", "title": f"Column profile changed: '{p['column']}'",
                             "detail": p["flags"] + "."})

    for _, t in result.measure_totals.iterrows():
        pct = t["difference_pct"]
        if pct not in (None, 0) and not pd.isna(pct) and abs(pct) >= 0.01:
            findings.append({"severity": "medium", "title": f"Total '{t['measure']}' changed",
                             "detail": f"{t['legacy_total']:,} -> {t['migrated_total']:,} ({pct:+.2f}%)."})

    order = {"high": 0, "medium": 1, "info": 2}
    return sorted(findings, key=lambda f: order[f["severity"]])


def _ai_payload(result: ComparisonResult, findings: list[dict], sample_rows: int = 15) -> str:
    issues = result.issues().head(sample_rows).replace({np.nan: None})
    return json.dumps({
        "keys": result.keys,
        "measures": result.measures,
        "summary": result.summary,
        "measure_totals": result.measure_totals.replace({np.nan: None}).to_dict("records"),
        "rule_based_findings": findings,
        "sample_issue_rows": issues.to_dict("records"),
    }, default=str, indent=1)


SYSTEM_PROMPT = """You are a data QA analyst reviewing a report migration from a legacy system to Databricks.
You receive the comparison summary, rule-based findings and sample rows that did not match.
Write a short review for the engineer who ran the validation:
- one line verdict (ready for production or not, and why);
- the likely root cause of each problem, tied to the evidence given;
- the next checks to run, as concrete steps (for example the SQL filter or join to inspect).
Only use facts present in the data provided. If the evidence does not support a cause, say it is unclear.
Use short Markdown sections and bullet points; stay under 250 words."""


def ai_explanation(result: ComparisonResult, findings: list[dict]) -> tuple[str | None, str | None]:
    """Ask Claude for a root-cause narrative. Returns (text, error); never raises."""
    try:
        import anthropic
    except ImportError:
        return None, "The 'anthropic' package is not installed."

    try:
        client = anthropic.Anthropic()
        response = client.beta.messages.create(
            model=MODEL,
            max_tokens=4000,
            output_config={"effort": "medium"},
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
            system=SYSTEM_PROMPT,
            messages=[{"role": "user", "content": _ai_payload(result, findings)}],
        )
    except anthropic.AuthenticationError:
        return None, "No valid Claude API credentials - set ANTHROPIC_API_KEY to enable AI explanations."
    except anthropic.RateLimitError:
        return None, "Claude API rate limit reached - try again shortly."
    except anthropic.APIStatusError as e:
        return None, f"Claude API error {e.status_code}: {e.message}"
    except anthropic.APIConnectionError:
        return None, "Could not reach the Claude API - check the network connection."
    except anthropic.AnthropicError as e:
        return None, f"Claude API unavailable: {e}"
    except TypeError as e:
        # The SDK raises TypeError before sending when no credentials are configured at all.
        if "authentication" not in str(e):
            raise
        return None, "No Claude API credentials found - set ANTHROPIC_API_KEY to enable AI explanations."

    if response.stop_reason == "refusal":
        return None, "Claude declined to answer this request."
    text = "".join(b.text for b in response.content if b.type == "text").strip()
    return (text or None), (None if text else "Claude returned an empty answer.")


def to_markdown(result: ComparisonResult, findings: list[dict], narrative: str | None = None) -> str:
    s = result.summary
    verdict = "PASS" if s["passed"] else "FAIL"
    lines = [
        "# Report Migration Validation",
        "",
        f"**Verdict: {verdict}** - match rate {s['match_rate_pct']}% "
        f"({s['matched']} of {s['compared_keys']} keys)",
        "",
        f"- Keys: {', '.join(result.keys)}"
        + (" (summary-level comparison: totals per group)" if s.get("level") == "summary" else ""),
        f"- Measures (tolerance {s['tolerance']['abs_tol']}): {', '.join(result.measures) or '-'}",
        f"- Legacy rows: {s['legacy_rows']} | Migrated rows: {s['migrated_rows']}",
        f"- Columns missing in migrated: {', '.join(s.get('columns_missing_in_migrated', [])) or '-'} | "
        f"New in migrated: {', '.join(s.get('columns_extra_in_migrated', [])) or '-'}",
        f"- Mismatched: {s['mismatched']} | Missing in migrated: {s['missing_in_migrated']} | "
        f"Extra in migrated: {s['extra_in_migrated']}",
        "",
        "## Totals",
        "",
        "| Measure | Legacy | Migrated | Difference | % |",
        "|---|---:|---:|---:|---:|",
    ]
    def num(x: float, sign: str = "") -> str:
        return f"{x:{sign},.0f}" if float(x).is_integer() else f"{x:{sign},.2f}"

    for _, t in result.measure_totals.iterrows():
        pct = "" if pd.isna(t["difference_pct"]) else f"{t['difference_pct']:+.2f}%"
        lines.append(f"| {t['measure']} | {num(t['legacy_total'])} | {num(t['migrated_total'])} "
                     f"| {num(t['difference'], '+')} | {pct} |")
    rr = result.rule_results
    if rr is not None and len(rr):
        lines += ["", "## Data-quality rules", "", "| Rule | Migrated violations | Legacy violations | Examples |",
                  "|---|---:|---:|---|"]
        for _, r in rr.iterrows():
            lv = r["legacy_violations"]
            was = "" if lv is None or pd.isna(lv) else int(lv)
            lines.append(f"| {'PASS' if r['passed'] else 'FAIL'} - {r['rule']} | {int(r['migrated_violations'])} "
                         f"| {was} | {r['examples']} |")
    lines += ["", "## Findings", ""]
    for f in findings:
        lines.append(f"- **[{f['severity'].upper()}] {f['title']}** - {f['detail']}")
    if result.profile is not None and (result.profile["flags"] != "").any():
        lines += ["", "## Column profile changes", "", "| Column | Change |", "|---|---|"]
        for _, p in result.profile[result.profile["flags"] != ""].iterrows():
            lines.append(f"| {p['column']} | {p['flags']} |")
    present = [st for st in (MISMATCH, MISSING, EXTRA) if s.get({MISMATCH: "mismatched", MISSING: "missing_in_migrated",
                                                                  EXTRA: "extra_in_migrated"}[st], 0)]
    if present:
        lines += ["", "## What to check", ""]
        for st in present:
            lines += [f"### {CHECKLIST[st]['title']}", ""] + [f"- {c}" for c in CHECKLIST[st]["checks"]] + [""]
    if narrative:
        lines += ["", "## AI review", "", narrative]
    return "\n".join(lines) + "\n"
