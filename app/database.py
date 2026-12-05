"""Database schema, dual SQLite/PostgreSQL adapter, and audit logging helpers."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from app.config import (
    DATABASE_URL,
    DB_PATH,
    DEFAULT_CATEGORIES,
    ENV_DEFAULT_PIN,
    ENV_GEMINI_API_KEY,
    ensure_directories,
    now_ist,
)


def _translate_qmarks_to_pct_s(sql: str) -> str:
    """Convert SQLite '?' placeholders to PostgreSQL '%s' outside string literals."""
    out: list[str] = []
    in_single = False
    i = 0
    while i < len(sql):
        ch = sql[i]
        if ch == "'":
            out.append(ch)
            if in_single and i + 1 < len(sql) and sql[i + 1] == "'":
                out.append("'")
                i += 2
                continue
            in_single = not in_single
        elif ch == "?" and not in_single:
            out.append("%s")
        else:
            out.append(ch)
        i += 1
    return "".join(out)


class CompatConnection:
    """Unified connection wrapper over sqlite3.Connection and psycopg.Connection."""

    def __init__(self, raw_conn: Any, backend: str) -> None:
        self._conn = raw_conn
        self.backend = backend

    def execute(self, sql: str, params: tuple[Any, ...] | list[Any] = ()) -> Any:
        if self.backend == "postgres":
            pg_sql = _translate_qmarks_to_pct_s(sql)
            return self._conn.execute(pg_sql, params)
        return self._conn.execute(sql, params)

    def executescript(self, sql: str) -> None:
        if self.backend == "postgres":
            self._conn.execute(sql)
        else:
            self._conn.executescript(sql)

    def commit(self) -> None:
        self._conn.commit()

    def rollback(self) -> None:
        self._conn.rollback()

    def close(self) -> None:
        self._conn.close()


def _use_postgres(db_path: Path | None) -> bool:
    return bool(DATABASE_URL) and db_path is None


def insert_returning_id(
    conn: CompatConnection | sqlite3.Connection,
    sql: str,
    params: tuple[Any, ...] | list[Any] = (),
) -> int:
    """Execute an INSERT statement and return the generated integer primary key id."""
    backend = getattr(conn, "backend", "sqlite")
    if backend == "postgres":
        pg_sql = sql.rstrip().rstrip(";") + " RETURNING id"
        row = conn.execute(pg_sql, params).fetchone()
        return int(row["id"])
    cur = conn.execute(sql, params)
    return int(cur.lastrowid)


def _connect_raw(db_path: Path | None = None) -> CompatConnection:
    if _use_postgres(db_path):
        import psycopg
        from psycopg.rows import dict_row

        raw = psycopg.connect(DATABASE_URL, row_factory=dict_row)
        return CompatConnection(raw, "postgres")

    target_path = db_path or DB_PATH
    if target_path == DB_PATH:
        ensure_directories()
    else:
        target_path.parent.mkdir(parents=True, exist_ok=True)
    raw = sqlite3.connect(target_path, check_same_thread=False)
    raw.row_factory = sqlite3.Row
    return CompatConnection(raw, "sqlite")


def init_db(db_path: Path | None = None) -> None:
    """Create tables and seed default categories and settings if missing."""
    ensure_directories()
    conn = _connect_raw(db_path)
    try:
        if conn.backend == "postgres":
            ddl_statements = [
                """
                CREATE TABLE IF NOT EXISTS settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                )
                """,
                """
                CREATE TABLE IF NOT EXISTS categories (
                    id SERIAL PRIMARY KEY,
                    name TEXT UNIQUE NOT NULL,
                    exclude_from_avg INTEGER NOT NULL DEFAULT 0,
                    is_fixed INTEGER NOT NULL DEFAULT 0,
                    is_default INTEGER NOT NULL DEFAULT 0,
                    sort_order INTEGER NOT NULL DEFAULT 100
                )
                """,
                """
                CREATE TABLE IF NOT EXISTS monthly_accounts (
                    month_key TEXT PRIMARY KEY,
                    opening_bank_balance DOUBLE PRECISION NOT NULL DEFAULT 0.0,
                    opening_cash_held DOUBLE PRECISION NOT NULL DEFAULT 0.0,
                    opening_investments DOUBLE PRECISION NOT NULL DEFAULT 0.0,
                    confirmed_actual_balance DOUBLE PRECISION,
                    confirmed_at TEXT,
                    opening_configured INTEGER NOT NULL DEFAULT 0,
                    is_closed INTEGER NOT NULL DEFAULT 0,
                    notes TEXT NOT NULL DEFAULT ''
                )
                """,
                """
                CREATE TABLE IF NOT EXISTS transactions (
                    id SERIAL PRIMARY KEY,
                    month_key TEXT NOT NULL,
                    txn_date TEXT NOT NULL,
                    entry_type TEXT NOT NULL,
                    payment_mode TEXT NOT NULL DEFAULT 'bank',
                    category TEXT NOT NULL,
                    amount DOUBLE PRECISION NOT NULL,
                    description TEXT NOT NULL,
                    source TEXT NOT NULL DEFAULT 'chat',
                    exclude_from_avg INTEGER NOT NULL DEFAULT 0,
                    prepaid_item_id INTEGER,
                    is_deleted INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """,
                """
                CREATE INDEX IF NOT EXISTS idx_txns_month_date
                    ON transactions(month_key, txn_date, id)
                """,
                """
                CREATE TABLE IF NOT EXISTS prepaid_items (
                    id SERIAL PRIMARY KEY,
                    item TEXT NOT NULL,
                    amount DOUBLE PRECISION NOT NULL,
                    payment_date TEXT NOT NULL,
                    validity_usage TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'Active',
                    source_txn_id INTEGER,
                    notes TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """,
                """
                CREATE TABLE IF NOT EXISTS audit_log (
                    id SERIAL PRIMARY KEY,
                    table_name TEXT NOT NULL,
                    record_id INTEGER NOT NULL,
                    action TEXT NOT NULL,
                    before_json TEXT,
                    after_json TEXT,
                    reason TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL
                )
                """,
                """
                CREATE TABLE IF NOT EXISTS chat_messages (
                    id SERIAL PRIMARY KEY,
                    role TEXT NOT NULL,
                    content TEXT NOT NULL,
                    meta_json TEXT NOT NULL DEFAULT '{}',
                    created_at TEXT NOT NULL
                )
                """,
                """
                CREATE TABLE IF NOT EXISTS recurring_templates (
                    id SERIAL PRIMARY KEY,
                    title TEXT NOT NULL,
                    amount DOUBLE PRECISION NOT NULL,
                    category TEXT NOT NULL,
                    entry_type TEXT NOT NULL DEFAULT 'actual_expense',
                    payment_mode TEXT NOT NULL DEFAULT 'bank',
                    day_of_month INTEGER NOT NULL DEFAULT 1,
                    active INTEGER NOT NULL DEFAULT 1,
                    last_logged_month TEXT NOT NULL DEFAULT ''
                )
                """,
                """
                CREATE TABLE IF NOT EXISTS monthly_archives (
                    month_key TEXT PRIMARY KEY,
                    file_path TEXT NOT NULL,
                    generated_at TEXT NOT NULL
                )
                """,
            ]
            for stmt in ddl_statements:
                conn.execute(stmt)
        else:
            conn.execute("PRAGMA foreign_keys = ON;")
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS categories (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT UNIQUE NOT NULL,
                    exclude_from_avg INTEGER NOT NULL DEFAULT 0,
                    is_fixed INTEGER NOT NULL DEFAULT 0,
                    is_default INTEGER NOT NULL DEFAULT 0,
                    sort_order INTEGER NOT NULL DEFAULT 100
                );

                CREATE TABLE IF NOT EXISTS monthly_accounts (
                    month_key TEXT PRIMARY KEY,
                    opening_bank_balance REAL NOT NULL DEFAULT 0.0,
                    opening_cash_held REAL NOT NULL DEFAULT 0.0,
                    opening_investments REAL NOT NULL DEFAULT 0.0,
                    confirmed_actual_balance REAL,
                    confirmed_at TEXT,
                    opening_configured INTEGER NOT NULL DEFAULT 0,
                    is_closed INTEGER NOT NULL DEFAULT 0,
                    notes TEXT NOT NULL DEFAULT ''
                );

                CREATE TABLE IF NOT EXISTS transactions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    month_key TEXT NOT NULL,
                    txn_date TEXT NOT NULL,
                    entry_type TEXT NOT NULL,
                    payment_mode TEXT NOT NULL DEFAULT 'bank',
                    category TEXT NOT NULL,
                    amount REAL NOT NULL,
                    description TEXT NOT NULL,
                    source TEXT NOT NULL DEFAULT 'chat',
                    exclude_from_avg INTEGER NOT NULL DEFAULT 0,
                    prepaid_item_id INTEGER,
                    is_deleted INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_txns_month_date
                    ON transactions(month_key, txn_date, id);

                CREATE TABLE IF NOT EXISTS prepaid_items (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    item TEXT NOT NULL,
                    amount REAL NOT NULL,
                    payment_date TEXT NOT NULL,
                    validity_usage TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'Active',
                    source_txn_id INTEGER,
                    notes TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS audit_log (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    table_name TEXT NOT NULL,
                    record_id INTEGER NOT NULL,
                    action TEXT NOT NULL,
                    before_json TEXT,
                    after_json TEXT,
                    reason TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS chat_messages (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    role TEXT NOT NULL,
                    content TEXT NOT NULL,
                    meta_json TEXT NOT NULL DEFAULT '{}',
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS recurring_templates (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    title TEXT NOT NULL,
                    amount REAL NOT NULL,
                    category TEXT NOT NULL,
                    entry_type TEXT NOT NULL DEFAULT 'actual_expense',
                    payment_mode TEXT NOT NULL DEFAULT 'bank',
                    day_of_month INTEGER NOT NULL DEFAULT 1,
                    active INTEGER NOT NULL DEFAULT 1,
                    last_logged_month TEXT NOT NULL DEFAULT ''
                );

                CREATE TABLE IF NOT EXISTS monthly_archives (
                    month_key TEXT PRIMARY KEY,
                    file_path TEXT NOT NULL,
                    generated_at TEXT NOT NULL
                );
                """
            )

        for idx, cat in enumerate(DEFAULT_CATEGORIES):
            conn.execute(
                """
                INSERT INTO categories (name, exclude_from_avg, is_fixed, is_default, sort_order)
                VALUES (?, ?, ?, 1, ?)
                ON CONFLICT (name) DO NOTHING
                """,
                (
                    cat["name"],
                    1 if cat["exclude_from_avg"] else 0,
                    1 if cat["is_fixed"] else 0,
                    idx + 1,
                ),
            )

        default_pin_hash = (
            hashlib.sha256(ENV_DEFAULT_PIN.encode("utf-8")).hexdigest() if ENV_DEFAULT_PIN else ""
        )
        default_settings = {
            "pin_hash": default_pin_hash,
            "gemini_api_key": ENV_GEMINI_API_KEY,
            "auto_export_enabled": "true",
        }
        for k, v in default_settings.items():
            conn.execute(
                """
                INSERT INTO settings (key, value) VALUES (?, ?)
                ON CONFLICT (key) DO NOTHING
                """,
                (k, v),
            )
            if k == "pin_hash" and default_pin_hash and get_setting(conn, "pin_hash", "") == "":
                set_setting(conn, "pin_hash", default_pin_hash)
            if k == "gemini_api_key" and ENV_GEMINI_API_KEY and get_setting(conn, "gemini_api_key", "") == "":
                set_setting(conn, "gemini_api_key", ENV_GEMINI_API_KEY)

        conn.commit()
    finally:
        conn.close()


@contextmanager
def get_conn(db_path: Path | None = None) -> Iterator[CompatConnection]:
    """Yield a database connection (PostgreSQL if DATABASE_URL is set, else SQLite)."""
    conn = _connect_raw(db_path)
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def record_audit(
    conn: CompatConnection | sqlite3.Connection,
    table_name: str,
    record_id: int,
    action: str,
    before: dict[str, Any] | None,
    after: dict[str, Any] | None,
    reason: str = "",
) -> None:
    """Append an immutable audit log entry for any ledger modification."""
    conn.execute(
        """
        INSERT INTO audit_log (table_name, record_id, action, before_json, after_json, reason, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (
            table_name,
            record_id,
            action,
            json.dumps(before, default=str) if before is not None else None,
            json.dumps(after, default=str) if after is not None else None,
            reason,
            now_ist().isoformat(),
        ),
    )


def get_setting(conn: CompatConnection | sqlite3.Connection, key: str, default: str = "") -> str:
    """Fetch a setting value by key."""
    row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return str(row["value"]) if row else default


def set_setting(conn: CompatConnection | sqlite3.Connection, key: str, value: str) -> None:
    """Upsert a setting value."""
    conn.execute(
        """
        INSERT INTO settings (key, value) VALUES (?, ?)
        ON CONFLICT(key) DO UPDATE SET value = excluded.value
        """,
        (key, value),
    )
