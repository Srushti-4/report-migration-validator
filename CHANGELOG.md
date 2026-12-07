# Changelog

All notable changes to the AI Report Migration Validator.

## [1.3.0] - 2026-12-07

### Added
- **Time-zone, precision and overflow rules in the Spark notebook** - the same findings as the Python
  engine, on full-size tables; CI checks both engines report the same findings.
- **Databricks Free Edition guide** (`docs/databricks-free-edition.md`), a `free` bundle target (catalog
  `workspace`) and a `setup_sample_tables` job that creates the sample tables, a copy with a real Unity
  Catalog row filter, the rules and labelled simulated captures - so the job runs out of the box.
- `fail_job` bundle variable.

## [1.2.0] - 2026-12-07

### Added
- **Unity Catalog entitlement testing** - `capture_role_view` runs as each role (a service principal per
  group, membership checked with `is_account_group_member`) and records what the row filter lets it see;
  `check_uc_entitlements` compares every role's latest capture with the access rules and reports leaked,
  missing and duplicate rows. A role that was never captured fails.
- **Databricks Asset Bundle** (`databricks.yml`) - deploys the notebooks as a scheduled Databricks Job on
  serverless compute; a manual GitHub Actions workflow deploys and runs it.
- **Run history and job gate** in the Spark notebook - every run appends to a run-history table (pass-rate
  dashboard queries in `databricks/dashboard_queries.sql`); `fail_job = true` fails the run on FAIL.
- **Time-zone shift detection** - missing rows that reappear as extra rows with a date/time key shifted by a
  time-zone offset or one day are reported as one shift, not as unrelated missing and extra rows.
- **Precision loss and overflow detection** - a measure that loses decimal places (DECIMAL scale, ROUND, a
  cast to INT truncating) or hits the INT/SMALLINT limit is called out, even when still within tolerance.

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
