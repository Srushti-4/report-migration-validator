# Databricks notebook source
# MAGIC %md
# MAGIC # Report Migration Validation (PySpark)
# MAGIC Compares a legacy report table with its migrated Databricks version at full scale:
# MAGIC a full outer join on the report keys, per-measure tolerance checks, text checks,
# MAGIC a schema check (dropped / renamed / new columns), a likely-cause suggestion for every
# MAGIC problem row, and a results table you can query or chart in Databricks SQL.
# MAGIC
# MAGIC **Set the widgets**, then *Run all*. Works on Databricks Free Edition.

# COMMAND ----------

dbutils.widgets.text("legacy_table", "main.default.legacy_sales_report")
dbutils.widgets.text("migrated_table", "main.default.migrated_sales_report")
dbutils.widgets.text("keys", "month,region,product")
dbutils.widgets.text("tolerance", "0.01")
dbutils.widgets.text("rel_tolerance_pct", "0")
dbutils.widgets.text("renames", "")  # legacy=migrated, e.g. revenue=net_revenue
dbutils.widgets.text("results_table", "main.default.report_validation_results")
dbutils.widgets.text("runs_table", "main.default.report_validation_runs")  # one row per run: the pass-rate history
dbutils.widgets.text("fail_job", "false")  # "true" in a Databricks Job: a FAIL verdict fails the job (CI/CD gate)

legacy_table = dbutils.widgets.get("legacy_table")
migrated_table = dbutils.widgets.get("migrated_table")
keys = [k.strip() for k in dbutils.widgets.get("keys").split(",") if k.strip()]
tolerance = float(dbutils.widgets.get("tolerance"))
rel_tol = float(dbutils.widgets.get("rel_tolerance_pct") or 0) / 100


def parse_rename(text):
    """'old=new, old2=new2' (legacy name = migrated name) -> dict."""
    mapping = {}
    for part in (text or "").split(","):
        if not part.strip():
            continue
        old, sep, new = part.partition("=")
        assert sep and old.strip() and new.strip(), f"Bad rename '{part.strip()}': use legacy_name=migrated_name"
        mapping[old.strip()] = new.strip()
    return mapping


renames = parse_rename(dbutils.widgets.get("renames"))
results_table = dbutils.widgets.get("results_table")
runs_table = dbutils.widgets.get("runs_table").strip()
fail_job = dbutils.widgets.get("fail_job").strip().lower() == "true"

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

unknown = [new for new in renames.values() if new not in migrated.columns]
assert not unknown, f"Renamed column(s) {unknown} not found in {migrated_table}"
for old, new in renames.items():
    migrated = migrated.withColumnRenamed(new, old)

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

# Schema check: a legacy column missing from the migrated report fails the run.
columns_missing = [c for c in legacy.columns if c not in migrated.columns and c not in keys]
columns_extra = [c for c in migrated.columns if c not in legacy.columns and c not in keys]

common = [c for c in legacy.columns if c in migrated.columns and c not in keys]
numeric = ({f.name for f in legacy.schema.fields if isinstance(f.dataType, NumericType)}
           & {f.name for f in migrated.schema.fields if isinstance(f.dataType, NumericType)})
measures = [c for c in common if c in numeric]
attributes = [c for c in common if c not in numeric]
print(f"keys={keys}\nmeasures={measures}\nattributes={attributes}")
print(f"columns missing in migrated={columns_missing or '-'}  (FAIL unless mapped in 'renames')")
print(f"new columns in migrated={columns_extra or '-'}  (info, not compared)")

# COMMAND ----------

l = legacy.select(*keys, *[F.col(c).alias(f"{c}_legacy") for c in common], F.lit(True).alias("_in_legacy"))
m = migrated.select(*keys, *[F.col(c).alias(f"{c}_migrated") for c in common], F.lit(True).alias("_in_migrated"))
joined = l.join(m, on=keys, how="full_outer")

