"""Command line: python -m validator.cli --sample   or   --legacy a.csv --migrated b.csv --keys k1,k2"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import pandas as pd

from .compare import compare_reports
from .explain import ai_explanation, build_findings, to_markdown
from .sample_data import KEYS, make_reports


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Validate a migrated report against its legacy version.")
    p.add_argument("--sample", action="store_true", help="use the built-in sample reports")
    p.add_argument("--legacy", type=Path, help="legacy report CSV")
    p.add_argument("--migrated", type=Path, help="migrated report CSV")
    p.add_argument("--keys", help="comma-separated key columns, e.g. month,region,product")
    p.add_argument("--measures", help="comma-separated numeric columns (default: all shared numeric columns)")
    p.add_argument("--tolerance", type=float, default=0.01, help="absolute tolerance for numbers (default 0.01)")
    p.add_argument("--ai", action="store_true", help="add an AI root-cause review from Claude")
    p.add_argument("--out", type=Path, help="write the Markdown report here")
    p.add_argument("--issues-csv", type=Path, help="write the non-matching rows here")
    a = p.parse_args(argv)

    if a.sample:
        legacy, migrated = make_reports()
        keys = KEYS
    else:
        if not (a.legacy and a.migrated and a.keys):
            p.error("give --sample, or all of --legacy, --migrated and --keys")
        legacy, migrated = pd.read_csv(a.legacy), pd.read_csv(a.migrated)
        keys = [k.strip() for k in a.keys.split(",")]
    measures = [m.strip() for m in a.measures.split(",")] if a.measures else None

    result = compare_reports(legacy, migrated, keys, measures, abs_tol=a.tolerance)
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
    if a.issues_csv:
        result.issues().to_csv(a.issues_csv, index=False)
    return 0 if result.passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
