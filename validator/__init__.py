"""AI Report Migration Validator: compare a legacy report with its migrated version and explain the differences."""
from .compare import ComparisonResult, compare_aggregated, compare_reports
from .explain import ai_explanation, build_findings, to_markdown
from .html_report import to_html
from .keys import suggest_keys
from .profile import profile_columns

__all__ = ["ComparisonResult", "compare_reports", "compare_aggregated", "build_findings", "ai_explanation",
           "to_markdown", "to_html", "suggest_keys", "profile_columns"]
