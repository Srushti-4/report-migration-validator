"""AI Report Migration Validator: compare a legacy report with its migrated version and explain the differences."""
from .compare import ComparisonResult, compare_reports
from .explain import ai_explanation, build_findings, to_markdown

__all__ = ["ComparisonResult", "compare_reports", "build_findings", "ai_explanation", "to_markdown"]
