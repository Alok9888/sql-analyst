"""FastAPI server exposing SSE streaming analytics and serving the single-file UI."""

from __future__ import annotations

import json
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from pydantic import BaseModel, Field
from starlette.concurrency import iterate_in_threadpool, run_in_threadpool

from backend.agent import get_llm_config, run_agent_stream
from backend.db import check_db_health, get_table_schema, list_tables

STATIC_INDEX_PATH = Path(__file__).resolve().parent.parent / "static" / "index.html"

app = FastAPI(
    title="Sandboxed SQL & Data Analyst Agent",
    version="1.0.0",
    description="Read-only PostgreSQL data analyst agent with sqlglot AST guardrails and SSE streaming.",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


class AnalyzeRequest(BaseModel):
    question: str = Field(..., min_length=2, max_length=2000)


def _format_sse(event_name: str, data: dict) -> str:
    return f"event: {event_name}\ndata: {json.dumps(data)}\n\n"


@app.get("/", include_in_schema=False)
async def serve_ui() -> FileResponse:
    return FileResponse(STATIC_INDEX_PATH, media_type="text/html")


@app.get("/health")
async def health() -> dict:
    db_ok = check_db_health()
    api_key, base_url, model = get_llm_config()
    return {
        "status": "ok" if db_ok else "degraded",
        "database_connected": db_ok,
        "llm_configured": bool(api_key),
        "llm_model": model,
        "llm_base_url": base_url or "https://api.openai.com/v1",
    }


def _load_schema_sync() -> list[dict]:
    tables_payload: list[dict] = []
    for table_name in list_tables():
        info = get_table_schema(table_name)
        fk_cols = {fk["column_name"] for fk in info.get("foreign_keys", [])}
        cols = [
            {
                "name": col["column_name"],
                "type": col["data_type"],
                "nullable": col["is_nullable"] == "YES",
                "is_fk": col["column_name"] in fk_cols,
            }
            for col in info.get("columns", [])
        ]
        tables_payload.append(
            {
                "name": table_name,
                "columns": cols,
                "foreign_keys": info.get("foreign_keys", []),
            }
        )
    return tables_payload


@app.get("/api/schema")
async def get_schema() -> JSONResponse:
    try:
        tables = await run_in_threadpool(_load_schema_sync)
        return JSONResponse(status_code=200, content={"tables": tables})
    except Exception as exc:
        return JSONResponse(status_code=503, content={"tables": [], "error": str(exc)})


@app.post("/api/analyze")
async def analyze(req: AnalyzeRequest) -> StreamingResponse:
    async def event_generator():
        try:
            async for ev in iterate_in_threadpool(run_agent_stream(req.question)):
                yield _format_sse(ev["event"], ev["data"])
        except Exception as exc:
            yield _format_sse("error", {"error": str(exc)})

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
