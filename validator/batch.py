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
    rules = [ { column = "revenue", min = 0 }, { column = "region", not_null = true } ]  # optional

    # A legacy SQL database instead of a file (SQLAlchemy URL; ${VAR} is read from the environment):
    # legacy_db = "mssql+pyodbc://reader:${LEGACY_DB_PASSWORD}@sqlhost/sales?driver=ODBC+Driver+18+for+SQL+Server"
    # legacy_query = "SELECT month, region, product, revenue FROM dbo.monthly_sales"

Run history: pass --history history.csv to append every run, and index.html shows the trend
("14 of 20 reports passing, up from 9").
"""
from __future__ import annotations

import argparse
import datetime
import re
import tomllib
from html import escape
from pathlib import Path

import pandas as pd

from .compare import compare_aggregated, compare_reports
from .explain import build_findings, to_markdown
from .html_report import CSS, to_html
from .keys import suggest_keys
from .sources import databricks_settings, read_databricks_table, read_sql, read_table_file

ALLOWED = {"name", "legacy", "migrated", "legacy_table", "migrated_table", "legacy_db", "migrated_db",
           "legacy_query", "migrated_query", "sheet", "keys", "measures", "rename", "group_by", "date_col", "grain",
           "abs_tol", "rel_tol", "rules"}
HISTORY_COLUMNS = ["run_at", "report", "verdict", "match_rate_pct"]


def _slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "report"


def _load(spec: dict, side: str, base: Path) -> pd.DataFrame:
    if spec.get(f"{side}_db"):
        if not spec.get(f"{side}_query"):
            raise ValueError(f"'{side}_db' needs '{side}_query'.")
        return read_sql(spec[f"{side}_db"], query=spec[f"{side}_query"])
    if spec.get(f"{side}_table"):
        env = databricks_settings()
        return read_databricks_table(spec[f"{side}_table"], env["server_hostname"], env["http_path"],
                                     env["access_token"])
    if not spec.get(side):
        raise ValueError(f"'{side}' (file), '{side}_db' (database) or '{side}_table' (Databricks) is required.")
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
                                    spec.get("date_col"), spec.get("grain"), rename=spec.get("rename"),
                                    rules=spec.get("rules"), **tol)
        return result, "summary"
    keys, note = spec.get("keys"), "given"
    if not keys:
        keys, note = suggest_keys(legacy, migrated), "detected"
        if not keys:
            raise ValueError("No unique key found - set 'keys', or use 'group_by' to compare totals.")
    result = compare_reports(legacy, migrated, list(keys), spec.get("measures"), rename=spec.get("rename"),
                             rules=spec.get("rules"), **tol)
    return result, note


def update_history(summary: pd.DataFrame, history_path: str | Path, run_at: str | None = None) -> pd.DataFrame:
    """Append this run to the history CSV and return the full history."""
    history_path = Path(history_path)
    run_at = run_at or datetime.datetime.now(datetime.UTC).strftime("%Y-%m-%d %H:%M:%S UTC")
    new = summary.assign(run_at=run_at)[HISTORY_COLUMNS]
    if history_path.exists():
        old = pd.read_csv(history_path)
        missing = set(HISTORY_COLUMNS) - set(old.columns)
        if missing:
            raise ValueError(f"{history_path} is not a validator history file (missing {', '.join(sorted(missing))}).")
        full = pd.concat([old[HISTORY_COLUMNS], new], ignore_index=True)
    else:
        history_path.parent.mkdir(parents=True, exist_ok=True)
        full = new
    full.to_csv(history_path, index=False)
    return full


def progress(history: pd.DataFrame) -> pd.DataFrame:
    """One row per run: when, reports passing, total."""
    runs = history.groupby("run_at", sort=True)["verdict"].agg(
        passing=lambda v: int((v == "PASS").sum()), total="count").reset_index()
    return runs


def run_batch(config_path: str | Path, out_dir: str | Path | None = None,
              history: str | Path | None = None) -> pd.DataFrame:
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
    hist = update_history(summary, history) if history else None
    if out:
        summary.to_csv(out / "summary.csv", index=False)
        (out / "index.html").write_text(index_html(summary, hist), encoding="utf-8")
    return summary


def _progress_html(history: pd.DataFrame) -> tuple[str, dict]:
    """Trend section for index.html, plus each report's verdict in the previous run."""
    runs = progress(history)
    previous: dict = {}
    if len(runs) > 1:
        prev_run = runs["run_at"].iloc[-2]
        prev = history[history["run_at"] == prev_run]
        previous = dict(zip(prev["report"], prev["verdict"], strict=True))
    last = runs.iloc[-1]
    line = f"{int(last.passing)} of {int(last.total)} reports passing"
    if len(runs) > 1:
        before = runs.iloc[-2]
        delta = int(last.passing) - int(before.passing)
        line += (f", {'up' if delta > 0 else 'down'} from {int(before.passing)} last run" if delta
                 else f", same as last run ({int(before.passing)})")
    bars = "".join(
        f"<div class='run' title='{escape(str(r.run_at))}: {int(r.passing)} of {int(r.total)} passing'>"
        f"<div class='fill' style='height:{(r.passing / r.total * 100) if r.total else 0:.0f}%'></div>"
        f"<span>{int(r.passing)}/{int(r.total)}</span></div>"
        for r in runs.tail(12).itertuples(index=False))
    style = ("<style>.trend{display:flex;gap:8px;align-items:flex-end;height:120px;margin:10px 0 4px}"
             ".run{flex:1;max-width:56px;height:100%;background:var(--line);border-radius:6px;position:relative;"
             "display:flex;align-items:flex-end;overflow:hidden}.fill{width:100%;background:var(--pass)}"
             ".run span{position:absolute;top:4px;width:100%;text-align:center;font-size:.72rem;color:var(--fg)}"
             "</style>")
    html = (f"{style}<h2>Migration progress</h2><div class='muted'>{escape(line)} · last {min(len(runs), 12)} "
            f"run(s)</div><div class='trend'>{bars}</div>")
    return html, previous


