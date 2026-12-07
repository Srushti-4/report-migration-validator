# Databricks notebook source
# MAGIC %md
# MAGIC # Set up the sample tables (run once)
# MAGIC Creates everything the `report_validation` job needs, from the sample reports in this repo:
# MAGIC - `legacy_sales_report` and `migrated_sales_report` - the migrated one has four planted defects;
# MAGIC - `migrated_sales_report_secure` - a copy with a real **Unity Catalog row filter** on `region`
# MAGIC   (groups `north_manager`, `south_manager`, `finance`);
# MAGIC - `entitlement_rules` - who should see what;
# MAGIC - optionally, **simulated** captures in `entitlement_captures`, so the entitlement check has something
# MAGIC   to compare before you set up a service principal per group. They are labelled
# MAGIC   `captured_by = 'simulated (setup notebook)'` and include two planted defects. Real captures come from
# MAGIC   `capture_role_view`, run as each group.

# COMMAND ----------

import math
import os

import pandas as pd
from pyspark.sql import functions as F

dbutils.widgets.text("catalog", "workspace")   # Free Edition's catalog; usually "main" elsewhere
dbutils.widgets.text("schema", "default")
dbutils.widgets.text("sample_dir", "../sample_data")
dbutils.widgets.text("apply_row_filter", "true")
dbutils.widgets.text("simulated_captures", "true")

catalog, schema = dbutils.widgets.get("catalog").strip(), dbutils.widgets.get("schema").strip()
sample_dir = dbutils.widgets.get("sample_dir")
apply_row_filter = dbutils.widgets.get("apply_row_filter").strip().lower() == "true"
simulated = dbutils.widgets.get("simulated_captures").strip().lower() == "true"
name = (lambda t: f"{catalog}.{schema}.{t}") if catalog else (lambda t: t)
KEYS = ["month", "region", "product"]

# COMMAND ----------


def save(pdf, table):
    """pandas -> Delta table, blanks as NULL."""
    rows = [{k: (None if isinstance(v, float) and math.isnan(v) else v) for k, v in r.items()}
            for r in pdf.to_dict("records")]
    spark.createDataFrame(rows).select(*pdf.columns).write.mode("overwrite").option(
        "overwriteSchema", True).saveAsTable(table)
    print(f"{table}: {len(pdf)} rows")


legacy = pd.read_csv(os.path.join(sample_dir, "legacy_sales_report.csv"))
migrated = pd.read_csv(os.path.join(sample_dir, "migrated_sales_report.csv"))
save(legacy, name("legacy_sales_report"))
save(migrated, name("migrated_sales_report"))
save(pd.DataFrame([
    {"role": "north_manager", "column": "region", "allowed_value": "North"},
    {"role": "south_manager", "column": "region", "allowed_value": "South"},
    {"role": "finance", "column": "region", "allowed_value": "*"},
]), name("entitlement_rules"))

# COMMAND ----------

# A copy of the migrated report with a real Unity Catalog row filter: each group sees only its region.
if apply_row_filter:
    fn, secure = name("sample_region_filter"), name("migrated_sales_report_secure")
    spark.sql(f"""CREATE OR REPLACE FUNCTION {fn}(region STRING)
                  RETURN (is_account_group_member('north_manager') AND region = 'North')
                      OR (is_account_group_member('south_manager') AND region = 'South')
                      OR is_account_group_member('finance')""")
    spark.sql(f"CREATE OR REPLACE TABLE {secure} AS SELECT * FROM {name('migrated_sales_report')}")
    spark.sql(f"ALTER TABLE {secure} SET ROW FILTER {fn} ON (region)")
    print(f"{secure}: row filter {fn} on region")

# COMMAND ----------

# Simulated captures (what each role "saw"), with two planted defects:
#   south_manager also sees East rows for 2025-01 (leak); finance is missing 2025-06 (over-restriction).
if simulated:
    full = spark.table(name("migrated_sales_report")).select(*KEYS)
    seen = {
        "north_manager": full.filter("region = 'North'"),
        "south_manager": full.filter("region = 'South' OR (region = 'East' AND month = '2025-01')"),
        "finance": full.filter("month <> '2025-06'"),
    }
    captures = None
    for role, df in seen.items():
        meta = [F.lit(role).alias("role"), F.lit("simulated (setup notebook)").alias("captured_by"),
                F.lit(f"simulated-{role}").alias("run_id"), F.current_timestamp().alias("captured_at")]
        rows = df.select(*[F.col(k).cast("string").alias(k) for k in KEYS], *meta, F.lit(False).alias("is_marker"))
        marker = spark.range(1).select(*[F.lit(None).cast("string").alias(k) for k in KEYS], *meta,
                                       F.lit(True).alias("is_marker"))
        part = rows.unionByName(marker)
        captures = part if captures is None else captures.unionByName(part)
    captures.write.mode("overwrite").option("overwriteSchema", True).saveAsTable(name("entitlement_captures"))
    print(f"{name('entitlement_captures')}: simulated captures for {', '.join(seen)}")

print("Setup done - now run the report_validation job.")
