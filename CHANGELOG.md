# Changelog

All notable changes to the AI Report Migration Validator.

## [1.1.0] - 2026-12-04

### Added
- **Data-quality rules** - checks the migrated report must pass on its own (`not_null`, `unique`, `min`,
  `max`, `allowed`, `pattern`). A broken rule fails the run; the report shows whether the problem is new
  or was already in the legacy report. `--rules rules.toml`, `rules = [...]` in batch configs, and a rules
  table in the app.
- **Legacy databases as a source** - read either report with a SQL query from SQL Server, Oracle,
  Postgres, SQLite and more (`--legacy-db` / `--legacy-query`). `${VAR}` comes from the environment and
  passwords are masked in errors.
- **Run history** - `rmv batch ... --history history.csv` records every run; the summary page shows a
  *Migration progress* chart and what changed since the last run.
- **`rmv` command** - `pip install` the package and run `rmv`, `rmv compare` or `rmv batch`.
- **Parquet files** as input.
- **Streamlit Community Cloud** setup (`.streamlit/config.toml`, deploy steps in the README).
- **Spark test in CI** - the Databricks notebook runs on a local Spark session on every push and must agree
  with the pandas engine.

### Changed
- Vectorised comparison engine: 1,000,000 rows compare in about 3.7 s, down from 9.6 s.

## [1.0.0] - 2026-12-01

### Added
- Row-by-row comparison of a legacy and a migrated report (full outer join on the keys), with absolute and
  % tolerance, text checks and report totals.
- Rule-based findings: missing and extra rows and where they cluster, constant multipliers and offsets,
  sign flips, rounding and case/whitespace changes - plus an optional Claude review.
- A likely-cause suggestion for every problem row and a what-to-check list per issue type.
- Schema check: dropped columns fail the run; renamed columns can be mapped and still compared.
- Automatic key detection, column profiling, and totals-per-group comparison for reports at different
  levels of detail.
- Batch validation of a whole migration from one TOML config, with a self-contained HTML report per report.
- Entitlement tests: each role must see exactly the rows its access rule allows.
- Sources: CSV, Excel and Databricks tables (SQL warehouse); a PySpark notebook for full-size tables.
- Streamlit app, command-line tool, and GitHub Actions CI (Python 3.11 and 3.12, ruff, coverage >= 85%).

[1.1.0]: https://github.com/Srushti-4/report-migration-validator/compare/v1.0.0...v1.1.0
[1.0.0]: https://github.com/Srushti-4/report-migration-validator/releases/tag/v1.0.0
