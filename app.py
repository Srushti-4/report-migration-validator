"""Streamlit UI for the AI Report Migration Validator.  Run:  streamlit run app.py"""
from __future__ import annotations

import hashlib
import os

import pandas as pd
import streamlit as st

from validator.compare import (
    EXTRA,
    GRAINS,
    MISMATCH,
    MISSING,
    apply_rename,
    compare_aggregated,
    compare_reports,
    parse_rename,
)
from validator.entitlements import check_entitlements, sample_entitlement_case, summary_frame
from validator.explain import CHECKLIST, ai_explanation, build_findings, issues_with_suggestions, to_markdown
from validator.html_report import to_html
from validator.keys import suggest_keys
from validator.rules import validate_rules
from validator.sample_data import KEYS, make_reports
from validator.sources import databricks_settings, excel_sheets, read_databricks_table, read_sql, read_table_file

st.set_page_config(page_title="Report Migration Validator", page_icon="✅", layout="wide")

STATUS_LABELS = {MISMATCH: "Mismatch", MISSING: "Missing in migrated", EXTRA: "Extra in migrated"}
# Categorical slots 1-3 of the validated chart palette (blue, orange, aqua).
STATUS_COLORS = ["#257de0", "#f47230", "#00b894"]


def load_file(label: str, key: str) -> pd.DataFrame | None:
    f = st.file_uploader(label, type=["csv", "parquet", "xlsx", "xlsm", "xls"], key=key)
    if not f:
        return None
    sheet = 0
    if f.name.lower().endswith((".xlsx", ".xlsm", ".xls")):
        sheets = excel_sheets(f)
        if len(sheets) > 1:
            sheet = st.selectbox(f"Sheet ({f.name})", sheets, key=f"{key}_sheet")
        f.seek(0)
    return read_table_file(f, name=f.name, sheet=sheet)


@st.cache_data(ttl=600, show_spinner="Reading from Databricks...")
def load_databricks(table: str, host: str, path: str, token: str, limit: int) -> pd.DataFrame:
    return read_databricks_table(table, host, path, token, limit=limit or None)


@st.cache_data(ttl=600, show_spinner="Running the query...")
def load_sql(url: str, query: str) -> pd.DataFrame:
    return read_sql(url, query=query)


RULE_CHECKS = {"not blank": "not_null", "unique": "unique", "min": "min", "max": "max",
               "allowed values (comma-separated)": "allowed", "regex": "pattern"}


def rules_from_editor(df: pd.DataFrame) -> list[dict]:
    """Turn the sidebar rules table into rule dicts (blank rows are skipped)."""
    rules = []
    for r in df.dropna(subset=["column", "check"]).itertuples(index=False):
        check, value = RULE_CHECKS[r.check], ("" if pd.isna(r.value) else str(r.value).strip())
        if check in ("not_null", "unique"):
            rules.append({"column": r.column, check: True})
        elif not value:
            raise ValueError(f"Rule '{r.column} {r.check}' needs a value.")
        elif check in ("min", "max"):
            try:
                rules.append({"column": r.column, check: float(value)})
            except ValueError as e:
                raise ValueError(f"Rule '{r.column} {r.check}': '{value}' is not a number.") from e
        elif check == "allowed":
            rules.append({"column": r.column, "allowed": [v.strip() for v in value.split(",") if v.strip()]})
        else:
            rules.append({"column": r.column, "pattern": value})
    return validate_rules(rules)


