"""Streamlit UI for the AI Report Migration Validator.  Run:  streamlit run app.py"""
from __future__ import annotations

import pandas as pd
import streamlit as st

from validator.compare import EXTRA, MISMATCH, MISSING, compare_reports
from validator.explain import ai_explanation, build_findings, to_markdown
from validator.sample_data import KEYS, make_reports

st.set_page_config(page_title="Report Migration Validator", page_icon="✅", layout="wide")
st.title("AI Report Migration Validator")
st.caption(
    "Compare a legacy report with its migrated version (for example, after moving it to Databricks). "
    "Every key is checked, differences are grouped into findings, and Claude can explain the likely root causes."
)

with st.sidebar:
    st.header("1. Reports")
    source = st.radio("Data", ["Sample sales report", "Upload my CSVs"], label_visibility="collapsed")
    if source == "Sample sales report":
        legacy, migrated = make_reports()
        default_keys = KEYS
        st.info("Sample has 4 planted defects: missing rows, an 18% revenue uplift, "
                "name formatting drift and leaked test rows.")
    else:
        lf = st.file_uploader("Legacy report (CSV)", type="csv")
        mf = st.file_uploader("Migrated report (CSV)", type="csv")
        if not (lf and mf):
            st.stop()
        legacy, migrated = pd.read_csv(lf), pd.read_csv(mf)
        default_keys = [c for c in legacy.columns if not pd.api.types.is_numeric_dtype(legacy[c])][:3]

    st.header("2. Settings")
    shared = [c for c in legacy.columns if c in migrated.columns]
    keys = st.multiselect("Key columns (identify one row)", shared, default=[k for k in default_keys if k in shared])
    numeric = [c for c in shared if c not in keys and pd.api.types.is_numeric_dtype(legacy[c])]
    measures = st.multiselect("Numeric measures", numeric, default=numeric)
    tol = st.number_input("Tolerance for numbers", min_value=0.0, value=0.01, step=0.01, format="%.4f")

if not keys:
    st.warning("Choose at least one key column.")
    st.stop()

try:
    result = compare_reports(legacy, migrated, keys, measures, abs_tol=tol)
except ValueError as e:
    st.error(str(e))
    st.stop()
findings = build_findings(result)
s = result.summary

if s["passed"]:
    st.success(f"PASS - all {s['compared_keys']} keys match within tolerance.")
else:
    st.error(f"FAIL - {s['compared_keys'] - s['matched']} of {s['compared_keys']} keys need attention.")

c = st.columns(5)
c[0].metric("Match rate", f"{s['match_rate_pct']}%")
c[1].metric("Matched", s["matched"])
c[2].metric("Mismatched", s["mismatched"])
c[3].metric("Missing in migrated", s["missing_in_migrated"])
c[4].metric("Extra in migrated", s["extra_in_migrated"])

left, right = st.columns([3, 2])
with left:
    st.subheader("Findings")
    icon = {"high": "🔴", "medium": "🟠", "info": "🔵"}
    for f in findings:
        st.markdown(f"{icon[f['severity']]} **{f['title']}** - {f['detail']}")
with right:
    st.subheader("Totals")
    st.dataframe(result.measure_totals, hide_index=True, width="stretch")

st.subheader("AI review")
if st.button("Explain with Claude", type="primary", disabled=s["passed"]):
    with st.spinner("Asking Claude for likely root causes..."):
        text, err = ai_explanation(result, findings)
    st.session_state["ai"] = (text, err)
text, err = st.session_state.get("ai", (None, None))
if err:
    st.info(f"{err} The rule-based findings above still apply.")
elif text:
    st.markdown(text)

st.subheader("Rows to review")
issues = result.issues()
labels = {MISMATCH: "Mismatch", MISSING: "Missing in migrated", EXTRA: "Extra in migrated"}
pick = st.multiselect("Show", list(labels), default=list(labels), format_func=labels.get)
show = issues[issues["status"].isin(pick)]
cols = keys + ["status", "mismatched_columns"] + [
    f"{m}_{side}" for m in result.measures + result.attributes for side in ("legacy", "migrated")
]
st.dataframe(show[[c for c in cols if c in show.columns]], hide_index=True, width="stretch")

d1, d2 = st.columns(2)
d1.download_button("Download report (Markdown)", to_markdown(result, findings, text),
                   file_name="validation_report.md", mime="text/markdown")
d2.download_button("Download rows to review (CSV)", issues.to_csv(index=False),
                   file_name="rows_to_review.csv", mime="text/csv")