def measure_hint(c, lc, mc):
    """Likely cause for one numeric difference (same rules as the Python validator)."""
    # Guarded divisions: ANSI mode (default on newer runtimes) raises on divide-by-zero.
    diff = mc - lc
    ratio = F.when(lc != 0, mc / lc)
    inverse = F.when(mc != 0, lc / mc)
    near = lambda x, s: F.coalesce(F.abs(x - F.lit(s)) <= F.lit(s * 1e-6), F.lit(False))
    return F.concat(F.lit(f"{c}: "), (
        F.when(lc.isNull(), F.lit("blank on the legacy side - check NULL handling or a lookup join"))
         .when(mc.isNull(), F.lit("blank on the migrated side - check NULL handling or a lookup join"))
         .when((lc == 0) | (mc == 0), F.lit("0 on one side - check NULL-vs-0 handling or a missing component"))
         .when(F.abs(mc + lc) < 1e-9, F.lit("sign flipped - check debit/credit or returns sign convention"))
         .when(near(ratio, 100) | near(inverse, 100), F.lit("x100 scale - percent vs fraction or cents vs units"))
         .when(near(ratio, 1000) | near(inverse, 1000), F.lit("x1000 scale - thousands scaling"))
         .when(F.abs(diff) < 1, F.concat(F.lit("off by "), F.format_string("%+.2f", diff),
                                         F.lit(" - likely rounding or precision")))
         .otherwise(F.concat(F.format_string("%+.1f%%", (ratio - 1) * 100),
                             F.lit(" - check tax, FX, discount or unit conversion; if it varies by row, "
                                   "check aggregation (double counting) or the calculation logic")))
    ))


def text_hint(c, lc, mc):
    ls, ms = F.trim(lc.cast("string")), F.trim(mc.cast("string"))
    return F.concat(F.lit(f"{c}: "), (
        F.when(lc.isNull() | mc.isNull() | (ls == "") | (ms == ""),
               F.lit("blank on one side - check the lookup join or default value"))
         .when(F.lower(ls) == F.lower(ms), F.lit("case/whitespace only - formatting (TRIM/UPPER), not a data defect"))
         .otherwise(F.lit("different value - check the mapping/lookup table or which system is the source of truth"))
    ))


mismatch_flags, hints = [], []
for c in measures:
    lc, mc = F.col(f"{c}_legacy").cast("double"), F.col(f"{c}_migrated").cast("double")
    joined = joined.withColumn(f"{c}_diff", mc - lc)
    allowed = F.greatest(F.lit(tolerance), F.lit(rel_tol) * F.abs(lc))
    same = (lc.isNull() & mc.isNull()) | (F.abs(mc - lc) <= allowed)
    bad = ~F.coalesce(same, F.lit(False))
    mismatch_flags.append(F.when(bad, F.lit(c)))
    hints.append(F.when(bad, measure_hint(c, lc, mc)))
for c in attributes:
    lc, mc = F.col(f"{c}_legacy"), F.col(f"{c}_migrated")
    bad = ~lc.eqNullSafe(mc)
    mismatch_flags.append(F.when(bad, F.lit(c)))
    hints.append(F.when(bad, text_hint(c, lc, mc)))

joined = joined.withColumn("mismatched_columns", F.concat_ws(", ", *mismatch_flags))
results = joined.withColumn(
    "status",
    F.when(F.col("_in_migrated").isNull(), "missing_in_migrated")
     .when(F.col("_in_legacy").isNull(), "extra_in_migrated")
     .when(F.col("mismatched_columns") != "", "mismatch")
     .otherwise("match"),
).withColumn(
    "suggestion",
    F.when(F.col("status") == "missing_in_migrated",
           F.lit("Not in migrated - check filters, INNER joins and the date cut-off for this slice."))
     .when(F.col("status") == "extra_in_migrated",
           F.lit("Only in migrated - check for test data, a missing exclusion filter or join fan-out."))
     .when(F.col("status") == "mismatch", F.concat_ws("; ", *hints)),
).drop("_in_legacy", "_in_migrated").withColumn("validated_at", F.current_timestamp())

results.write.mode("overwrite").option("overwriteSchema", True).saveAsTable(results_table)

# COMMAND ----------

# MAGIC %md
# MAGIC ### Summary

# COMMAND ----------

summary = spark.table(results_table).groupBy("status").count().orderBy("status")
display(summary)

counts = {r["status"]: r["count"] for r in summary.collect()}
total = sum(counts.values())
matched = counts.get("match", 0)
passed = matched == total and not columns_missing
print(f"Match rate: {matched / total * 100:.2f}% ({matched} of {total} keys)")
if columns_missing:
    print(f"Columns missing in migrated: {', '.join(columns_missing)} - dropped, or renamed (set the 'renames' widget)")
if columns_extra:
    print(f"New columns in migrated (not compared): {', '.join(columns_extra)}")

