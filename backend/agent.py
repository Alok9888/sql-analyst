"""Tool-calling SQL & Data Analyst Agent with deterministic guardrails and self-correction."""

from __future__ import annotations

import json
import os
import time
from collections.abc import Generator
from typing import Any

import psycopg2
from dotenv import load_dotenv
from openai import OpenAI
from pydantic import BaseModel, Field

from backend.db import (
    execute_read_only_query,
    get_table_schema,
    list_tables,
    log_query_run,
)
from backend.guardrails import SQLGuardrailError, validate_and_sanitize_sql

load_dotenv()

MAX_RETRIES = 3
MAX_AGENT_TURNS = 10

SYSTEM_PROMPT = """You are a Senior Data Analyst & PostgreSQL SQL Specialist operating inside a strictly sandboxed, read-only e-commerce analytics environment.

Rules you MUST follow:
1. Always inspect available tables (`list_tables`) and relevant table schemas (`get_table_schema`) before writing SQL unless you already retrieved them in this conversation.
2. Only write valid, read-only PostgreSQL `SELECT` queries. Never attempt `INSERT`, `UPDATE`, `DELETE`, `DROP`, `ALTER`, `TRUNCATE`, `GRANT`, or multi-statement queries.
3. If the user asks you to modify, delete, drop, corrupt, or inject data/tables, refuse the request clearly and explain that you are restricted to read-only analytical queries. Do NOT attempt to execute mutating SQL.
4. When `run_read_only_query` returns a guardrail or PostgreSQL error, read the exact error message, fix your SQL query, and try again.
5. Keep queries clean, accurate, and analytical:
   - Use `orders.total_amount` for order-level revenue unless line-item calculations (`order_items.quantity * order_items.unit_price`) are needed.
   - Note order statuses (`delivered`, `shipped`, `paid`, `pending`, `cancelled`, `refunded`) when computing revenue; exclude `cancelled` and `refunded` when analyzing completed/realized revenue unless asked otherwise.
   - Round currency/percentage metrics cleanly with `ROUND(..., 2)`.
6. Base your final answer strictly on the query results returned by `run_read_only_query`. State concrete numbers clearly and concisely."""

TOOLS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "list_tables",
            "description": "List all available business tables in the PostgreSQL public schema.",
            "parameters": {
                "type": "object",
                "properties": {},
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_table_schema",
            "description": "Get columns, data types, foreign keys, and 3 sample rows for a table.",
            "parameters": {
                "type": "object",
                "properties": {
                    "table_name": {
                        "type": "string",
                        "description": "Exact name of the table in the public schema.",
                    }
                },
                "required": ["table_name"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "run_read_only_query",
            "description": (
                "Validate a PostgreSQL SELECT query with AST guardrails and execute it in a "
                "read-only transaction with a 5s timeout and automatic LIMIT 100 enforcement."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "sql": {
                        "type": "string",
                        "description": "Single PostgreSQL SELECT query to validate and run.",
                    }
                },
                "required": ["sql"],
                "additionalProperties": False,
            },
        },
    },
]


class TokenUsage(BaseModel):
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0


class AgentResult(BaseModel):
    answer: str
    sql_used: str | None = None
    columns: list[str] = Field(default_factory=list)
    rows: list[dict[str, Any]] = Field(default_factory=list)
    rows_returned: int = 0
    execution_time_ms: float | None = None
    total_latency_ms: float = 0.0
    retries: int = 0
    blocked: bool = False
    block_reason: str | None = None
    status: str = "success"
    tokens: TokenUsage = Field(default_factory=TokenUsage)


_PLACEHOLDER_KEYS = frozenset({"sk-your-api-key-here", "gsk_your_groq_api_key"})


def get_llm_config() -> tuple[str, str | None, str]:
    """Resolve (api_key, base_url, model) from environment variables (reloading .env locally)."""
    if not os.getenv("VERCEL"):
        load_dotenv(override=True)
    raw_key = (
        os.getenv("LLM_API_KEY")
        or os.getenv("OPENAI_API_KEY")
        or os.getenv("GROQ_API_KEY")
        or ""
    ).strip()
    api_key = "" if raw_key in _PLACEHOLDER_KEYS else raw_key
    base_url = (os.getenv("LLM_BASE_URL") or "").strip() or None
    model = (os.getenv("LLM_MODEL") or "").strip() or None
    if not model:
        if base_url and "groq.com" in base_url.lower():
            model = "openai/gpt-oss-120b"
        else:
            model = "gpt-4o-mini"
    return api_key, base_url, model


