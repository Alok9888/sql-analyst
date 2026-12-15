"""Deterministic SQL AST validation and sanitization using sqlglot."""

from __future__ import annotations

import sqlglot
from sqlglot import exp
from sqlglot.errors import ParseError


class SQLGuardrailError(ValueError):
    """Raised when a SQL query violates read-only sandbox guardrails."""


_ALLOWED_ROOT_TYPES: tuple[type[exp.Expression], ...] = tuple(
    t
    for t in (
        getattr(exp, "Select", None),
        getattr(exp, "Union", None),
        getattr(exp, "Intersect", None),
        getattr(exp, "Except", None),
    )
    if t is not None
)

_FORBIDDEN_EXPRESSION_NAMES: tuple[str, ...] = (
    "Insert",
    "Update",
    "Delete",
    "Drop",
    "Alter",
    "Create",
    "Command",
    "Grant",
    "Revoke",
    "Merge",
    "Copy",
    "Set",
    "Transaction",
    "Commit",
    "Rollback",
    "Lock",
    "TruncateTable",
    "Truncate",
    "Analyze",
    "Vacuum",
    "Explain",
    "Prepare",
    "Execute",
)

_FORBIDDEN_EXPRESSION_TYPES: tuple[type[exp.Expression], ...] = tuple(
    t
    for name in _FORBIDDEN_EXPRESSION_NAMES
    if (t := getattr(exp, name, None)) is not None
)

_DANGEROUS_FUNCTIONS: frozenset[str] = frozenset(
    {
        "pg_sleep",
        "pg_read_file",
        "pg_read_binary_file",
        "pg_ls_dir",
        "pg_stat_file",
        "pg_terminate_backend",
        "pg_cancel_backend",
        "pg_reload_conf",
        "pg_rotate_logfile",
        "set_config",
        "current_setting",
        "dblink",
        "dblink_exec",
        "dblink_connect",
        "lo_import",
        "lo_export",
        "lo_unlink",
        "query_to_xml",
        "query_to_json",
    }
)

_RESTRICTED_SCHEMAS: frozenset[str] = frozenset(
    {
        "pg_catalog",
        "information_schema",
        "pg_toast",
        "telemetry",
    }
)


def _extract_limit_value(limit_node: exp.Limit) -> int | None:
    """Return integer LIMIT if literal (including negative), or None if non-literal (e.g. ALL)."""
    limit_expr = limit_node.expression
    if isinstance(limit_expr, exp.Neg) and isinstance(limit_expr.this, exp.Literal) and not limit_expr.this.is_string:
        try:
            return -int(limit_expr.this.this)
        except (TypeError, ValueError):
            return None
    if isinstance(limit_expr, exp.Literal) and not limit_expr.is_string:
        try:
            return int(limit_expr.this)
        except (TypeError, ValueError):
            return None
    return None


def validate_and_sanitize_sql(sql: str, max_limit: int = 100) -> str:
    """Parse, validate, and sanitize a PostgreSQL query via AST inspection.

    Rules enforced:
    1. Non-empty SQL that parses cleanly under the PostgreSQL dialect.
    2. Single statement only (blocks stacked/multi-statement queries).
    3. Root statement must be a read-only SELECT or set operation (UNION/INTERSECT/EXCEPT).
    4. No DML/DDL/DCL/locking/SELECT-INTO nodes anywhere in the AST.
    5. No dangerous PostgreSQL system/side-effect functions or restricted schemas.
    6. Automatically injects `LIMIT 100` if absent, or clamps `LIMIT > max_limit` to `max_limit`.
    """
    if not isinstance(sql, str) or not sql.strip():
        raise SQLGuardrailError("SQL query is empty.")

    if max_limit <= 0:
        raise ValueError("max_limit must be a positive integer.")

    try:
        parsed = sqlglot.parse(sql, read="postgres")
    except ParseError as exc:
        raise SQLGuardrailError(f"SQL syntax error: {exc}") from exc

    statements = [stmt for stmt in parsed if stmt is not None]
    if not statements:
        raise SQLGuardrailError("SQL query is empty.")

    if len(statements) > 1:
        raise SQLGuardrailError(
            "Multiple SQL statements are prohibited; only a single SELECT query is allowed."
        )

    ast = statements[0]
    if not isinstance(ast, _ALLOWED_ROOT_TYPES):
        stmt_name = type(ast).__name__.upper()
        raise SQLGuardrailError(
            f"Disallowed SQL statement type '{stmt_name}'. Only read-only SELECT queries are permitted."
        )

    for node in ast.walk():
        if _FORBIDDEN_EXPRESSION_TYPES and isinstance(node, _FORBIDDEN_EXPRESSION_TYPES):
            raise SQLGuardrailError(
                f"Disallowed SQL operation '{type(node).__name__.upper()}' detected in query."
            )

        if isinstance(node, exp.Select):
            if node.args.get("into") is not None:
                raise SQLGuardrailError("SELECT INTO is prohibited.")
            if node.args.get("locks"):
                raise SQLGuardrailError("Row-locking clauses (FOR UPDATE / FOR SHARE) are prohibited.")

        if isinstance(node, (exp.Func, exp.Anonymous)):
            func_names = {
                name.lower()
                for name in (
                    getattr(node, "sql_name", lambda: "")(),
                    getattr(node, "name", "") or "",
                )
                if name
            }
            blocked_funcs = func_names & _DANGEROUS_FUNCTIONS
            if blocked_funcs:
                raise SQLGuardrailError(
                    f"Call to restricted PostgreSQL function '{sorted(blocked_funcs)[0]}' is prohibited."
                )

        if isinstance(node, exp.Table):
            schema_name = (node.db or "").strip('"').lower()
            if schema_name in _RESTRICTED_SCHEMAS:
                raise SQLGuardrailError(
                    f"Access to restricted schema '{schema_name}' is prohibited."
                )

    limit_node = ast.args.get("limit")
    if limit_node is None:
        ast = ast.limit(max_limit)
    elif isinstance(limit_node, exp.Limit):
        limit_val = _extract_limit_value(limit_node)
        if limit_val is None or limit_val > max_limit:
            ast.set("limit", exp.Limit(expression=exp.Literal.number(max_limit)))
        elif limit_val < 0:
            raise SQLGuardrailError("Negative LIMIT is invalid.")

    return ast.sql(dialect="postgres")