def pick_source(prefix: str):
    """Sidebar data-source picker. Returns (legacy, migrated, default_keys), or None until both reports are loaded."""
    source = st.radio("Data", ["Sample sales report", "Upload files (CSV/Excel)", "SQL database",
                               "Databricks tables"],
                      key=f"{prefix}_src", label_visibility="collapsed")
    if source == "Sample sales report":
        legacy, migrated = make_reports()
        st.info("Sample has 4 planted defects: missing rows, an 18% revenue uplift, "
                "name formatting drift and leaked test rows.")
        return legacy, migrated, KEYS
    if source == "Upload files (CSV/Excel)":
        legacy = load_file("Legacy report", f"{prefix}_l")
        migrated = load_file("Migrated report", f"{prefix}_m")
    elif source == "SQL database":
        st.caption("SQLAlchemy URL, e.g. mssql+pyodbc://reader:PASSWORD@host/db?driver=ODBC+Driver+18+for+SQL+Server "
                   "or sqlite:///reports.db. Use a read-only account. ${VAR} is read from the environment.")
        lurl = st.text_input("Legacy connection URL", os.environ.get("LEGACY_DB_URL", ""), type="password",
                             key=f"{prefix}_lurl")
        lq = st.text_area("Legacy query", placeholder="SELECT month, region, product, revenue FROM dbo.sales",
                          key=f"{prefix}_lq")
        murl = st.text_input("Migrated connection URL (blank = same)", os.environ.get("MIGRATED_DB_URL", ""),
                             type="password", key=f"{prefix}_murl")
        mq = st.text_area("Migrated query", placeholder="SELECT * FROM catalog.schema.sales", key=f"{prefix}_mq")
        if not (st.button("Run queries", type="primary") or st.session_state.get("sql_loaded")):
            return None
        try:
            legacy = load_sql(lurl, lq)
            migrated = load_sql(murl or lurl, mq)
            st.session_state["sql_loaded"] = True
        except (ValueError, RuntimeError) as e:
            st.session_state["sql_loaded"] = False
            st.error(str(e))
            return None
    else:
        env = databricks_settings()
        host = st.text_input("Server hostname", env["server_hostname"], placeholder="adb-123.4.azuredatabricks.net")
        path = st.text_input("HTTP path", env["http_path"], placeholder="/sql/1.0/warehouses/abc123")
        token = st.text_input("Access token", env["access_token"], type="password")
        lt = st.text_input("Legacy table", placeholder="catalog.schema.legacy_report")
        mt = st.text_input("Migrated table", placeholder="catalog.schema.migrated_report")
        limit = st.number_input("Row limit (0 = all)", min_value=0, value=0, step=10000)
        st.caption("Tip: set DATABRICKS_SERVER_HOSTNAME, DATABRICKS_HTTP_PATH and DATABRICKS_TOKEN to prefill these.")
        if not (st.button("Load tables", type="primary") or st.session_state.get("db_loaded")):
            return None
        try:
            legacy = load_databricks(lt, host, path, token, int(limit))
            migrated = load_databricks(mt, host, path, token, int(limit))
            st.session_state["db_loaded"] = True
        except Exception as e:  # surface connection/permission errors in the UI
            st.session_state["db_loaded"] = False
            st.error(f"Could not read from Databricks: {e}")
            return None
    # Return instead of st.stop(): stopping here would also blank the Entitlement tab.
    if legacy is None or migrated is None:
        return None
    default_keys = suggest_keys(legacy, migrated)
    if default_keys:
        st.caption(f"Detected key columns: {', '.join(default_keys)} (the smallest unique combination).")
    else:
        st.caption("No unique key combination found - pick keys, or compare totals per group.")
    return legacy, migrated, default_keys


st.title("AI Report Migration Validator")
st.caption(
    "Check that a migrated report (for example, rebuilt on Databricks) matches the legacy report, "
    "and that every role sees only the rows it is entitled to."
)
tab_compare, tab_ent = st.tabs(["Report comparison", "Entitlement test"])

