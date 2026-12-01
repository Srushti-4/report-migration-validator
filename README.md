# AI Report Migration Validator

[![tests](https://github.com/Srushti-4/report-migration-validator/actions/workflows/tests.yml/badge.svg)](https://github.com/Srushti-4/report-migration-validator/actions/workflows/tests.yml)
[![coverage](https://img.shields.io/badge/coverage-%E2%89%A585%25%20enforced-brightgreen)](pyproject.toml)
[![ruff](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/ruff/main/assets/badge/v2.json)](https://github.com/astral-sh/ruff)

**[Try the live demo](https://srushtimohire.com/projects/report-migration-validator/)** - runs in your browser, no install.

Validate that a report rebuilt on a new platform (for example, migrated to **Databricks**) still produces the same numbers as the legacy report — and get a plain-English explanation of anything that changed.

Built from real report-migration testing work: instead of eyeballing two spreadsheets, the validator checks **every key**, groups the differences into findings, and uses **Claude** to suggest likely root causes and the next checks to run.

## What it finds

| Check | Example finding |
|---|---|
| Missing rows | *5 rows missing, concentrated in region = West, month = 2025-06 — check filters or date cut-offs* |
| Extra rows | *2 unexpected rows, all product = F — test data leaked in?* |
| Measure drift | *revenue is consistently 18.0% higher (x1.18) in region = East — looks like tax/FX logic* |
| Rounding / offsets | *all differences below 1 — rounding or precision change* |
| Text drift | *owner differs only in case/whitespace — formatting, not data* |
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
- `validator/sources.py` — load CSV, Excel (any sheet) or a Databricks table via a SQL warehouse
- `validator/entitlements.py` — row-level access tests per role
- `app.py` — Streamlit web app: comparison + entitlement tabs, issue charts, downloads
- `validator/cli.py` — command line, exits 1 on FAIL so it can gate a CI/CD job
- `validator/batch.py` — validate many report pairs from a TOML config; writes `index.html` + one report per pair
- `validator/keys.py` — key detection · `validator/profile.py` — column profiling
- `validator/html_report.py` — self-contained HTML report
- `databricks/validate_report_migration.py` — PySpark notebook for full-size tables, writes a Delta results table
- `tests/` — pytest suite, run on every push by GitHub Actions (`.github/workflows/tests.yml`)

## Run it

```bash
python -m venv .venv
.venv\Scripts\activate          # macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt   # app + CLI
# optional: pip install -r requirements-databricks.txt  (read Databricks tables)
#           pip install -r requirements-dev.txt         (run the tests)

streamlit run app.py             # web app at http://localhost:8501
python -m validator.cli --sample # command line, sample data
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

Import `databricks/validate_report_migration.py` as a notebook (works on Databricks Free Edition), set the widgets to your legacy and migrated tables, and *Run all*. It has the same checks as the app: absolute and % tolerance (`rel_tolerance_pct`), column renames (`renames`, e.g. `revenue=net_revenue`), a FAIL on dropped columns, and a `suggestion` for every problem row. Results land in a Delta table you can query or chart in Databricks SQL.

## Sample data

`validator/sample_data.py` builds a "Monthly Sales by Region & Product" report (120 rows) and a migrated copy with four planted defects. The validator finds all four — see [`sample_data/validation_report.md`](sample_data/validation_report.md).

## Tech

Python · pandas · PySpark · Databricks SQL · Delta Lake · Streamlit · Claude API · pytest · GitHub Actions
