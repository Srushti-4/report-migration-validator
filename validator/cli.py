"""Command line: python -m validator.cli --sample   or   --legacy a.csv --migrated b.csv --keys k1,k2"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from .compare import GRAINS, compare_aggregated, compare_reports, parse_rename
from .explain import ai_explanation, build_findings, issues_with_suggestions, to_markdown
from .html_report import to_html
from .keys import suggest_keys
from .rules import load_rules
from .sample_data import KEYS, make_reports
from .sources import read_sql, read_table_file


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Validate a migrated report against its legacy version.")
    p.add_argument("--sample", action="store_true", help="use the built-in sample reports")
    p.add_argument("--legacy", type=Path, help="legacy report (.csv, .parquet, .xlsx, .xlsm, .xls)")
    p.add_argument("--migrated", type=Path, help="migrated report (.csv, .parquet, .xlsx, .xlsm, .xls)")
    p.add_argument("--legacy-db", help="read the legacy report from a database (SQLAlchemy URL; ${VAR} expanded)")
    p.add_argument("--legacy-query", help="SQL query for --legacy-db")
    p.add_argument("--migrated-db", help="read the migrated report from a database (SQLAlchemy URL)")
    p.add_argument("--migrated-query", help="SQL query for --migrated-db")
    p.add_argument("--sheet", default=0, help="Excel sheet name or index (default: first sheet)")
    p.add_argument("--keys", help="comma-separated key columns, e.g. month,region,product (default: detected)")
    p.add_argument("--group-by", help="compare totals per these columns instead of row by row, e.g. region")
    p.add_argument("--date-col", help="date column to roll up with --grain (summary comparison)")
    p.add_argument("--grain", choices=list(GRAINS), help="truncate --date-col to day, month, quarter or year")
    p.add_argument("--measures", help="comma-separated numeric columns (default: all shared numeric columns)")
    p.add_argument("--tolerance", type=float, default=0.01, help="absolute tolerance for numbers (default 0.01)")
    p.add_argument("--rel-tol", type=float, default=0.0,
                   help="relative tolerance, e.g. 0.001 = 0.1%% of the legacy value (default 0)")
    p.add_argument("--rename", help="columns renamed in the migration, legacy=migrated, e.g. revenue=net_revenue")
    p.add_argument("--rules", type=Path, help="data-quality rules file (TOML [[rule]] tables or a JSON list)")
    p.add_argument("--ai", action="store_true", help="add an AI root-cause review from Claude")
    p.add_argument("--out", type=Path, help="write the Markdown report here")
    p.add_argument("--html", type=Path, help="write a self-contained HTML report here")
    p.add_argument("--issues-csv", type=Path, help="write the non-matching rows here")
    a = p.parse_args(argv)

    if a.sample:
        legacy, migrated = make_reports()
        keys = KEYS
    else:
        if not ((a.legacy or a.legacy_db) and (a.migrated or a.migrated_db)):
            p.error("give --sample, or a legacy and a migrated source (--legacy/--legacy-db, --migrated/--migrated-db)")
        sheet = int(a.sheet) if str(a.sheet).isdigit() else a.sheet

        def load(path, db, query, side):
            if db:
                if not query:
                    p.error(f"--{side}-db needs --{side}-query")
                return read_sql(db, query=query)
            return read_table_file(path, sheet=sheet)

        try:
            legacy = load(a.legacy, a.legacy_db, a.legacy_query, "legacy")
            migrated = load(a.migrated, a.migrated_db, a.migrated_query, "migrated")
        except (OSError, ValueError, RuntimeError) as e:
            p.error(str(e))
        keys = [k.strip() for k in a.keys.split(",") if k.strip()] if a.keys else None
    split = lambda text: [x.strip() for x in text.split(",") if x.strip()] if text else []
    measures = [m.strip() for m in a.measures.split(",")] if a.measures else None

    try:
        rules = load_rules(a.rules) if a.rules else None
    except (OSError, ValueError) as e:
        p.error(str(e))
    try:
        rename = parse_rename(a.rename)
        if a.group_by or a.grain:
            result = compare_aggregated(legacy, migrated, split(a.group_by), measures, a.date_col, a.grain,
                                        abs_tol=a.tolerance, rel_tol=a.rel_tol, rename=rename, rules=rules)
        else:
            if not keys:
                keys = suggest_keys(legacy, migrated)
                if not keys:
                    p.error("no unique key found - give --keys, or --group-by to compare totals")
                print(f"[keys detected] {', '.join(keys)}", file=sys.stderr)
            result = compare_reports(legacy, migrated, keys, measures, abs_tol=a.tolerance, rel_tol=a.rel_tol,
                                     rename=rename, rules=rules)
    except ValueError as e:
        p.error(str(e))
    findings = build_findings(result)
    narrative = None
    if a.ai:
        narrative, err = ai_explanation(result, findings)
        if err:
            print(f"[AI review skipped] {err}", file=sys.stderr)

    report = to_markdown(result, findings, narrative)
    print(report)
    if a.out:
        a.out.write_text(report, encoding="utf-8")
    if a.html:
        a.html.write_text(to_html(result, findings, narrative), encoding="utf-8")
    if a.issues_csv:
        issues_with_suggestions(result).to_csv(a.issues_csv, index=False)
    return 0 if result.passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
