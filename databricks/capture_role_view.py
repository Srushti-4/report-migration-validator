# Databricks notebook source
# MAGIC %md
# MAGIC # Capture what one role sees (Unity Catalog row filters)
# MAGIC Unity Catalog applies a table's **row filter** for whoever runs the query, so the only real
# MAGIC test of an entitlement is to query the table *as that role*. Run this notebook once per role,
# MAGIC as an identity (ideally a service principal) that belongs to **that group only** - for example
# MAGIC a job per role with `run_as` set (see `databricks.yml`).
# MAGIC
# MAGIC It records the keys of every row the role can see in a captures table. The
# MAGIC `check_uc_entitlements` notebook then compares each role's capture with the access rules.

# COMMAND ----------

import uuid

from pyspark.sql import functions as F
from pyspark.sql.types import DateType, NumericType, TimestampType

dbutils.widgets.text("report_table", "main.default.sales_report")      # the table/view with the row filter
dbutils.widgets.text("role", "north_manager")                           # account group being tested
dbutils.widgets.text("keys", "month,region,product")
dbutils.widgets.text("captures_table", "main.default.entitlement_captures")
dbutils.widgets.text("check_identity", "true")  # confirm the runner belongs to `role` (needs Unity Catalog)

report_table = dbutils.widgets.get("report_table")
role = dbutils.widgets.get("role").strip()
keys = [k.strip() for k in dbutils.widgets.get("keys").split(",") if k.strip()]
captures_table = dbutils.widgets.get("captures_table")
check_identity = dbutils.widgets.get("check_identity").strip().lower() == "true"
assert role and keys, "Set the 'role' and 'keys' widgets."

# COMMAND ----------

runner = spark.sql("SELECT current_user() AS u").first()["u"]
if check_identity:
    member = spark.sql("SELECT is_account_group_member(:g) AS m", args={"g": role}).first()["m"]
    assert member, (f"{runner} is not a member of '{role}': the capture would test the wrong access. "
                    "Run this notebook as an identity in that group (job run_as).")
print(f"Capturing {report_table} as {runner} for role '{role}'")

# COMMAND ----------


def key_text(df, k):
    """Canonical text for a key (same rules as the validation notebook), so captures and rules compare cleanly."""
    c, t = F.col(k), df.schema[k].dataType
    if isinstance(t, NumericType):
        return F.when(c == F.floor(c), c.cast("decimal(38,0)").cast("string")).otherwise(c.cast("string"))
    if isinstance(t, TimestampType):
        return F.when(F.date_trunc("day", c) == c, F.to_date(c).cast("string")).otherwise(c.cast("string"))
    if isinstance(t, DateType):
        return c.cast("string")
    return F.trim(c.cast("string"))


visible = spark.table(report_table)
missing_keys = [k for k in keys if k not in visible.columns]
assert not missing_keys, f"Key column(s) {missing_keys} not in {report_table}"

run_id = str(uuid.uuid4())
meta = [F.lit(role).alias("role"), F.lit(runner).alias("captured_by"), F.lit(run_id).alias("run_id"),
        F.current_timestamp().alias("captured_at")]
rows = visible.select(*[key_text(visible, k).alias(k) for k in keys], *meta, F.lit(False).alias("is_marker"))
# One marker row per run, so a role that legitimately sees nothing still counts as captured.
marker = spark.range(1).select(*[F.lit(None).cast("string").alias(k) for k in keys], *meta,
                               F.lit(True).alias("is_marker"))
rows.unionByName(marker).write.mode("append").saveAsTable(captures_table)

captured = spark.table(captures_table).filter((F.col("run_id") == run_id) & ~F.col("is_marker")).count()
print(f"Role '{role}' sees {captured} row(s) - saved to {captures_table} (run {run_id})")