# Run history: one row per run, so a dashboard can chart the pass rate across the migration.
if runs_table:
    spark.createDataFrame([(
        legacy_table, migrated_table, total, matched, counts.get("mismatch", 0),
        counts.get("missing_in_migrated", 0), counts.get("extra_in_migrated", 0),
        round(matched / total * 100, 2) if total else 0.0, ", ".join(columns_missing), "PASS" if passed else "FAIL",
    )], schema=("legacy_table string, migrated_table string, total_keys long, matched long, mismatched long, "
                "missing_in_migrated long, extra_in_migrated long, match_rate_pct double, "
                "columns_missing string, verdict string")
    ).withColumn("validated_at", F.current_timestamp()).write.mode("append").saveAsTable(runs_table)
print("PASS" if passed else "FAIL")

# COMMAND ----------

# MAGIC %md
# MAGIC ### Where do problems cluster?

# COMMAND ----------

issues = spark.table(results_table).filter("status <> 'match'")
for k in keys:
    display(issues.groupBy("status", k).count().orderBy(F.desc("count")).limit(10))

# COMMAND ----------

# MAGIC %md
# MAGIC ### Time-zone shifts, precision loss and overflow
# MAGIC Same rules as the Python validator: missing rows that reappear as extra rows under a shifted
# MAGIC date/time are one time-zone shift, not two problems; measures that lose decimal places or hit an
# MAGIC integer limit are called out even when the differences are within tolerance.

# COMMAND ----------

INT_LIMITS = {32767: "SMALLINT", -32768: "SMALLINT", 2147483647: "INT", -2147483648: "INT"}
DATE_LIKE = r"^\d{4}-\d{2}-\d{2}"
drift_findings = []
res = spark.table(results_table)


def describe_shift(seconds):
    sign, minutes = ("+" if seconds > 0 else "-"), abs(seconds) // 60
    if minutes % (24 * 60) == 0:
        days = minutes // (24 * 60)
        return f"{sign}{days} day" + ("s" if days > 1 else "")
    h, m = divmod(minutes, 60)
    return f"{sign}{h}h" + (f"{m:02d}m" if m else "")


missing_rows = res.filter("status = 'missing_in_migrated'").select(*keys)
extra_rows = res.filter("status = 'extra_in_migrated'").select(*keys)
n_missing, n_extra = missing_rows.count(), extra_rows.count()
for k in (keys if n_missing and n_extra else []):
    share = lambda df, k=k: df.agg(F.avg(F.col(k).rlike(DATE_LIKE).cast("double"))).first()[0] or 0
    if share(missing_rows) < 0.9 or share(extra_rows) < 0.9:
        continue
    others = [c for c in keys if c != k]
    a = missing_rows.select(*others, F.try_to_timestamp(F.col(k)).alias("_t_l"))
    b = extra_rows.select(*others, F.try_to_timestamp(F.col(k)).alias("_t_m"))
    if others:
        pairs = a.join(b, others)
    elif n_missing * n_extra <= 1_000_000:
        pairs = a.crossJoin(b)
    else:
        continue
    top = (pairs.select((F.col("_t_m").cast("long") - F.col("_t_l").cast("long")).alias("d")).dropna()
           .groupBy("d").count().orderBy(F.desc("count"), "d").first())
    if top is None:
        continue
    d, n = int(top["d"]), int(top["count"])
    plausible = d != 0 and (abs(d) == 86400 or (abs(d) <= 14 * 3600 and abs(d) % 900 == 0))
    if not plausible or n / min(n_missing, n_extra) < 0.6:
        continue
    shift = describe_shift(d)
    why = ("a date cut-off or a UTC vs local-time conversion at the day boundary" if abs(d) == 86400
           else "a time-zone conversion (UTC vs local time) in the migrated logic")
    drift_findings.append(("high", f"'{k}' shifted by {shift} - looks like a time-zone change",
                           f"{n} missing row(s) reappear as extra rows with {k} {shift}. These are the same rows, "
                           f"not {n_missing} missing + {n_extra} extra: check {why}."))


def decimals(c):
    """Fewest decimal places that represent the value (0..10)."""
    v = F.col(c).cast("double")
    tol = F.lit(1e-9) * F.greatest(F.lit(1.0), F.abs(v))
    e = F.lit(10)
    for places in range(9, -1, -1):
        e = F.when(F.abs(v - F.round(v, places)) <= tol, F.lit(places)).otherwise(e)
    return F.when(v.isNotNull(), e)