# ---------------------------------------------------------------- comparison
def comparison_tab():
    with st.sidebar:
        st.header("Reports")
        src = pick_source("cmp")
    if src is None:
        st.info("Load the legacy and migrated reports in the sidebar to start the comparison.")
        return
    legacy, migrated, default_keys = src
    with st.sidebar:
        st.header("Settings")
        renames = st.text_input("Renamed columns (legacy=migrated, comma-separated)",
                                placeholder="revenue=net_revenue", key="cmp_rename")
        try:
            migrated = apply_rename(migrated, parse_rename(renames))
        except ValueError as e:
            st.error(str(e))
        shared = [c for c in legacy.columns if c in migrated.columns]
        level = st.radio("Compare", ["Row by row", "Totals per group"], horizontal=True, key="cmp_level",
                         help="Totals per group: use when the reports are built at different levels of "
                              "detail (e.g. daily vs monthly) or have no shared row key.")
        date_col = grain = None
        if level == "Row by row":
            keys = st.multiselect("Key columns (identify one row)", shared,
                                  default=[k for k in default_keys if k in shared])
        else:
            keys = st.multiselect("Group by", shared, default=[k for k in default_keys if k in shared][:1])
            date_opts = ["(none)"] + [c for c in shared if c not in keys]
            date_pick = st.selectbox("Roll up a date column (optional)", date_opts, key="cmp_date")
            if date_pick != "(none)":
                date_col = date_pick
                grain = st.selectbox("to", list(GRAINS), index=1, key="cmp_grain")
        numeric = [c for c in shared if c not in keys and c != date_col and pd.api.types.is_numeric_dtype(legacy[c])]
        measures = st.multiselect("Numeric measures", numeric, default=numeric)
        tol = st.number_input("Tolerance for numbers (absolute)", min_value=0.0, value=0.01, step=0.01, format="%.4f")
        rel_pct = st.number_input("Tolerance for numbers (% of legacy value)", min_value=0.0, value=0.0,
                                  step=0.1, format="%.2f",
                                  help="A value matches when it is within the absolute OR the % tolerance, "
                                       "whichever is larger. E.g. 0.1 = within 0.1%.")
        with st.expander("Data-quality rules (optional)"):
            st.caption("Checks the migrated report must pass on its own - e.g. revenue min 0, region not blank. "
                       "A broken rule fails the run.")
            edited = st.data_editor(
                pd.DataFrame({"column": pd.Series(dtype="str"), "check": pd.Series(dtype="str"),
                              "value": pd.Series(dtype="str")}),
                num_rows="dynamic", hide_index=True, key="cmp_rules", width="stretch",
                column_config={
                    "column": st.column_config.SelectboxColumn("Column", options=list(migrated.columns)),
                    "check": st.column_config.SelectboxColumn("Check", options=list(RULE_CHECKS)),
                    "value": st.column_config.TextColumn("Value", help="Number for min/max, A,B,C for allowed "
                                                                       "values, a pattern for regex"),
                })
        try:
            rules = rules_from_editor(edited)
        except ValueError as e:
            st.error(str(e))
            rules = []

    if not keys and not date_col:
        st.warning("Choose at least one key (or group-by) column in the sidebar.")
    else:
        try:
            if level == "Row by row":
                result = compare_reports(legacy, migrated, keys, measures, abs_tol=tol, rel_tol=rel_pct / 100,
                                         rules=rules)
            else:
                result = compare_aggregated(legacy, migrated, keys, measures, date_col, grain,
                                            abs_tol=tol, rel_tol=rel_pct / 100, rules=rules)
                keys = result.keys
        except ValueError as e:
            st.error(str(e))
            result = None

        if result is not None:
            findings = build_findings(result)
            s = result.summary
            if s["passed"]:
                st.success(f"PASS - all {s['compared_keys']} keys match within tolerance.")
            else:
                parts = []
                if s["compared_keys"] - s["matched"]:
                    parts.append(f"{s['compared_keys'] - s['matched']} of {s['compared_keys']} keys need attention")
                if s["columns_missing_in_migrated"]:
                    parts.append(f"{len(s['columns_missing_in_migrated'])} column(s) missing in migrated: "
                                 + ", ".join(s["columns_missing_in_migrated"]))
                if s.get("rules_failed"):
                    parts.append(f"{s['rules_failed']} data-quality rule(s) broken")
                st.error("FAIL - " + "; ".join(parts) + ".")

            c = st.columns(5)
            c[0].metric("Match rate", f"{s['match_rate_pct']}%")
            c[1].metric("Matched", s["matched"])
            c[2].metric("Mismatched", s["mismatched"])
            c[3].metric("Missing in migrated", s["missing_in_migrated"])
            c[4].metric("Extra in migrated", s["extra_in_migrated"])

            left, right = st.columns([3, 2])
            with left:
                st.subheader("Findings")
                icon = {"high": "🔴 High", "medium": "🟠 Medium", "info": "🔵 Info"}
                for f in findings:
                    st.markdown(f"{icon[f['severity']]} · **{f['title']}** - {f['detail']}")
            with right:
                st.subheader("Totals")
                st.dataframe(result.measure_totals, hide_index=True, width="stretch")

            if not s["passed"]:
                st.subheader("Where are the problems?")
                dim = st.selectbox("Group issues by", keys, index=min(1, len(keys) - 1))
                counts = result.issue_counts(dim).rename(columns=STATUS_LABELS)
                st.bar_chart(counts, color=STATUS_COLORS, x_label=dim, y_label="Rows with issues",
                             stack=True, height=320)
                with st.expander("Chart data as a table"):
                    st.dataframe(counts, width="stretch")

            st.subheader("AI review")
            # Tie the saved review to this exact comparison, so changing data, keys or
            # tolerance never shows (or downloads) a review of a different result.
            issues = issues_with_suggestions(result)
            run_id = hashlib.sha256(
                (to_markdown(result, findings) + issues.to_csv(index=False)).encode()
            ).hexdigest()
            if st.button("Explain with Claude", type="primary", disabled=s["passed"]):
                with st.spinner("Asking Claude for likely root causes..."):
                    st.session_state["ai"] = (run_id, ai_explanation(result, findings))
            saved_id, (text, err) = st.session_state.get("ai", (None, (None, None)))
            if saved_id != run_id:
                text, err = None, None
            if err:
                st.info(f"{err} The rule-based findings above still apply.")
            elif text:
                st.markdown(text)

            rr = result.rule_results
            if rr is not None and len(rr):
                st.subheader("Data-quality rules")
                st.dataframe(rr.assign(passed=rr["passed"].map(lambda v: "PASS" if v else "FAIL")),
                             hide_index=True, width="stretch")

            prof = result.profile
            if prof is not None and not prof.empty:
                flagged = int((prof["flags"] != "").sum())
                with st.expander(f"Column profile - {flagged} column(s) changed", expanded=bool(flagged)):
                    st.caption("Blanks, distinct values and ranges per column. Catches blank columns, new "
                               "category values and shifted ranges even when rows can't be matched.")
                    st.dataframe(prof.sort_values("flags", key=lambda f: f == ""), hide_index=True, width="stretch")

            st.subheader("What to check")
            counts_by_status = {MISMATCH: s["mismatched"], MISSING: s["missing_in_migrated"],
                                EXTRA: s["extra_in_migrated"]}
            for status_key, n in counts_by_status.items():
                if n:
                    with st.expander(f"{STATUS_LABELS[status_key]} ({n} rows) - likely causes"):
                        st.markdown("\n".join(f"- {c}" for c in CHECKLIST[status_key]["checks"]))

            st.subheader("Rows to review")
            st.caption("The suggestion column gives a likely cause for each row, based on its values.")
            pick = st.multiselect("Show", list(STATUS_LABELS), default=list(STATUS_LABELS),
                                  format_func=STATUS_LABELS.get)
            show = issues[issues["status"].isin(pick)]
            cols = keys + ["status", "mismatched_columns", "suggestion"] + [
                f"{m}_{side}" for m in result.measures + result.attributes for side in ("legacy", "migrated")
            ]
            st.dataframe(show[[c for c in cols if c in show.columns]], hide_index=True, width="stretch")

            d0, d1, d2 = st.columns(3)
            d0.download_button("Download report (HTML)", to_html(result, findings, text),
                               file_name="validation_report.html", mime="text/html")
            d1.download_button("Download report (Markdown)", to_markdown(result, findings, text),
                               file_name="validation_report.md", mime="text/markdown")
            d2.download_button("Download rows to review (CSV)", issues.to_csv(index=False),
                               file_name="rows_to_review.csv", mime="text/csv")

