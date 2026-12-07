# Run it on Databricks Free Edition (about 30 minutes)

This deploys the validator as Databricks Jobs with the Asset Bundle in [`databricks.yml`](../databricks.yml),
creates sample tables, and runs the comparison and the Unity Catalog entitlement check.

## 1. Get a workspace and the CLI

1. Sign up for **Databricks Free Edition** (free, no credit card) and open your workspace. Copy its URL,
   e.g. `https://dbc-1234abcd-5678.cloud.databricks.com`.
2. Install the Databricks CLI (version 0.218 or newer):
   - Windows: `winget install Databricks.DatabricksCLI`
   - macOS / Linux: `brew tap databricks/tap && brew install databricks`
3. Log in (opens the browser, no token to copy):
   ```bash
   databricks auth login --host https://<your-workspace-url>
   ```

## 2. Deploy

```bash
git clone https://github.com/Srushti-4/report-migration-validator.git
cd report-migration-validator
databricks bundle validate -t free     # checks databricks.yml against your workspace
databricks bundle deploy -t free       # uploads the notebooks and creates the jobs
```

The `free` target uses the catalog `workspace` (Free Edition's catalog). In development mode the jobs are
prefixed with `[dev your_name]` and their schedule is paused.

## 3. Create the sample tables (once)

```bash
databricks bundle run -t free setup_sample_tables
```

This creates, in `workspace.default`:

| Table | What it is |
|---|---|
| `legacy_sales_report` / `migrated_sales_report` | the sample reports - the migrated one has four planted defects |
| `migrated_sales_report_secure` | a copy with a real Unity Catalog **row filter** on `region` |
| `entitlement_rules` | which group should see which regions |
| `entitlement_captures` | **simulated** captures (two planted entitlement defects), labelled as simulated |

## 4. Run the validation job

```bash
databricks bundle run -t free report_validation
```

**The run is expected to FAIL** - that is the gate working: the sample migrated report has planted defects
(5 missing rows, an 18% revenue multiplier in East, rounding, leaked test product) and the simulated captures
have a leak (`south_manager` sees East rows) and an over-restriction (`finance` is missing June). Open the run
in **Jobs & Pipelines** to see each task's output: match rate, findings and rows to review.

To see a green run on the same data (results are still written, the job just doesn't fail):

```bash
databricks bundle deploy -t free --var fail_job=false
databricks bundle run -t free report_validation
```

## 5. Look at the results

In the **SQL editor**, run the queries in [`databricks/dashboard_queries.sql`](../databricks/dashboard_queries.sql)
(replace `main.default` with `workspace.default`). Run the job a few times and query 1 shows the pass-rate
trend. You can pin them to an AI/BI dashboard.

Good screenshots for a portfolio: the job run graph (two tasks), the entitlement results table, and the
pass-rate query.

## 6. Optional: real captures instead of simulated ones

Unity Catalog applies the row filter for whoever runs the query, so a real capture runs **as each group**:

1. Create the groups `north_manager`, `south_manager`, `finance` and one service principal in each
   (Settings → Identity and access) - if your workspace allows it.
2. Uncomment the `capture_north_manager` job in `databricks.yml`, set the service principal's application
   ID, and copy it for the other two groups.
3. `databricks bundle deploy -t free`, run the three capture jobs, then `report_validation` again.
   The captures now say which service principal saw what, and the simulated rows are ignored because only
   each role's latest capture counts.

## 7. Clean up

```bash
databricks bundle destroy -t free      # removes the jobs and uploaded files (tables stay)
```