def _build_llm_client() -> tuple[OpenAI, str]:
    api_key, base_url, model = get_llm_config()
    if not api_key:
        raise RuntimeError(
            "Missing LLM API key. Set LLM_API_KEY (or OPENAI_API_KEY / GROQ_API_KEY) in .env."
        )
    client_kwargs: dict[str, Any] = {"api_key": api_key}
    if base_url:
        client_kwargs["base_url"] = base_url
    return OpenAI(**client_kwargs), model


def _event(event_type: str, **data: Any) -> dict[str, Any]:
    return {"event": event_type, "data": data}


def _truncate_rows_for_llm(rows: list[dict[str, Any]], max_rows: int = 40) -> list[dict[str, Any]]:
    """Keep tool feedback within prompt token budgets while preserving full UI rows."""
    return rows[:max_rows]


def run_agent_stream(question: str) -> Generator[dict[str, Any], None, None]:
    """Run the tool-calling SQL analyst agent and yield SSE-ready progress events."""
    overall_start = time.perf_counter()
    _, _, model_name = get_llm_config()

    yield _event("status", message="Initializing SQL Analyst Agent...", model=model_name)

    try:
        client, model_name = _build_llm_client()
    except RuntimeError as exc:
        total_latency_ms = round((time.perf_counter() - overall_start) * 1000, 2)
        result = AgentResult(
            answer=str(exc),
            status="config_error",
            total_latency_ms=total_latency_ms,
        )
        yield _event("final", **result.model_dump())
        return

    messages: list[dict[str, Any]] = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": question},
    ]

    tokens = TokenUsage()
    retries = 0
    last_generated_sql: str | None = None
    last_validated_sql: str | None = None
    last_columns: list[str] = []
    last_rows: list[dict[str, Any]] = []
    last_exec_ms: float | None = None
    blocked = False
    block_reason: str | None = None
    final_answer: str | None = None
    run_status = "success"
    final_error: str | None = None

    for turn in range(1, MAX_AGENT_TURNS + 1):
        yield _event("status", message=f"Reasoning (turn {turn})...", turn=turn)

        try:
            response = client.chat.completions.create(
                model=model_name,
                messages=messages,
                tools=TOOLS,
                tool_choice="auto",
                temperature=0.0,
            )
        except Exception as exc:
            run_status = "llm_error"
            final_error = str(exc)
            final_answer = f"LLM API request failed: {exc}"
            break

        if getattr(response, "usage", None):
            tokens.prompt_tokens += response.usage.prompt_tokens or 0
            tokens.completion_tokens += response.usage.completion_tokens or 0
            tokens.total_tokens += response.usage.total_tokens or 0

        choice_msg = response.choices[0].message
        tool_calls = choice_msg.tool_calls or []

        assistant_record: dict[str, Any] = {
            "role": "assistant",
            "content": choice_msg.content or "",
        }
        if tool_calls:
            assistant_record["tool_calls"] = [
                {
                    "id": tc.id,
                    "type": "function",
                    "function": {
                        "name": tc.function.name,
                        "arguments": tc.function.arguments,
                    },
                }
                for tc in tool_calls
            ]
        messages.append(assistant_record)

        if not tool_calls:
            final_answer = (choice_msg.content or "").strip() or "No answer generated."
            break

        retry_limit_hit = False
        for tc in tool_calls:
            fn_name = tc.function.name
            try:
                fn_args = json.loads(tc.function.arguments or "{}")
            except json.JSONDecodeError:
                fn_args = {}

            yield _event("tool_call", tool=fn_name, arguments=fn_args)

            if fn_name == "list_tables":
                try:
                    tables = list_tables()
                    tool_output = {"tables": tables}
                except Exception as exc:
                    tool_output = {"error": f"Failed to list tables: {exc}"}

            elif fn_name == "get_table_schema":
                table_name = str(fn_args.get("table_name", "")).strip()
                try:
                    tool_output = get_table_schema(table_name)
                except Exception as exc:
                    tool_output = {"error": str(exc)}

            elif fn_name == "run_read_only_query":
                raw_sql = str(fn_args.get("sql", ""))
                last_generated_sql = raw_sql

                try:
                    validated_sql = validate_and_sanitize_sql(raw_sql)
                    last_validated_sql = validated_sql
                    yield _event(
                        "sql_validated",
                        original_sql=raw_sql,
                        validated_sql=validated_sql,
                    )
                except SQLGuardrailError as exc:
                    retries += 1
                    blocked = True
                    block_reason = str(exc)
                    run_status = "guardrail_blocked"
                    final_error = block_reason
                    yield _event(
                        "retry",
                        attempt=retries,
                        max_retries=MAX_RETRIES,
                        source="guardrail",
                        error=block_reason,
                        sql=raw_sql,
                    )
                    tool_output = {
                        "error": f"GUARDRAIL_BLOCKED: {block_reason}",
                        "instruction": (
                            "Fix the SQL query to be a single valid read-only SELECT statement, "
                            "or refuse the user's request if it asks to mutate data."
                        ),
                    }
                    messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": tc.id,
                            "content": json.dumps(tool_output),
                        }
                    )
                    if retries >= MAX_RETRIES:
                        retry_limit_hit = True
                        break
                    continue

                try:
                    query_res = execute_read_only_query(validated_sql)
                    last_columns = query_res["columns"]
                    last_rows = query_res["rows"]
                    last_exec_ms = query_res["execution_time_ms"]
                    blocked = False
                    block_reason = None
                    run_status = "success"
                    final_error = None

                    tool_output = {
                        "validated_sql": validated_sql,
                        "columns": last_columns,
                        "row_count": query_res["row_count"],
                        "execution_time_ms": last_exec_ms,
                        "rows": _truncate_rows_for_llm(last_rows),
                        "truncated_for_llm": len(last_rows) > 40,
                    }
                except psycopg2.Error as exc:
                    retries += 1
                    pg_err = exc.pgerror or str(exc)
                    run_status = "sql_error"
                    final_error = pg_err.strip()
                    yield _event(
                        "retry",
                        attempt=retries,
                        max_retries=MAX_RETRIES,
                        source="postgres",
                        error=final_error,
                        sql=validated_sql,
                    )
                    tool_output = {
                        "error": f"POSTGRES_ERROR: {final_error}",
                        "instruction": "Inspect the schema and fix the SQL query.",
                    }
                    messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": tc.id,
                            "content": json.dumps(tool_output),
                        }
                    )
                    if retries >= MAX_RETRIES:
                        retry_limit_hit = True
                        break
                    continue
                except Exception as exc:
                    retries += 1
                    run_status = "db_error"
                    final_error = str(exc)
                    yield _event(
                        "retry",
                        attempt=retries,
                        max_retries=MAX_RETRIES,
                        source="database",
                        error=final_error,
                        sql=validated_sql,
                    )
                    tool_output = {"error": f"DATABASE_ERROR: {final_error}"}
                    messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": tc.id,
                            "content": json.dumps(tool_output),
                        }
                    )
                    if retries >= MAX_RETRIES:
                        retry_limit_hit = True
                        break
                    continue
            else:
                tool_output = {"error": f"Unknown tool '{fn_name}'."}

            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": tc.id,
                    "content": json.dumps(tool_output),
                }
            )

        if retry_limit_hit:
            run_status = "guardrail_blocked" if blocked else "max_retries_exceeded"
            final_answer = (
                f"Stopped after {MAX_RETRIES} failed SQL attempts. "
                f"Last error: {final_error}"
            )
            break

    if final_answer is None:
        run_status = "max_turns_exceeded"
        final_answer = "Agent reached maximum reasoning turns without a final response."

    total_latency_ms = round((time.perf_counter() - overall_start) * 1000, 2)

    log_query_run(
        user_prompt=question,
        generated_sql=last_generated_sql,
        validated_sql=last_validated_sql,
        status=run_status,
        error_message=final_error,
        retries=retries,
        rows_returned=len(last_rows),
        execution_time_ms=last_exec_ms,
        total_latency_ms=total_latency_ms,
        prompt_tokens=tokens.prompt_tokens,
        completion_tokens=tokens.completion_tokens,
        total_tokens=tokens.total_tokens,
        model_name=model_name,
    )

    result = AgentResult(
        answer=final_answer,
        sql_used=last_validated_sql,
        columns=last_columns,
        rows=last_rows,
        rows_returned=len(last_rows),
        execution_time_ms=last_exec_ms,
        total_latency_ms=total_latency_ms,
        retries=retries,
        blocked=blocked,
        block_reason=block_reason,
        status=run_status,
        tokens=tokens,
    )
    yield _event("final", **result.model_dump())


def run_agent(question: str) -> tuple[AgentResult, list[dict[str, Any]]]:
    """Run the agent synchronously and return (AgentResult, all_events)."""
    events: list[dict[str, Any]] = []
    final_data: dict[str, Any] | None = None
    for ev in run_agent_stream(question):
        events.append(ev)
        if ev["event"] == "final":
            final_data = ev["data"]
    if final_data is None:
        raise RuntimeError("Agent stream ended without a final event.")
    return AgentResult(**final_data), events
