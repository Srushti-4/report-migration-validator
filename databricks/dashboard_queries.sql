-- Queries for a Databricks SQL / AI/BI dashboard over the tables the bundle's job writes.
-- Replace main.default with your catalog and schema.

-- 1. Pass rate over time (line chart: run_date vs pass_rate_pct)
SELECT date_trunc('DAY', validated_at)                                   AS run_date,
       count(*)                                                          AS reports_validated,
       count_if(verdict = 'PASS')                                        AS reports_passing,
       round(100 * count_if(verdict = 'PASS') / count(*), 1)             AS pass_rate_pct
FROM main.default.report_validation_runs
GROUP BY 1
ORDER BY 1;

-- 2. Latest result per report (table)
SELECT migrated_table, verdict, match_rate_pct, mismatched, missing_in_migrated, extra_in_migrated,
       columns_missing, validated_at
FROM main.default.report_validation_runs
QUALIFY row_number() OVER (PARTITION BY migrated_table ORDER BY validated_at DESC) = 1
ORDER BY verdict, match_rate_pct;

-- 3. Match rate trend per report (line chart, one series per report)
SELECT validated_at, migrated_table, match_rate_pct
FROM main.default.report_validation_runs
ORDER BY validated_at;

-- 4. Entitlements: latest check per role (table)
SELECT role, access_rule, result, expected_rows, returned_rows, leaked_rows, missing_rows,
       duplicate_rows, captured_by, captured_at
FROM main.default.entitlement_results
ORDER BY result DESC, role;

-- 5. Where problems cluster in the latest comparison (bar chart)
SELECT status, region, count(*) AS rows
FROM main.default.report_validation_results
WHERE status <> 'match'
GROUP BY ALL
ORDER BY rows DESC;
