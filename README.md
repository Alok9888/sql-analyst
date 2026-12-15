# Sandboxed SQL & Data Analyst Agent

A production-grade, read-only PostgreSQL data analyst agent built with **Python 3.11+**, **FastAPI (SSE streaming)**, **`sqlglot` AST guardrails**, and **OpenAI / Groq** function calling.

---

## Architecture Overview

```mermaid
flowchart LR
    UI["Dark-Mode Web UI (static/index.html)"] -->|POST /api/analyze (SSE)| API["FastAPI Server (backend/main.py)"]
    API --> Agent["Self-Correcting Agent Loop (backend/agent.py)"]
    Agent -->|1. Inspect Schema| DB[(PostgreSQL 16)]
    Agent -->|2. Validate SQL| Guard["sqlglot AST Guardrails (backend/guardrails.py)"]
    Guard -->|Rejected / Rewrite| Agent
    Guard -->|Single SELECT + LIMIT 100| RO["Read-Only Role: analyst_ro (5s timeout)"]
    RO --> DB
    Agent -->|Observability| Logs["telemetry.query_logs"]
```

### Defense-in-Depth Security Layers
1. **AST Validation (`backend/guardrails.py`)**: Every LLM-generated query is parsed into a PostgreSQL AST via `sqlglot`. Only a single `SELECT` (or set op `UNION`/`INTERSECT`/`EXCEPT`) is allowed. `INSERT`, `UPDATE`, `DELETE`, `DROP`, `ALTER`, `TRUNCATE`, `GRANT`, `SELECT ... INTO`, `FOR UPDATE`, stacked multi-statements, dangerous functions (`pg_sleep`, `pg_read_file`, `dblink`), and `telemetry`/`pg_catalog` schema access are deterministically blocked.
2. **Automatic Row Cap**: Injects `LIMIT 100` if omitted, and clamps any `LIMIT > 100` down to `100`.
3. **Database Role Isolation (`db/init.sql`)**: The agent executes queries strictly as `analyst_ro` with `SELECT`-only privileges on `public`, `default_transaction_read_only = on`, `statement_timeout = '5s'`, and zero access to `telemetry.query_logs`.
4. **Self-Correction Loop (`backend/agent.py`)**: Any `sqlglot` rejection or PostgreSQL error is fed back to the LLM to self-correct, capped at **3 retries**.

---

## Quickstart (2 Commands)

1. Configure your environment variables:
   ```bash
   cp .env.example .env
   # Add your LLM_API_KEY (and optional LLM_BASE_URL for Groq) in .env
   ```

2. Install dependencies (Python 3.11+):
   ```bash
   pip install -r requirements.txt
   ```

3. **Run in 2 commands**:
   ```bash
   docker compose up -d
   uvicorn backend.main:app --reload
   ```
   Open [http://localhost:8000](http://localhost:8000) in your browser.

---

## Database Schema (Pre-Seeded Deterministic Dataset)

`db/init.sql` seeds deterministic data on container startup:
- `public.users` (60 rows): `id`, `full_name`, `email`, `country`, `city`, `signup_date`, `tier` (`free`, `plus`, `vip`)
- `public.products` (60 rows): `id`, `sku`, `name`, `category`, `unit_price`, `unit_cost`, `stock_quantity`, `rating`, `is_active`
- `public.orders` (200 rows): `id`, `user_id`, `order_date`, `status`, `payment_method`, `discount_amount`, `total_amount`
- `public.order_items` (400 rows): `id`, `order_id`, `product_id`, `quantity`, `unit_price`
- `telemetry.query_logs`: Prompt, SQL, latency, retries, and token accounting per run

---

## Streaming API (`POST /api/analyze`)

Streams Server-Sent Events (SSE) with event types:
- `status` — Agent reasoning turn updates
- `tool_call` — Tool invocation (`list_tables`, `get_table_schema`, `run_read_only_query`)
- `sql_validated` — AST-sanitized SQL ready for execution
- `retry` — Guardrail or Postgres error fed back to the LLM (max 3)
- `final` — Structured `AgentResult` (`answer`, `sql_used`, `columns`, `rows`, `rows_returned`, `execution_time_ms`, `total_latency_ms`, `retries`, `tokens`)

---

## Tests & Offline Evaluations

Run unit tests for the `sqlglot` AST guardrails:
```bash
pytest tests/test_guardrails.py -v
```

Run the 15-case evaluation suite (10 analytical queries + 5 adversarial injection prompts):
```bash
# Offline AST guardrail verification (no DB or API key needed):
python evals/run_evals.py --guardrails-only

# Full end-to-end eval against Postgres + LLM:
python evals/run_evals.py
```
