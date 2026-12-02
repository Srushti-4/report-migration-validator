"""Load report data from CSV, Excel, or a Databricks SQL warehouse."""
from __future__ import annotations

import os
import re
from pathlib import Path
from typing import IO

import pandas as pd

from .compare import coerce_decimals

EXCEL_SUFFIXES = (".xlsx", ".xlsm", ".xls")
PARQUET_SUFFIXES = (".parquet", ".pq")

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
    if label.endswith(PARQUET_SUFFIXES):
        try:
            return pd.read_parquet(file)
        except ImportError as e:
            raise RuntimeError("Install pyarrow to read Parquet: pip install pyarrow") from e
    raise ValueError(f"Unsupported file type for '{label}': use .csv, .parquet, .xlsx, .xlsm or .xls")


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
    with (connect(server_hostname=server_hostname, http_path=http_path, access_token=access_token) as conn,
          conn.cursor() as cur):
        cur.execute(query)
        cols = [d[0] for d in cur.description]
        # DECIMAL columns arrive as Python Decimal objects; make them numeric measures.
        return coerce_decimals(pd.DataFrame(cur.fetchall(), columns=cols))


# ---------------------------------------------------------------- legacy SQL databases

_URL_PASSWORD = re.compile(r"(//[^:/@]+:)[^/]*@")  # password may contain @; it ends at the last @ before the host


def mask_url(url: str) -> str:
    """Hide the password in a connection URL before it is shown anywhere."""
    return _URL_PASSWORD.sub(r"\1***@", url)


def read_sql(url: str, query: str | None = None, table: str | None = None) -> pd.DataFrame:
    """Read a query result (or a whole table) from a SQL database - e.g. the legacy SQL Server / Oracle report.

    `url` is a SQLAlchemy URL, e.g. mssql+pyodbc://user:${DB_PASSWORD}@host/db?driver=ODBC+Driver+18+for+SQL+Server.
    ${VAR} references are expanded from the environment, so passwords stay out of config files.
    sqlite:///path.db works with no extra packages; other databases need SQLAlchemy and their driver.
    Use a read-only account: the query runs as written.
    """
    if bool(query and query.strip()) == bool(table and table.strip()):
        raise ValueError("Give either a SQL query or a table name.")
    url = os.path.expandvars(url.strip())
    sql = f"SELECT * FROM {validate_table_name(table)}" if table and table.strip() else query.strip().rstrip(";")
    try:
        if url.startswith("sqlite:///"):
            import sqlite3
            from contextlib import closing
            with closing(sqlite3.connect(url[len("sqlite:///"):])) as conn:
                df = pd.read_sql_query(sql, conn)
        else:
            try:
                import sqlalchemy
            except ImportError as e:
                raise RuntimeError("Install SQLAlchemy and your database driver: "
                                   "pip install -r requirements-sql.txt") from e
            engine = sqlalchemy.create_engine(url)
            try:
                with engine.connect() as conn:
                    df = pd.read_sql_query(sqlalchemy.text(sql), conn)
            finally:
                engine.dispose()
    except RuntimeError:
        raise
    except Exception as e:  # driver errors vary by database; report them with the password hidden
        raise ValueError(f"Could not read from {mask_url(url)}: {e}") from e
    return coerce_decimals(df)
