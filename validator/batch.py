"""Validate many report pairs in one run, from a TOML config.

    python -m validator.batch reports.toml --out-dir results

Writes one Markdown + HTML report per pair, plus index.html and summary.csv, and exits 1
if any report fails or errors - so a whole migration can gate a CI/CD pipeline.

Config (paths are relative to the config file):

    [defaults]            # optional, applies to every report
    abs_tol = 0.01
    rel_tol = 0.0

    [[report]]
    name = "Monthly sales"
    legacy = "legacy_sales.csv"          # or legacy_table = "catalog.schema.table" (Databricks)
    migrated = "migrated_sales.xlsx"
    sheet = "Sales"                      # optional, Excel only
    keys = ["month", "region", "product"]  # optional - detected when left out
    measures = ["revenue", "cost"]       # optional
    rename = { revenue = "net_revenue" } # optional, legacy = migrated
    group_by = ["region"]                # optional - compare totals per group instead of rows
    date_col = "day"                     # optional, with grain = "day" | "month" | "quarter" | "year"
    grain = "month"
"""
from __future__ import annotations

import argparse
import re
import sys
import tomllib
from html import escape
from pathlib import Path

import pandas as pd

from .compare import compare_aggregated, compare_reports
from .explain import build_findings, to_markdown
from .html_report import CSS, to_html
from .keys import suggest_keys
from .sources import databricks_settings, read_databricks_table, read_table_file

ALLOWED = {"name", "legacy", "migrated", "legacy_table", "migrated_table", "sheet", "keys", "measures",
           "rename", "group_by", "date_col", "grain", "abs_tol", "rel_tol"}


def _slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "report"


def _load(spec: dict, side: str, base: Path) -> pd.DataFrame:
    if spec.get(f"{side}_table"):
        env = databricks_settings()
        return read_databricks_table(spec[f"{side}_table"], env["server_hostname"], env["http_path"],
                                     env["access_token"])
    if not spec.get(side):
        raise ValueError(f"'{side}' (file) or '{side}_table' is required.")
    path = Path(spec[side])
    return read_table_file(path if path.is_absolute() else base / path, sheet=spec.get("sheet", 0))


def run_one(spec: dict, base: Path):
    """Return (result, keys_note) for one config entry. Raises ValueError on bad input."""
    unknown = set(spec) - ALLOWED
    if unknown:
        raise ValueError(f"Unknown setting(s): {', '.join(sorted(unknown))}.")
    legacy, migrated = _load(spec, "legacy", base), _load(spec, "migrated", base)
    tol = {"abs_tol": float(spec.get("abs_tol", 0.01)), "rel_tol": float(spec.get("rel_tol", 0.0))}
    if spec.get("group_by") or spec.get("grain"):
        result = compare_aggregated(legacy, migrated, list(spec.get("group_by", [])), spec.get("measures"),
                                    spec.get("date_col"), spec.get("grain"), rename=spec.get("rename"), **tol)
        return result, "summary"
    keys, note = spec.get("keys"), "given"
    if not keys:
        keys, note = suggest_keys(legacy, migrated), "detected"
        if not keys:
            raise ValueError("No unique key found - set 'keys', or use 'group_by' to compare totals.")
    result = compare_reports(legacy, migrated, list(keys), spec.get("measures"), rename=spec.get("rename"), **tol)
    return result, note


