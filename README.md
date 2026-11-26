# AI Report Migration Validator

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

Every key gets a status: `match`, `mismatch`, `missing_in_migrated` or `extra_in_migrated`. Numbers are compared with a configurable tolerance. Key type changes (`2025` vs `"2025"`) are not reported as false mismatches.

## How it works

```
legacy report ─┐                          ┌─> status per key + per-column diffs
               ├─> full outer join on keys ┼─> rule-based findings (clusters, multipliers, rounding, formatting)
migrated report┘    + tolerance checks     └─> Claude review: verdict, likely root causes, next checks
```

- `validator/compare.py` — comparison engine (pandas)
- `validator/explain.py` — rule-based findings, Markdown report, optional Claude review (`claude-opus-5-5`)
- `app.py` — Streamlit web app (sample data or upload your own CSVs)
- `validator/cli.py` — command line, exits 1 on FAIL so it can gate a CI/CD job
- `databricks/validate_report_migration.py` — PySpark notebook for full-size tables, writes a Delta results table
- `tests/` — pytest suite

## Run it

```bash
python -m venv .venv
.venv\Scripts\activate          # macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt

streamlit run app.py             # web app at http://localhost:8501
python -m validator.cli --sample # command line, sample data
python -m pytest -q              # tests
```

Your own reports:

```bash
python -m validator.cli --legacy legacy.csv --migrated migrated.csv --keys month,region,product --out report.md
```

### AI review (optional)

Set an Anthropic API key to enable the Claude review; without one, all rule-based findings still work.

```bash
set ANTHROPIC_API_KEY=sk-ant-...     # macOS/Linux: export ANTHROPIC_API_KEY=...
python -m validator.cli --sample --ai
```

Only the summary, findings and up to 15 sample mismatch rows are sent to the API — never the full reports.

### On Databricks

Import `databricks/validate_report_migration.py` as a notebook (works on Databricks Free Edition), set the widgets to your legacy and migrated tables, and *Run all*. Results land in a Delta table you can query or chart in Databricks SQL.

## Sample data

`validator/sample_data.py` builds a "Monthly Sales by Region & Product" report (120 rows) and a migrated copy with four planted defects. The validator finds all four — see [`sample_data/validation_report.md`](sample_data/validation_report.md).

## Tech

Python · pandas · PySpark · Databricks · Delta Lake · Streamlit · Claude API · pytest