for c in measures:
    lc, mc = f"{c}_legacy", f"{c}_migrated"
    hit_col = (F.col("status") == "mismatch") & F.array_contains(F.split("mismatched_columns", ", "), c)
    stats = res.agg(
        F.max(decimals(lc)).alias("ld"), F.max(decimals(mc)).alias("md"),
        F.sum(hit_col.cast("int")).alias("hit"),
        *[F.sum((F.col(mc).cast("double") == lim).cast("int")).alias(f"m{i}") for i, lim in enumerate(INT_LIMITS)],
        *[F.sum((F.col(lc).cast("double") == lim).cast("int")).alias(f"l{i}") for i, lim in enumerate(INT_LIMITS)],
    ).first()
    if stats["ld"] is None or stats["md"] is None:
        continue
    for i, (lim, name) in enumerate(INT_LIMITS.items()):
        if stats[f"m{i}"] and not stats[f"l{i}"]:
            drift_findings.append(("high", f"'{c}' hits the {name} limit - overflow",
                                   f"{stats[f'm{i}']} migrated value(s) equal {lim:,}, the {name} limit, which the "
                                   "legacy values never do. The column is too narrow - use BIGINT or DECIMAL."))
            break
    ld, md, hit = stats["ld"], stats["md"], stats["hit"] or 0
    if md < ld:
        what = (f"decimals dropped (legacy up to {ld} place(s), migrated whole numbers) - looks like a cast to "
                "INT/BIGINT truncating values; keep a DECIMAL type" if md == 0 else
                f"precision reduced from {ld} to {md} decimal place(s) - check the DECIMAL(p,s) scale, CAST or "
                "ROUND in the migrated logic")
        affected = f"{hit} row(s) differ because of it" if hit else "still within tolerance"
        drift_findings.append(("medium" if hit else "info", f"'{c}' lost precision", f"{what} ({affected})."))

for severity, title, detail in drift_findings:
    print(f"[{severity.upper()}] {title} - {detail}")
if not drift_findings:
    print("No time-zone shift, precision loss or overflow found.")

# COMMAND ----------

# MAGIC %md
# MAGIC ### Rows to review, with suggestions
# MAGIC Each problem row has a `suggestion` - a likely cause worked out from its values.

# COMMAND ----------

display(issues.select(*keys, "status", "mismatched_columns", "suggestion").orderBy("status", *keys))

# COMMAND ----------

# MAGIC %md
# MAGIC ### What to check
# MAGIC **Data mismatch** - same row, different values
# MAGIC - Constant % difference: tax, FX rate, discount or unit conversion applied differently.
# MAGIC - Small differences (< 1): rounding - compare ROUND/CAST precision and when rounding happens.
# MAGIC - Sign flipped: debit/credit or returns sign convention. x100 / x1000: percent vs fraction, cents, thousands.
# MAGIC - Null vs 0 or blank: COALESCE / NULL handling, lookup joins with no match.
# MAGIC - Text differs only in case/spaces: formatting (TRIM/UPPER), not a data defect.
# MAGIC - Otherwise: aggregation level (SUM vs AVG, double counting), business-rule changes, source of truth.
# MAGIC
# MAGIC **Missing in migrated** - legacy rows the migrated report does not return
# MAGIC - Filters (status, region, active/deleted flags); INNER JOINs that drop unmatched rows (try LEFT JOIN).
# MAGIC - Date range, cut-off day, fiscal vs calendar month, time zone; incomplete loads for the period.
# MAGIC - Key columns reformatted ('2025-06' vs '2025-06-01', leading zeros).
# MAGIC
# MAGIC **Extra in migrated** - rows only the migrated report returns
# MAGIC - Test or dummy data; a missing exclusion filter (cancelled, deleted, inactive rows).
# MAGIC - Join fan-out (one-to-many joins); a wider or open date range; changed key values.

# COMMAND ----------

totals = [
    F.sum(f"{c}_legacy").alias(f"{c}_legacy_total") for c in measures
] + [F.sum(f"{c}_migrated").alias(f"{c}_migrated_total") for c in measures]
display(spark.table(results_table).agg(*totals))

# COMMAND ----------

# MAGIC %md
# MAGIC ### Gate
# MAGIC With `fail_job = true` (as the bundle's job sets it), a FAIL verdict fails the job run,
# MAGIC so a deployment pipeline stops before the migrated report reaches production.

# COMMAND ----------

if fail_job and not passed:
    raise Exception(f"Report validation FAILED: {migrated_table} does not match {legacy_table} - see {results_table}")
