"""Self-contained HTML report (no external files) - easy to email or attach to a ticket."""
from __future__ import annotations

import datetime
from html import escape

import pandas as pd

from .compare import EXTRA, MISMATCH, MISSING, ComparisonResult
from .explain import CHECKLIST, issues_with_suggestions

MAX_ROWS = 500
LABELS = {MISMATCH: "Data mismatch", MISSING: "Missing in migrated", EXTRA: "Extra in migrated"}
COLORS = {MISMATCH: "#257de0", MISSING: "#f47230", EXTRA: "#00b894"}

CSS = """
:root{--bg:#fff;--fg:#1c1f24;--muted:#5d6470;--line:#e3e6ea;--card:#f7f8fa;--pass:#1a7f4b;--fail:#c0392b}
@media (prefers-color-scheme:dark){:root{--bg:#15171a;--fg:#e8eaed;--muted:#a3a9b3;--line:#2c3036;--card:#1d2024;--pass:#4cc38a;--fail:#ff7b6b}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--fg);font:15px/1.55 system-ui,-apple-system,"Segoe UI",sans-serif}
main{max-width:1100px;margin:0 auto;padding:32px 20px 64px}h1{font-size:1.6rem;margin:0 0 4px}h2{font-size:1.15rem;margin:32px 0 10px}
.muted{color:var(--muted)}.verdict{display:inline-block;font-weight:700;padding:6px 14px;border-radius:999px;margin:12px 0;color:#fff}
.pass{background:var(--pass)}.fail{background:var(--fail)}
.metrics{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:10px}
.metric{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:10px 14px}
.metric span{display:block;font-size:.8rem;color:var(--muted)}.metric strong{font-size:1.3rem}
table{border-collapse:collapse;width:100%;font-size:.85rem}th,td{text-align:left;padding:6px 8px;border-bottom:1px solid var(--line);vertical-align:top}
th{color:var(--muted);font-weight:600}td.num{text-align:right;font-variant-numeric:tabular-nums}
.scroll{overflow-x:auto;border:1px solid var(--line);border-radius:10px}
.sev{font-size:.72rem;font-weight:700;text-transform:uppercase;border:1px solid currentColor;border-radius:999px;padding:1px 7px;margin-right:6px}
.high{color:var(--fail)}.medium{color:var(--muted)}.info{color:#257de0}
ul.findings{list-style:none;padding:0}ul.findings li{margin:0 0 8px}
details{border-top:1px solid var(--line);padding:8px 0}summary{cursor:pointer;font-weight:600}
.bar{display:flex;height:14px;border-radius:7px;overflow:hidden;background:var(--line);margin:8px 0}
.legend span{margin-right:16px;font-size:.85rem}.dot{display:inline-block;width:10px;height:10px;border-radius:50%;margin-right:5px}
pre{white-space:pre-wrap;background:var(--card);border:1px solid var(--line);border-radius:10px;padding:12px}
"""


def _cell(v) -> str:
    if v is None or (not isinstance(v, str) and pd.isna(v)):
        return "<td></td>"
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        txt = f"{v:,.0f}" if float(v).is_integer() else f"{v:,.2f}"
        return f'<td class="num">{txt}</td>'
    return f"<td>{escape(str(v))}</td>"


def _table(df: pd.DataFrame) -> str:
    head = "".join(f"<th>{escape(str(c))}</th>" for c in df.columns)
    body = "".join("<tr>" + "".join(_cell(v) for v in row) + "</tr>" for row in df.itertuples(index=False))
    return f'<div class="scroll"><table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>'


