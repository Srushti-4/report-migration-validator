# Databricks notebook source
# MAGIC %md
# MAGIC # Check Unity Catalog entitlements
# MAGIC Compares what each role **actually** saw (captured by `capture_role_view`, run as that role)
# MAGIC with what the access rules say it **should** see:
# MAGIC - **leaked rows** - returned to the role but not allowed: a security defect;
# MAGIC - **missing rows** - allowed but not returned: an over-restrictive row filter;
# MAGIC - **duplicate rows** - the same key returned twice (join fan-out in a secure view);
# MAGIC - **no capture** - a role in the rules was never tested, which must not look like a pass.
# MAGIC
# MAGIC Rules table: one row per allowed value, same format as the Python validator -
# MAGIC `role, column, allowed_value` (`*` = every value). Run as a job with `fail_job = true`
# MAGIC and the job fails whenever any role fails.

# COMMAND ----------

from pyspark.sql import functions as F
from pyspark.sql.types import DateType, NumericType, TimestampType

dbutils.widgets.text("full_table", "main.default.sales_report_unfiltered")  # every row, no row filter applied
dbutils.widgets.text("report_table", "")  # optional: the filtered table, to show which row filter is attached
dbutils.widgets.text("rules_table", "main.default.entitlement_rules")
dbutils.widgets.text("captures_table", "main.default.entitlement_captures")
dbutils.widgets.text("keys", "month,region,product")
dbutils.widgets.text("results_table", "main.default.entitlement_results")
dbutils.widgets.text("fail_job", "false")

full_table = dbutils.widgets.get("full_table")
report_table = dbutils.widgets.get("report_table").strip()
rules_table = dbutils.widgets.get("rules_table")
captures_table = dbutils.widgets.get("captures_table")
keys = [k.strip() for k in dbutils.widgets.get("keys").split(",") if k.strip()]
results_table = dbutils.widgets.get("results_table")
fail_job = dbutils.widgets.get("fail_job").strip().lower() == "true"

# COMMAND ----------

# MAGIC %md
# MAGIC ### Optional: which row filter is attached?

# COMMAND ----------

if report_table:
    try:
        quoted = ".".join(f"`{part}`" for part in report_table.split("."))
        info = {r["col_name"].strip(): r["data_type"] for r in spark.sql(f"DESCRIBE TABLE EXTENDED {quoted}").collect()
                if r["col_name"]}
        print(f"Row filter on {report_table}: {info.get('Row Filter', 'none found')}")
    except Exception as e:  # informational only - never fail the check because of it
        print(f"Could not read the row filter of {report_table}: {e}")

# COMMAND ----------


def key_text(df, k):
    """Canonical text for a key (same rules as the validation and capture notebooks)."""
    c, t = F.col(k), df.schema[k].dataType
    if isinstance(t, NumericType):
        return F.when(c == F.floor(c), c.cast("decimal(38,0)").cast("string")).otherwise(c.cast("string"))
    if isinstance(t, TimestampType):
        return F.when(F.date_trunc("day", c) == c, F.to_date(c).cast("string")).otherwise(c.cast("string"))
    if isinstance(t, DateType):
        return c.cast("string")
    return F.trim(c.cast("string"))


ALL = "*"
full = spark.table(full_table)
rule_rows = spark.table(rules_table).select(
    F.trim(F.col("role").cast("string")).alias("role"),
    F.trim(F.col("column").cast("string")).alias("column"),
    F.trim(F.col("allowed_value").cast("string")).alias("allowed_value"),
).collect()
rules = {}
for r in rule_rows:
    rules.setdefault(r["role"], {}).setdefault(r["column"], set()).add(r["allowed_value"])
assert rules, f"{rules_table} has no rules"
unknown_cols = sorted({c for rule in rules.values() for c in rule} - set(full.columns))
assert not unknown_cols, f"Rule column(s) {unknown_cols} are not in {full_table}"