def run_batch(config_path: str | Path, out_dir: str | Path | None = None) -> pd.DataFrame:
    config_path = Path(config_path)
    with open(config_path, "rb") as f:
        config = tomllib.load(f)
    defaults, reports = config.get("defaults", {}), config.get("report", [])
    if not reports:
        raise ValueError(f"{config_path} has no [[report]] entries.")
    out = Path(out_dir) if out_dir else None
    if out:
        out.mkdir(parents=True, exist_ok=True)

    rows, seen = [], set()
    for i, entry in enumerate(reports, 1):
        spec = {**defaults, **entry}
        name = spec.get("name") or f"Report {i}"
        slug = _slug(name)
        while slug in seen:
            slug += "-x"
        seen.add(slug)
        row = {"report": name, "verdict": "ERROR", "match_rate_pct": None, "compared_keys": None,
               "mismatched": None, "missing_in_migrated": None, "extra_in_migrated": None,
               "columns_missing": "", "keys": "", "detail": "", "file": ""}
        try:
            result, note = run_one(spec, config_path.parent)
            s = result.summary
            row.update(verdict="PASS" if s["passed"] else "FAIL", match_rate_pct=s["match_rate_pct"],
                       compared_keys=s["compared_keys"], mismatched=s["mismatched"],
                       missing_in_migrated=s["missing_in_migrated"], extra_in_migrated=s["extra_in_migrated"],
                       columns_missing=", ".join(s["columns_missing_in_migrated"]),
                       keys=", ".join(result.keys) + (f" ({note})" if note != "given" else ""))
            if out:
                findings = build_findings(result)
                (out / f"{slug}.md").write_text(to_markdown(result, findings), encoding="utf-8")
                (out / f"{slug}.html").write_text(to_html(result, findings, title=name), encoding="utf-8")
                row["file"] = f"{slug}.html"
        except Exception as e:  # one bad report must not stop the rest of the run
            row["detail"] = f"{type(e).__name__}: {e}"
        rows.append(row)

    summary = pd.DataFrame(rows)
    if out:
        summary.to_csv(out / "summary.csv", index=False)
        (out / "index.html").write_text(index_html(summary), encoding="utf-8")
    return summary


def index_html(summary: pd.DataFrame) -> str:
    counts = summary["verdict"].value_counts()
    head = "".join(f"<th>{h}</th>" for h in ("Report", "Verdict", "Match rate", "Mismatched", "Missing",
                                              "Extra", "Columns missing", "Keys / detail"))
    body = ""
    for r in summary.itertuples(index=False):
        name = f'<a href="{escape(r.file)}">{escape(r.report)}</a>' if r.file else escape(r.report)
        cls = {"PASS": "info", "FAIL": "high"}.get(r.verdict, "high")
        num = lambda v: "" if v is None or pd.isna(v) else f"{v:g}"
        body += (f"<tr><td>{name}</td><td><span class='sev {cls}'>{r.verdict}</span></td>"
                 f"<td class='num'>{num(r.match_rate_pct)}{'%' if r.match_rate_pct is not None and not pd.isna(r.match_rate_pct) else ''}</td>"
                 f"<td class='num'>{num(r.mismatched)}</td><td class='num'>{num(r.missing_in_migrated)}</td>"
                 f"<td class='num'>{num(r.extra_in_migrated)}</td><td>{escape(r.columns_missing)}</td>"
                 f"<td>{escape(r.keys or r.detail)}</td></tr>")
    verdict = "PASS" if (summary["verdict"] == "PASS").all() else "FAIL"
    return ("<!doctype html><html lang='en'><head><meta charset='utf-8'>"
            "<meta name='viewport' content='width=device-width,initial-scale=1'>"
            f"<title>Migration validation summary</title><style>{CSS}</style></head><body><main>"
            "<h1>Migration validation summary</h1>"
            f"<div class='muted'>{len(summary)} reports · {counts.get('PASS', 0)} pass · "
            f"{counts.get('FAIL', 0)} fail · {counts.get('ERROR', 0)} error</div>"
            f"<div class='verdict {verdict.lower()}'>{verdict}</div>"
            f"<div class='scroll'><table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>"
            "</main></body></html>")


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Validate many migrated reports from a TOML config.")
    p.add_argument("config", type=Path, help="TOML file with [[report]] entries")
    p.add_argument("--out-dir", type=Path, help="write per-report Markdown/HTML, index.html and summary.csv here")
    a = p.parse_args(argv)
    try:
        summary = run_batch(a.config, a.out_dir)
    except (OSError, ValueError, tomllib.TOMLDecodeError) as e:
        p.error(str(e))
    cols = ["report", "verdict", "match_rate_pct", "mismatched", "missing_in_migrated", "extra_in_migrated",
            "columns_missing", "keys", "detail"]
    print(summary[cols].to_string(index=False))
    if a.out_dir:
        print(f"\nReports written to {a.out_dir / 'index.html'}")
    return 0 if (summary["verdict"] == "PASS").all() else 1


if __name__ == "__main__":
    raise SystemExit(main())