def to_html(result: ComparisonResult, findings: list[dict], narrative: str | None = None,
            title: str = "Report Migration Validation") -> str:
    s = result.summary
    passed = s["passed"]
    counts = {MISMATCH: s["mismatched"], MISSING: s["missing_in_migrated"], EXTRA: s["extra_in_migrated"]}
    total_issues = sum(counts.values())
    parts = [f"<h1>{escape(title)}</h1>",
             f'<div class="muted">Generated {datetime.datetime.now():%Y-%m-%d %H:%M} · keys: '
             f'{escape(", ".join(result.keys))}'
             + (" · summary-level comparison (totals per group)" if s.get("level") == "summary" else "") + "</div>",
             f'<div class="verdict {"pass" if passed else "fail"}">{"PASS" if passed else "FAIL"}</div>']

    metrics = [("Match rate", f"{s['match_rate_pct']}%"), ("Matched", s["matched"]),
               ("Mismatched", s["mismatched"]), ("Missing in migrated", s["missing_in_migrated"]),
               ("Extra in migrated", s["extra_in_migrated"]),
               ("Columns missing", len(s.get("columns_missing_in_migrated", []))),
               ("Rules failed", s.get("rules_failed", 0))]
    parts.append('<div class="metrics">' + "".join(
        f'<div class="metric"><span>{escape(k)}</span><strong>{escape(str(v))}</strong></div>' for k, v in metrics)
        + "</div>")

    if total_issues:
        segs = "".join(f'<div style="width:{n / total_issues * 100:.2f}%;background:{COLORS[st]}" '
                       f'title="{LABELS[st]}: {n}"></div>' for st, n in counts.items() if n)
        legend = "".join(f'<span><i class="dot" style="background:{COLORS[st]}"></i>{LABELS[st]} {n}</span>'
                         for st, n in counts.items() if n)
        parts.append(f'<h2>Problem rows ({total_issues})</h2><div class="bar">{segs}</div><div class="legend">{legend}</div>')

    parts.append("<h2>Findings</h2><ul class='findings'>" + "".join(
        f'<li><span class="sev {f["severity"]}">{escape(f["severity"])}</span><strong>{escape(f["title"])}</strong>'
        f' - {escape(f["detail"])}</li>' for f in findings) + "</ul>")

    rr = result.rule_results
    if rr is not None and len(rr):
        shown = rr.assign(passed=rr["passed"].map(lambda v: "PASS" if v else "FAIL"))
        parts.append("<h2>Data-quality rules</h2><p class='muted'>Checks the migrated report must pass on its "
                     "own; the legacy count shows whether a problem is new.</p>" + _table(shown))

    if not result.measure_totals.empty:
        parts.append("<h2>Totals</h2>" + _table(result.measure_totals))

    present = [st for st, n in counts.items() if n]
    if present:
        parts.append("<h2>What to check</h2>" + "".join(
            f"<details><summary>{escape(CHECKLIST[st]['title'])}</summary><ul>"
            + "".join(f"<li>{escape(c)}</li>" for c in CHECKLIST[st]["checks"]) + "</ul></details>"
            for st in present))

    if result.profile is not None and not result.profile.empty:
        prof = result.profile.sort_values("flags", key=lambda f: f == "")
        parts.append("<h2>Column profile</h2><p class='muted'>Blanks, distinct values and ranges per column; "
                     "changes are listed under flags.</p>" + _table(prof))

    issues = issues_with_suggestions(result)
    if not issues.empty:
        cols = result.keys + ["status", "mismatched_columns", "suggestion"] + [
            f"{c}_{side}" for c in result.measures + result.attributes for side in ("legacy", "migrated")]
        shown = issues[[c for c in cols if c in issues.columns]].head(MAX_ROWS)
        note = f" (first {MAX_ROWS} of {len(issues)})" if len(issues) > MAX_ROWS else ""
        parts.append(f"<h2>Rows to review{note}</h2>" + _table(shown))

    if narrative:
        parts.append(f"<h2>AI review</h2><pre>{escape(narrative)}</pre>")

    return ("<!doctype html><html lang='en'><head><meta charset='utf-8'>"
            "<meta name='viewport' content='width=device-width,initial-scale=1'>"
            f"<title>{escape(title)}</title><style>{CSS}</style></head><body><main>"
            + "".join(parts) + "</main></body></html>")