with tab_compare:
    comparison_tab()

# ---------------------------------------------------------------- entitlements
with tab_ent:
    st.markdown(
        "Run the report **as each role** (for example, as test users with different row filters), "
        "then check that every role sees **exactly** the rows its access rule allows - "
        "no leaked rows (security defect) and no missing rows (over-restriction)."
    )
    mode = st.radio("Data", ["Sample (3 roles, 2 planted defects)", "Upload files"], horizontal=True)
    if mode.startswith("Sample"):
        full, rules, outputs = sample_entitlement_case()
        ent_keys = KEYS
    else:
        st.caption("Rules file columns: role, column, allowed_value (use * for all values). "
                   "Name each role's file after the role, e.g. north_manager.csv.")
        full = load_file("Full report (as an admin sees it)", "ent_full")
        rules = load_file("Access rules", "ent_rules")
        role_files = st.file_uploader("Report as each role sees it (one file per role)",
                                      type=["csv", "parquet", "xlsx"], accept_multiple_files=True,
                                      key="ent_roles")
        if full is None or rules is None or not role_files:
            st.stop()
        outputs = {f.name.rsplit(".", 1)[0]: read_table_file(f, name=f.name) for f in role_files}
        ent_keys = st.multiselect("Key columns", list(full.columns),
                                  default=[c for c in full.columns if not pd.api.types.is_numeric_dtype(full[c])][:3])
        if not ent_keys:
            st.stop()

    try:
        results = check_entitlements(full, outputs, rules, ent_keys)
    except ValueError as e:
        st.error(str(e))
        st.stop()

    failed = [r for r in results if not r.passed]
    if failed:
        st.error(f"FAIL - {len(failed)} of {len(results)} roles see the wrong rows.")
    else:
        st.success(f"PASS - all {len(results)} roles see exactly their entitled rows.")
    st.dataframe(summary_frame(results), hide_index=True, width="stretch")

    for r in failed:
        label = (f"{r.role}: no report supplied" if r.no_output else
                 f"{r.role}: {len(r.leaked)} leaked, {len(r.missing)} missing, {r.duplicate_rows} duplicated")
        with st.expander(label, expanded=True):
            if r.no_output:
                st.markdown(f"Rules exist for `{r.role}`, but no report was uploaded for it. "
                            f"Name the file `{r.role}.csv` (or .xlsx).")
            if r.duplicate_rows:
                st.markdown(f"**Duplicate rows** - {r.duplicate_rows} key(s) returned more than once; "
                            "check the role's join or row filter for fan-out.")
            if not r.leaked.empty:
                st.markdown(f"**Leaked rows** - returned to `{r.role}` but not allowed by *{r.rule_text}*:")
                st.dataframe(r.leaked, hide_index=True, width="stretch")
            if not r.missing.empty:
                st.markdown(f"**Missing rows** - allowed by *{r.rule_text}* but not returned:")
                st.dataframe(r.missing, hide_index=True, width="stretch")
