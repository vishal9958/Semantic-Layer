"""
Shared database connection for Azure SQL with serverless retry logic.
Handles auto-pause wake-up (error 40613) with configurable retries.

Credentials priority (highest first):
  1. Thread-local override (set via set_credentials() — used when SI session creds are injected)
  2. Environment variables (DB_SERVER, DB_USERNAME, DB_PASSWORD from .env)
"""

import os
import time
import threading
import pyodbc
import pandas as pd

# Thread-local storage — each request thread can set its own credentials
# without affecting other concurrent runs
_thread_local = threading.local()


def set_credentials(server: str, username: str, password: str):
    """
    Set DB credentials for the current thread.
    Call this before running a pipeline to inject session-sourced credentials.
    The DB name (cfo-data, CogitX_Customer360) is still per-pipeline and passed
    as db_name to get_connection / load_table.
    """
    _thread_local.server = server
    _thread_local.username = username
    _thread_local.password = password


def clear_credentials():
    """Clear thread-local credentials (call in finally block after pipeline run)."""
    _thread_local.server = None
    _thread_local.username = None
    _thread_local.password = None


def get_connection(db_name=None, retries=5, wait=10):
    driver = None
    for d in pyodbc.drivers():
        if "ODBC Driver" in d and "SQL Server" in d:
            driver = d
    if not driver:
        raise RuntimeError("No ODBC Driver for SQL Server found. Install via: brew install msodbcsql18")

    # Thread-local creds take priority over env vars
    server   = getattr(_thread_local, "server",   None) or os.getenv("DB_SERVER")
    username = getattr(_thread_local, "username", None) or os.getenv("DB_USERNAME")
    password = getattr(_thread_local, "password", None) or os.getenv("DB_PASSWORD")
    database = db_name or os.getenv("DB_DATABASE")

    conn_str = (
        f"DRIVER={{{driver}}};"
        f"SERVER={server};"
        f"DATABASE={database};"
        f"UID={username};"
        f"PWD={password};"
        f"Encrypt=yes;"
        f"TrustServerCertificate=yes;"
        f"Connection Timeout=30;"
    )

    for attempt in range(1, retries + 1):
        try:
            return pyodbc.connect(conn_str, timeout=30)
        except (pyodbc.Error, pyodbc.OperationalError) as e:
            err_str = str(e)
            retryable = "40613" in err_str or "timeout" in err_str.lower() or "HYT00" in err_str
            if attempt < retries and retryable:
                print(f"         DB waking up (attempt {attempt}/{retries}), waiting {wait}s...")
                time.sleep(wait)
            else:
                raise


def load_table(table_name, db_name=None, query=None):
    conn = get_connection(db_name=db_name)
    sql = query or f"SELECT * FROM [{table_name}]"
    df = pd.read_sql(sql, conn)
    conn.close()
    return df
