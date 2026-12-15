"""PostgreSQL database layer with least-privilege read-only execution and telemetry logging."""

from __future__ import annotations

import datetime
import decimal
import logging
import os
import time
import uuid
from typing import Any

import psycopg2
from dotenv import load_dotenv
from psycopg2 import sql as pg_sql
from psycopg2.extras import RealDictCursor

from backend.guardrails import validate_and_sanitize_sql

if not os.getenv("VERCEL"):
    load_dotenv()

logger = logging.getLogger(__name__)

DEFAULT_RO_URL = "postgresql://analyst_ro:analyst_ro_password@localhost:5434/ecommerce"
DEFAULT_ADMIN_URL = "postgresql://postgres:postgres_admin_password@localhost:5434/ecommerce"


def _maybe_reload_dotenv() -> None:
    if not os.getenv("VERCEL"):
        load_dotenv(override=True)


def get_ro_db_url() -> str:
    _maybe_reload_dotenv()
    return (
        os.getenv("DATABASE_RO_URL")
        or os.getenv("DATABASE_URL")
        or os.getenv("POSTGRES_URL")
        or DEFAULT_RO_URL
    )


def get_admin_db_url() -> str:
    _maybe_reload_dotenv()
    return (
        os.getenv("DATABASE_ADMIN_URL")
        or os.getenv("DATABASE_URL_UNPOOLED")
        or os.getenv("DATABASE_URL")
        or os.getenv("POSTGRES_URL")
        or DEFAULT_ADMIN_URL
    )


def get_statement_timeout_ms() -> int:
    raw = os.getenv("STATEMENT_TIMEOUT_MS", "5000")
    try:
        return max(500, int(raw))
    except ValueError:
        return 5000


def _serialize_value(val: Any) -> Any:
    """Convert PostgreSQL Python types into JSON-serializable primitives."""
    if isinstance(val, decimal.Decimal):
        return float(val)
    if isinstance(val, (datetime.datetime, datetime.date, datetime.time)):
        return val.isoformat()
    if isinstance(val, uuid.UUID):
        return str(val)
    if isinstance(val, (bytes, bytearray, memoryview)):
        return bytes(val).decode("utf-8", errors="replace")
    return val


def _serialize_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{k: _serialize_value(v) for k, v in row.items()} for row in rows]


def _get_ro_connection():
    conn = psycopg2.connect(get_ro_db_url(), connect_timeout=5)
    conn.set_session(readonly=True, autocommit=False)
    return conn


def list_tables() -> list[str]:
    """Return available tables in the public schema."""
    with _get_ro_connection() as conn:
        try:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT table_name
                    FROM information_schema.tables
                    WHERE table_schema = 'public'
                      AND table_type = 'BASE TABLE'
                    ORDER BY table_name;
                    """
                )
                return [row[0] for row in cur.fetchall()]
        finally:
            conn.rollback()


def get_table_schema(table_name: str) -> dict[str, Any]:
    """Return columns, foreign keys, and 3 sample rows for a public table."""
    allowed_tables = list_tables()
    if table_name not in allowed_tables:
        raise ValueError(
            f"Unknown table '{table_name}'. Available tables: {', '.join(allowed_tables)}"
        )

    with _get_ro_connection() as conn:
        try:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute(
                    """
                    SELECT
                        column_name,
                        data_type,
                        is_nullable,
                        column_default
                    FROM information_schema.columns
                    WHERE table_schema = 'public'
                      AND table_name = %s
                    ORDER BY ordinal_position;
                    """,
                    (table_name,),
                )
                columns = [dict(row) for row in cur.fetchall()]

                cur.execute(
                    """
                    SELECT
                        kcu.column_name,
                        ccu.table_name AS references_table,
                        ccu.column_name AS references_column
                    FROM information_schema.table_constraints AS tc
                    JOIN information_schema.key_column_usage AS kcu
                        ON tc.constraint_name = kcu.constraint_name
                       AND tc.table_schema = kcu.table_schema
                    JOIN information_schema.constraint_column_usage AS ccu
                        ON ccu.constraint_name = tc.constraint_name
                       AND ccu.table_schema = tc.table_schema
                    WHERE tc.constraint_type = 'FOREIGN KEY'
                      AND tc.table_schema = 'public'
                      AND tc.table_name = %s;
                    """,
                    (table_name,),
                )
                foreign_keys = [dict(row) for row in cur.fetchall()]

                cur.execute(
                    pg_sql.SQL("SELECT * FROM public.{} LIMIT 3;").format(
                        pg_sql.Identifier(table_name)
                    )
                )
                sample_rows = _serialize_rows([dict(row) for row in cur.fetchall()])

            return {
                "table_name": table_name,
                "columns": columns,
                "foreign_keys": foreign_keys,
                "sample_rows": sample_rows,
            }
        finally:
            conn.rollback()


def execute_read_only_query(sql: str, max_limit: int = 100) -> dict[str, Any]:
    """Validate SQL via AST guardrails, then execute inside a read-only timed transaction."""
    validated_sql = validate_and_sanitize_sql(sql, max_limit=max_limit)
    timeout_ms = get_statement_timeout_ms()

    conn = _get_ro_connection()
    try:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute("SET LOCAL statement_timeout = %s;", (f"{timeout_ms}ms",))
            start = time.perf_counter()
            cur.execute(validated_sql)
            raw_rows = cur.fetchall() if cur.description else []
            elapsed_ms = round((time.perf_counter() - start) * 1000, 2)

            columns = [desc.name for desc in cur.description] if cur.description else []
            rows = _serialize_rows([dict(row) for row in raw_rows])

        return {
            "validated_sql": validated_sql,
            "columns": columns,
            "rows": rows,
            "row_count": len(rows),
            "execution_time_ms": elapsed_ms,
        }
    finally:
        conn.rollback()
        conn.close()


def check_db_health() -> bool:
    """Verify the read-only PostgreSQL role can connect and query."""
    try:
        conn = _get_ro_connection()
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT 1;")
                return cur.fetchone() == (1,)
        finally:
            conn.rollback()
            conn.close()
    except Exception:
        return False


def log_query_run(
    *,
    user_prompt: str,
    generated_sql: str | None,
    validated_sql: str | None,
    status: str,
    error_message: str | None,
    retries: int,
    rows_returned: int | None,
    execution_time_ms: float | None,
    total_latency_ms: float,
    prompt_tokens: int,
    completion_tokens: int,
    total_tokens: int,
    model_name: str,
) -> None:
    """Persist observability telemetry to telemetry.query_logs (best-effort)."""
    try:
        with psycopg2.connect(get_admin_db_url(), connect_timeout=3) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO telemetry.query_logs (
                        user_prompt,
                        generated_sql,
                        validated_sql,
                        status,
                        error_message,
                        retries,
                        rows_returned,
                        execution_time_ms,
                        total_latency_ms,
                        prompt_tokens,
                        completion_tokens,
                        total_tokens,
                        model_name
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s);
                    """,
                    (
                        user_prompt,
                        generated_sql,
                        validated_sql,
                        status,
                        error_message,
                        retries,
                        rows_returned,
                        execution_time_ms,
                        total_latency_ms,
                        prompt_tokens,
                        completion_tokens,
                        total_tokens,
                        model_name,
                    ),
                )
    except Exception as exc:
        logger.warning("Failed to write telemetry log: %s", exc)