# Normalise the key and rule columns once; the rest of the table is not needed.
needed = list(dict.fromkeys(keys + [c for rule in rules.values() for c in rule]))
full = full.select(*[key_text(full, c).alias(c) for c in needed]).cache()

captures = spark.table(captures_table)
latest = captures.groupBy("role").agg(F.max_by("run_id", "captured_at").alias("run_id"),
                                      F.max("captured_at").alias("captured_at"))
runs = {r["role"]: r for r in latest.join(captures.filter("is_marker").select("role", "run_id", "captured_by"),
                                          ["role", "run_id"]).collect()}
latest_rows = captures.filter(~F.col("is_marker")).join(latest.select("role", "run_id"), ["role", "run_id"])

# COMMAND ----------

summary, details = [], []
for role in sorted(set(rules) | set(runs)):
    rule = rules.get(role)
    rule_text = ("no rule defined" if rule is None else
                 "; ".join(f"{c} = {'all' if ALL in v else ', '.join(sorted(v))}" for c, v in sorted(rule.items())))
    run = runs.get(role)
    base = {"role": role, "access_rule": rule_text,
            "captured_by": run["captured_by"] if run else None,
            "captured_at": run["captured_at"] if run else None}
    if rule is None or run is None:
        summary.append({**base, "expected_rows": None, "returned_rows": None, "leaked_rows": None,
                        "missing_rows": None, "duplicate_rows": None,
                        "result": "FAIL - no rule defined" if rule is None else "FAIL - role not captured"})
        continue

    allowed = full
    for col, values in rule.items():
        if ALL not in values:
            allowed = allowed.filter(F.col(col).isin(sorted(values)))
    expected = allowed.select(*keys).distinct()
    got_all = latest_rows.filter(F.col("role") == role).select(*keys)
    got = got_all.distinct()
    leaked = got.join(expected, keys, "left_anti")
    missing = expected.join(got, keys, "left_anti")
    dupes = got_all.groupBy(*keys).count().filter("count > 1").count()
    n_leaked, n_missing = leaked.count(), missing.count()
    summary.append({**base, "expected_rows": expected.count(), "returned_rows": got.count(),
                    "leaked_rows": n_leaked, "missing_rows": n_missing, "duplicate_rows": dupes,
                    "result": "PASS" if n_leaked == n_missing == dupes == 0 else "FAIL"})
    for issue, df in (("leaked", leaked), ("missing", missing)):
        if df.take(1):
            details.append(df.withColumn("issue", F.lit(issue)).withColumn("role", F.lit(role)))

summary_df = spark.createDataFrame(summary, schema=(
    "role string, access_rule string, expected_rows long, returned_rows long, leaked_rows long, "
    "missing_rows long, duplicate_rows long, result string, captured_by string, captured_at timestamp"
)).withColumn("checked_at", F.current_timestamp())
summary_df.write.mode("overwrite").option("overwriteSchema", True).saveAsTable(results_table)
display(summary_df)

# COMMAND ----------

# MAGIC %md
# MAGIC ### Rows to review
# MAGIC **Leaked**: the row filter lets this role see rows outside its rule - check the filter function's
# MAGIC conditions and group names. **Missing**: the filter is too strict - check `is_account_group_member`
# MAGIC group names, the mapping table behind the filter, and NULL handling in the filtered column.

# COMMAND ----------

if details:
    issues = details[0]
    for d in details[1:]:
        issues = issues.unionByName(d)
    display(issues.select("role", "issue", *keys).orderBy("role", "issue", *keys))

failed = [s["role"] for s in summary if s["result"] != "PASS"]
passed = not failed
print("PASS - every role sees exactly its allowed rows" if passed else f"FAIL - role(s): {', '.join(failed)}")

# COMMAND ----------

if fail_job and not passed:
    raise Exception(f"Entitlement check failed for role(s): {', '.join(failed)} - see {results_table}")
