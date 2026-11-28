"""Load report data from CSV, Excel, or a Databricks SQL warehouse."""
from __future__ import annotations

import os
import re
from pathlib import Path
from typing import IO

import pandas as pd

from .compare import coerce_decimals

EXCEL_SUFFIXES = (".xlsx", ".xlsm", ".xls")

# catalog.schema.table (or schema.table / table); each part letters, digits, underscores,
# or a back-quoted name. Anything else is rejected, so a table name can never carry SQL.
_IDENT = r"(?:[A-Za-z_][A-Za-z0-9_]*|`[^`]+`)"
_TABLE_RE = re.compile(rf"^{_IDENT}(?:\.{_IDENT}){{0,2}}$")


def read_table_file(file: str | Path | IO, name: str | None = None, sheet: str | int = 0) -> pd.DataFrame:
    """Read a CSV or Excel file. `name` gives the file name when `file` is an upload buffer."""
    label = (name or getattr(file, "name", None) or str(file)).lower()
    if label.endswith(EXCEL_SUFFIXES):
        return pd.read_excel(file, sheet_name=sheet)
    if label.endswith(".csv"):
        return pd.read_csv(file)
    raise ValueError(f"Unsupported file type for '{label}': use .csv, .xlsx, .xlsm or .xls")


def excel_sheets(file: str | Path | IO) -> list[str]:
    return pd.ExcelFile(file).sheet_names


def validate_table_name(table: str) -> str:
    table = table.strip()
    if not _TABLE_RE.match(table):
        raise ValueError(f"'{table}' is not a valid table name (expected catalog.schema.table).")
    return table


def databricks_settings() -> dict:
    """Connection settings from environment variables (never hard-code a token)."""
    return {
        "server_hostname": os.environ.get("DATABRICKS_SERVER_HOSTNAME", ""),
        "http_path": os.environ.get("DATABRICKS_HTTP_PATH", ""),
        "access_token": os.environ.get("DATABRICKS_TOKEN", ""),
    }


def read_databricks_table(
    table: str,
    server_hostname: str,
    http_path: str,
    access_token: str,
    limit: int | None = None,
    connect=None,
) -> pd.DataFrame:
    """Read a whole table (or the first `limit` rows) from a Databricks SQL warehouse.

    `connect` is injectable for tests; by default it is databricks.sql.connect.
    """
    table = validate_table_name(table)
    if not (server_hostname and http_path and access_token):
        raise ValueError("Databricks server hostname, HTTP path and access token are all required.")
    if connect is None:
        try:
            from databricks import sql as dbsql
        except ImportError as e:
            raise RuntimeError("Install databricks-sql-connector to read from Databricks.") from e
        connect = dbsql.connect

    query = f"SELECT * FROM {table}"
    if limit:
        query += f" LIMIT {int(limit)}"
    with connect(server_hostname=server_hostname, http_path=http_path, access_token=access_token) as conn:
        with conn.cursor() as cur:
            cur.execute(query)
            cols = [d[0] for d in cur.description]
            # DECIMAL columns arrive as Python Decimal objects; make them numeric measures.
            return coerce_decimals(pd.DataFrame(cur.fetchall(), columns=cols))
