# Databricks notebook source
# MAGIC %md
# MAGIC # Report Migration Validation (PySpark)
# MAGIC Compares a legacy report table with its migrated Databricks version at full scale:
# MAGIC a full outer join on the report keys, per-measure tolerance checks, text checks,
# MAGIC and a results table you can query or chart in Databricks SQL.
# MAGIC
# MAGIC **Set the widgets**, then *Run all*. Works on Databricks Free Edition.

# COMMAND ----------

dbutils.widgets.text("legacy_table", "main.default.legacy_sales_report")
dbutils.widgets.text("migrated_table", "main.default.migrated_sales_report")
dbutils.widgets.text("keys", "month,region,product")
dbutils.widgets.text("tolerance", "0.01")
dbutils.widgets.text("results_table", "main.default.report_validation_results")

legacy_table = dbutils.widgets.get("legacy_table")
migrated_table = dbutils.widgets.get("migrated_table")
keys = [k.strip() for k in dbutils.widgets.get("keys").split(",") if k.strip()]
tolerance = float(dbutils.widgets.get("tolerance"))
results_table = dbutils.widgets.get("results_table")

# COMMAND ----------

# MAGIC %md
# MAGIC ### Optional: load the sample reports
# MAGIC Upload `sample_data/legacy_sales_report.csv` and `migrated_sales_report.csv` to a volume
# MAGIC and run this cell once to create the two tables.

# COMMAND ----------

# sample_dir = "/Volumes/main/default/samples"
# for name, table in (("legacy_sales_report", legacy_table), ("migrated_sales_report", migrated_table)):
#     (spark.read.option("header", True).option("inferSchema", True)
#        .csv(f"{sample_dir}/{name}.csv").write.mode("overwrite").saveAsTable(table))

# COMMAND ----------

from pyspark.sql import functions as F
from pyspark.sql.types import NumericType

legacy = spark.table(legacy_table)
migrated = spark.table(migrated_table)

from pyspark.sql.types import DateType, TimestampType


def key_text(df, k):
    """Canonical text for a key, so 2025 / 2025.0 / "2025" and a midnight timestamp / date all match."""
    c, t = F.col(k), df.schema[k].dataType
    if isinstance(t, NumericType):
        return F.when(c == F.floor(c), c.cast("decimal(38,0)").cast("string")).otherwise(c.cast("string"))
    if isinstance(t, TimestampType):
        return F.when(F.date_trunc("day", c) == c, F.to_date(c).cast("string")).otherwise(c.cast("string"))
    if isinstance(t, DateType):
        return c.cast("string")
    return F.trim(c.cast("string"))


for k in keys:
    legacy = legacy.withColumn(k, key_text(legacy, k))
    migrated = migrated.withColumn(k, key_text(migrated, k))

for name, df in (("legacy", legacy), ("migrated", migrated)):
    dupes = df.groupBy(keys).count().filter("count > 1").count()
    assert dupes == 0, f"{name} report has {dupes} duplicate key(s) for {keys}"

common = [c for c in legacy.columns if c in migrated.columns and c not in keys]
numeric = {f.name for f in legacy.schema.fields if isinstance(f.dataType, NumericType)}
measures = [c for c in common if c in numeric]
attributes = [c for c in common if c not in numeric]
print(f"keys={keys}\nmeasures={measures}\nattributes={attributes}")

# COMMAND ----------

l = legacy.select(*keys, *[F.col(c).alias(f"{c}_legacy") for c in common], F.lit(True).alias("_in_legacy"))
m = migrated.select(*keys, *[F.col(c).alias(f"{c}_migrated") for c in common], F.lit(True).alias("_in_migrated"))
joined = l.join(m, on=keys, how="full_outer")

mismatch_flags = []
for c in measures:
    lc, mc = F.col(f"{c}_legacy").cast("double"), F.col(f"{c}_migrated").cast("double")
    joined = joined.withColumn(f"{c}_diff", mc - lc)
    same = (lc.isNull() & mc.isNull()) | (F.abs(mc - lc) <= F.lit(tolerance))
    mismatch_flags.append(F.when(~F.coalesce(same, F.lit(False)), F.lit(c)))
for c in attributes:
    same = F.col(f"{c}_legacy").eqNullSafe(F.col(f"{c}_migrated"))
    mismatch_flags.append(F.when(~same, F.lit(c)))

joined = joined.withColumn("mismatched_columns", F.concat_ws(", ", *mismatch_flags))
results = joined.withColumn(
    "status",
    F.when(F.col("_in_migrated").isNull(), "missing_in_migrated")
     .when(F.col("_in_legacy").isNull(), "extra_in_migrated")
     .when(F.col("mismatched_columns") != "", "mismatch")
     .otherwise("match"),
).drop("_in_legacy", "_in_migrated").withColumn("validated_at", F.current_timestamp())

results.write.mode("overwrite").option("overwriteSchema", True).saveAsTable(results_table)

# COMMAND ----------

# MAGIC %md
# MAGIC ### Summary

# COMMAND ----------

summary = spark.table(results_table).groupBy("status").count().orderBy("status")
display(summary)

total = spark.table(results_table).count()
matched = spark.table(results_table).filter("status = 'match'").count()
print(f"Match rate: {matched / total * 100:.2f}% ({matched} of {total} keys) -> {'PASS' if matched == total else 'FAIL'}")

# COMMAND ----------

# MAGIC %md
# MAGIC ### Where do problems cluster?

# COMMAND ----------

issues = spark.table(results_table).filter("status <> 'match'")
for k in keys:
    display(issues.groupBy("status", k).count().orderBy(F.desc("count")).limit(10))

# COMMAND ----------

totals = [
    F.sum(f"{c}_legacy").alias(f"{c}_legacy_total") for c in measures
] + [F.sum(f"{c}_migrated").alias(f"{c}_migrated_total") for c in measures]
display(spark.table(results_table).agg(*totals))
