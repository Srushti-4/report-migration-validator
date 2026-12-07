# AI Report Migration Validator

[![tests](https://github.com/Srushti-4/report-migration-validator/actions/workflows/tests.yml/badge.svg)](https://github.com/Srushti-4/report-migration-validator/actions/workflows/tests.yml)
[![coverage](https://img.shields.io/badge/coverage-%E2%89%A585%25%20enforced-brightgreen)](pyproject.toml)
[![ruff](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/ruff/main/assets/badge/v2.json)](https://github.com/astral-sh/ruff)

**[Try the live demo](https://srushtimohire.com/projects/report-migration-validator/)** - runs in your browser, no install ·
**[See a sample report](https://srushtimohire.com/projects/report-migration-validator/sample-report/)** - the batch summary and HTML reports for the sample data.

Validate that a report rebuilt on a new platform (for example, migrated to **Databricks**) still produces the same numbers as the legacy report — and get a plain-English explanation of anything that changed.

Built from real report-migration testing work: instead of eyeballing two spreadsheets, the validator checks **every key**, groups the differences into findings, and uses **Claude** to suggest likely root causes and the next checks to run.

[![HTML report for the sample data: FAIL verdict, match rate, a broken data-quality rule, and findings with likely causes](docs/html-report.png)](https://srushtimohire.com/projects/report-migration-validator/sample-report/monthly-sales-row-by-row/)

*The HTML report for the sample data - it finds all four planted defects plus a leaked test product. Click for the full report.*

## What it finds

| Check | Example finding |
|---|---|
| Missing rows | *5 rows missing, concentrated in region = West, month = 2025-06 — check filters or date cut-offs* |
| Extra rows | *2 unexpected rows, all product = F — test data leaked in?* |
| Measure drift | *revenue is consistently 18.0% higher (x1.18) in region = East — looks like tax/FX logic* |
| Rounding / offsets | *all differences below 1 — rounding or precision change* |
| Text drift | *owner differs only in case/whitespace — formatting, not data* |
| Time-zone shift | *'order_time' shifted by +5h30m - 40 missing rows reappear as extra rows: UTC vs local time* |
| Precision loss | *'price' lost precision: 4 -> 2 decimal places - check DECIMAL(p,s), CAST or ROUND* · *decimals dropped - cast to INT* |
| Overflow | *'amount' hits the INT limit (2,147,483,647) - use BIGINT or DECIMAL* |
| Totals | *Total cost changed -5.42%* |
| Dropped columns | *discount is missing in the migrated report* - fails the run unless mapped with a rename |

**Beyond row-by-row checks**

| Feature | What it does |
|---|---|
| Batch runs | Validate a whole migration - dozens of report pairs from one config file - and get one pass/fail summary page |
| Key detection | Finds the smallest set of columns that identifies one row, so you don't have to guess the keys |
| Column profiling | Compares blanks, distinct values and min/max per column: catches blank columns, new values like `'TEST'`, shifted date ranges and type changes |
| Totals per group | Compares sums per group (e.g. region x month) when the reports are built at different levels of detail, such as daily vs monthly |
| HTML report | A self-contained, shareable report - findings, profile, checklist and rows to review with suggestions |
| Data-quality rules | Checks the migrated report must pass on its own - `revenue >= 0`, `region` never blank, `product` in a known list, unique ids, regex patterns |
| Legacy databases | Read the legacy (or migrated) report straight from SQL Server, Oracle, Postgres, SQLite... with a SQL query |
| Run history | Every batch run is recorded; the summary page shows the trend - *14 of 20 reports passing, up from 9 last run* |
| Large files | Vectorised engine and Parquet support - 1 million rows compared in about 4 seconds on a laptop |

**Entitlement testing** (row-level access): run the report as each role and confirm every role sees exactly its allowed rows.

| Check | Example finding |
|---|---|
| Leaked rows | *south_manager sees 5 East rows - row filter defect* |
| Missing rows | *finance is missing all 20 rows for 2025-06 - over-restrictive filter* |

Every problem comes with **suggestions**: each flagged row gets a likely cause worked out from its values
(e.g. *revenue: +18.0% - check tax, FX, discount*, *owner: case/whitespace only*, *x100 - percent vs fraction*),
and the report adds a "What to check" checklist for each problem type - data mismatch, missing in migrated,
extra in migrated.

Every key gets a status: `match`, `mismatch`, `missing_in_migrated` or `extra_in_migrated`. Numbers are compared with an absolute tolerance, a percentage tolerance, or both (a value matches when it is within the larger of the two). Key type changes (`2025` vs `"2025"`) are not reported as false mismatches.

## How it works

```
legacy report ─┐                          ┌─> status per key + per-column diffs
               ├─> full outer join on keys ┼─> rule-based findings (clusters, multipliers, rounding, formatting)
migrated report┘    + tolerance checks     └─> Claude review: verdict, likely root causes, next checks
```

- `validator/compare.py` — comparison engine (pandas)
- `validator/explain.py` — rule-based findings, Markdown report, optional Claude review (`claude-opus-5-5`)
- `validator/sources.py` — load CSV, Parquet, Excel (any sheet), a SQL database query, or a Databricks table
- `validator/entitlements.py` — row-level access tests per role
- `app.py` — Streamlit web app: comparison + entitlement tabs, issue charts, downloads
- `validator/cli.py` — command line, exits 1 on FAIL so it can gate a CI/CD job
- `validator/batch.py` — validate many report pairs from a TOML config; writes `index.html` + one report per pair
- `validator/keys.py` — key detection · `validator/profile.py` — column profiling
- `validator/html_report.py` — self-contained HTML report
- `validator/rules.py` — data-quality rules · `validator/entry.py` — the `rmv` command
- `validator/drift.py` — time-zone shift, precision loss and overflow detection
- `databricks/validate_report_migration.py` — PySpark notebook for full-size tables, writes a Delta results table and a run-history table
- `databricks/capture_role_view.py` + `check_uc_entitlements.py` — test real Unity Catalog row filters, role by role
- `databricks.yml` — Databricks Asset Bundle: deploys the notebooks as a scheduled Job (`databricks bundle deploy`)
- `tests/` — pytest suite, run on every push by GitHub Actions (`.github/workflows/tests.yml`)

## Install

```bash
pip install "git+https://github.com/Srushti-4/report-migration-validator.git"
# extras: [sql] legacy databases · [parquet] Parquet files · [databricks] Databricks tables
pip install "report-migration-validator[sql,parquet] @ git+https://github.com/Srushti-4/report-migration-validator.git"

rmv --legacy legacy.csv --migrated migrated.csv --html report.html    # compare two reports
rmv batch reports.toml --out-dir results --history history.csv         # validate a whole migration
rmv --version
```

## Run it from a clone

```bash
python -m venv .venv
.venv\Scripts\activate          # macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt   # app + CLI
# optional: pip install -r requirements-databricks.txt  (read Databricks tables)
#           pip install -r requirements-dev.txt         (run the tests)

streamlit run app.py             # web app at http://localhost:8501
python -m validator --sample     # command line, sample data (same as: rmv --sample)
python -m pytest --cov            # tests + coverage (needs requirements-dev.txt)
ruff check .                     # lint
```

Your own reports:

```bash
python -m validator.cli --legacy legacy.csv --migrated migrated.csv --keys month,region,product --out report.md
```

| Option | Meaning |
|---|---|
| `--legacy`, `--migrated` | CSV or Excel files (`.csv`, `.xlsx`, `.xlsm`, `.xls`) |
| `--sheet` | Excel sheet name or index (default: first sheet) |
| `--keys` | Comma-separated columns that identify one row |
| `--measures` | Numeric columns to compare (default: all shared numeric columns) |
| `--tolerance` | Absolute tolerance for numbers (default `0.01`) |
| `--rel-tol` | Relative tolerance, e.g. `0.001` = within 0.1% of the legacy value |
| `--keys` (optional) | Leave out to detect the keys automatically |
| `--group-by`, `--date-col`, `--grain` | Compare totals per group instead of rows, e.g. `--group-by region --date-col day --grain month` |
| `--html` | Write a self-contained HTML report |
| `--rename` | Columns renamed in the migration, `legacy=migrated`, e.g. `revenue=net_revenue` |
| `--ai` | Add a Claude root-cause review |
| `--out`, `--issues-csv` | Write the Markdown report / the non-matching rows |

The command exits with code `1` on FAIL, so it can gate a CI/CD pipeline.

```bash
python -m validator.cli --legacy legacy.xlsx --sheet Sales --migrated migrated.csv --keys month,region --rel-tol 0.001
```

### Validate a whole migration (batch)

List every report pair in a TOML file - see [`sample_data/reports.toml`](sample_data/reports.toml):

```toml
[[report]]
name = "Monthly sales"
legacy = "legacy_sales.csv"            # or legacy_table = "catalog.schema.table"
migrated = "migrated_sales.xlsx"
keys = ["month", "region", "product"]  # optional - detected when left out
rename = { revenue = "net_revenue" }   # optional

[[report]]
name = "Sales by region (daily vs monthly)"
legacy = "daily_sales.csv"
migrated = "monthly_sales.csv"
group_by = ["region"]
date_col = "day"
grain = "month"
```

```bash
python -m validator.batch sample_data/reports.toml --out-dir results
```

It prints a pass/fail table, writes `results/index.html` (a summary page linking one HTML report per pair) and `summary.csv`, and exits 1 if any report fails - one bad file is reported as ERROR without stopping the run.

![Batch summary: four reports, one PASS and three FAIL, with match rates and keys](docs/batch-summary.png)

### Data-quality rules

Row matching proves the new report equals the old one - including the old report's own mistakes.
Rules check the migrated report on its own; a broken rule fails the run, and the report shows whether
the problem is new or was already in the legacy report.

```toml
# rules.toml  (or inline in a batch config:  rules = [ { column = "revenue", min = 0 } ])
[[rule]]
column = "revenue"
min = 0

[[rule]]
column = "product"
allowed = ["A", "B", "C", "D", "E"]

[[rule]]
column = "order_id"
unique = true
```

Checks: `not_null`, `unique`, `min`, `max`, `allowed`, `pattern` (regex). Use `--rules rules.toml` on the
command line, or the *Data-quality rules* table in the app's sidebar.

### Read the legacy report from a database

```bash
pip install -r requirements-sql.txt        # SQLAlchemy + your driver (pyodbc, oracledb, psycopg...)
set LEGACY_DB_PASSWORD=...
rmv --legacy-db "mssql+pyodbc://reader:${LEGACY_DB_PASSWORD}@sqlhost/sales?driver=ODBC+Driver+18+for+SQL+Server" \
    --legacy-query "SELECT month, region, product, revenue FROM dbo.monthly_sales" \
    --migrated migrated.csv
```

`${VAR}` is read from the environment, so passwords stay out of commands and config files, and passwords
are masked in error messages. `sqlite:///file.db` works without extra packages. Use a read-only account -
the query runs as written. Batch configs take `legacy_db` / `legacy_query` (and `migrated_db` / `migrated_query`);
the app has a *SQL database* source.

### Run history

```bash
rmv batch reports.toml --out-dir results --history history.csv
```

Each run is appended to `history.csv`; `results/index.html` then shows a *Migration progress* chart for the
last 12 runs and, for every report, whether it changed since the last run.

### Large files

The comparison engine is vectorised (key normalisation, mismatch labelling and profiling work on whole
columns): 1,000,000 rows compare in about 3.7 s, down from 9.6 s, on a laptop. For bigger extracts, save
them as Parquet (`pip install pyarrow`) - it loads much faster than CSV and keeps column types - or run the
Databricks notebook, which compares full-size tables in Spark.

### Deploy the app (Streamlit Community Cloud)

1. Go to [share.streamlit.io](https://share.streamlit.io), sign in with GitHub, click **Create app**.
2. Pick this repository, branch `main`, main file `app.py`, Python 3.12 - then **Deploy**.
3. Optional: under **Settings → Secrets** add `ANTHROPIC_API_KEY = "sk-ant-..."` for the Claude review
   (top-level secrets are exposed as environment variables, which the app reads).

`.streamlit/config.toml` raises the upload limit to 500 MB; `requirements.txt` holds only what the app needs.

### Read straight from Databricks

Install the connector first: `pip install -r requirements-databricks.txt`. In the app choose **Databricks tables**, or set these and they are prefilled:

```bash
set DATABRICKS_SERVER_HOSTNAME=adb-1234567890.12.azuredatabricks.net
set DATABRICKS_HTTP_PATH=/sql/1.0/warehouses/abc123
set DATABRICKS_TOKEN=dapi...
```

The warehouse's *Connection details* tab shows the hostname and HTTP path; create a token under *User settings -> Developer*. Table names are validated, so they can't carry SQL.

### AI review (optional)

Set an Anthropic API key to enable the Claude review; without one, all rule-based findings still work.

```bash
set ANTHROPIC_API_KEY=sk-ant-...     # macOS/Linux: export ANTHROPIC_API_KEY=...
python -m validator.cli --sample --ai
```

Only the summary, findings and up to 15 sample mismatch rows are sent to the API — never the full reports.

### On Databricks

Import `databricks/validate_report_migration.py` as a notebook (works on Databricks Free Edition), set the widgets to your legacy and migrated tables, and *Run all*. It has the same checks as the app - including time-zone shift, precision-loss and overflow findings: absolute and % tolerance (`rel_tolerance_pct`), column renames (`renames`, e.g. `revenue=net_revenue`), a FAIL on dropped columns, and a `suggestion` for every problem row. Results land in a Delta table you can query or chart in Databricks SQL, and every run appends a row to a run-history table (`runs_table`) for a pass-rate dashboard ([`databricks/dashboard_queries.sql`](databricks/dashboard_queries.sql)). With `fail_job = true` a FAIL verdict fails the run.

### Unity Catalog entitlements

Unity Catalog applies a table's **row filter** for whoever runs the query, so an entitlement can only really be tested by querying *as that role*:

1. **Capture** - run `databricks/capture_role_view.py` once per role, as an identity (ideally a service principal) in that group only. It confirms the group membership with `is_account_group_member` and records the keys of every row the role can see.
2. **Check** - `databricks/check_uc_entitlements.py` compares each role's latest capture with the rules table (`role, column, allowed_value`, `*` = all - the same format as the app) and reports **leaked**, **missing** and **duplicate** rows per role. A role in the rules that was never captured fails, so a forgotten role can't look like a pass.

### Deploy as a Databricks Job (Asset Bundle)

**Step-by-step on Databricks Free Edition: [docs/databricks-free-edition.md](docs/databricks-free-edition.md)** - deploy, create the sample tables (`setup_sample_tables` job), run, and query the results.

```bash
databricks bundle validate
databricks bundle deploy                  # dev: job prefixed with your name, schedule paused (-t free on Free Edition)
databricks bundle run setup_sample_tables # once: sample tables, a row-filtered copy, rules
databricks bundle run report_validation   # compare reports + check entitlements; any FAIL fails the run
databricks bundle deploy -t prod
```

[`databricks.yml`](databricks.yml) defines the job on serverless compute (Free Edition works), with the catalog, schema and keys as variables, and a template for the per-role capture jobs (`run_as` a service principal). The manual [`databricks deploy`](.github/workflows/databricks-deploy.yml) workflow deploys and runs it from GitHub Actions using `DATABRICKS_HOST` / `DATABRICKS_TOKEN` secrets.

## Sample data

`validator/sample_data.py` builds a "Monthly Sales by Region & Product" report (120 rows) and a migrated copy with four planted defects. The validator finds all four — see [`sample_data/validation_report.md`](sample_data/validation_report.md).

## Changes

See [CHANGELOG.md](CHANGELOG.md) and the [releases](https://github.com/Srushti-4/report-migration-validator/releases).

## Tech

Python · pandas · PySpark · Databricks SQL · Delta Lake · Unity Catalog · Databricks Asset Bundles · Streamlit · Claude API · pytest · GitHub Actions