def index_html(summary: pd.DataFrame, history: pd.DataFrame | None = None) -> str:
    counts = summary["verdict"].value_counts()
    trend, previous = _progress_html(history) if history is not None and len(history) else ("", {})
    head = "".join(f"<th>{h}</th>" for h in ("Report", "Verdict", "Last run", "Match rate", "Mismatched",
                                              "Missing", "Extra", "Columns missing", "Keys / detail"))
    body = ""
    for r in summary.itertuples(index=False):
        name = f'<a href="{escape(r.file)}">{escape(r.report)}</a>' if r.file else escape(r.report)
        cls = {"PASS": "info", "FAIL": "high"}.get(r.verdict, "high")
        num = lambda v: "" if v is None or pd.isna(v) else f"{v:g}"
        was = previous.get(r.report, "")
        change = "" if not was else ("same" if was == r.verdict else f"was {was}")
        body += (f"<tr><td>{name}</td><td><span class='sev {cls}'>{r.verdict}</span></td><td>{escape(change)}</td>"
                 f"<td class='num'>{num(r.match_rate_pct)}{'' if num(r.match_rate_pct) == '' else '%'}</td>"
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
            f"<div class='verdict {verdict.lower()}'>{verdict}</div>{trend}<h2>Reports</h2>"
            f"<div class='scroll'><table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>"
            "</main></body></html>")


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Validate many migrated reports from a TOML config.")
    p.add_argument("config", type=Path, help="TOML file with [[report]] entries")
    p.add_argument("--out-dir", type=Path, help="write per-report Markdown/HTML, index.html and summary.csv here")
    p.add_argument("--history", type=Path, help="append this run to a history CSV; index.html then shows the trend")
    a = p.parse_args(argv)
    try:
        summary = run_batch(a.config, a.out_dir, a.history)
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
