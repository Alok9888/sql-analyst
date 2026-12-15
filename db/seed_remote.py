"""Idempotent schema initializer and deterministic seed loader for remote PostgreSQL (e.g. Neon)."""

from __future__ import annotations

import os
from pathlib import Path

import psycopg2
from dotenv import load_dotenv

REPO_ROOT = Path(__file__).resolve().parent.parent
INIT_SQL_PATH = REPO_ROOT / "db" / "init.sql"


def _resolve_target_url() -> str:
    for env_file in (".env.local", ".env"):
        candidate = REPO_ROOT / env_file
        if candidate.exists():
            load_dotenv(candidate, override=False)

    url = (
        os.getenv("DATABASE_URL_UNPOOLED")
        or os.getenv("DATABASE_ADMIN_URL")
        or os.getenv("DATABASE_URL")
        or os.getenv("POSTGRES_URL")
    )
    if not url:
        raise RuntimeError(
            "No remote database URL found. Set DATABASE_URL_UNPOOLED, DATABASE_URL, or POSTGRES_URL in .env.local."
        )
    return url


def seed_remote_database() -> None:
    db_url = _resolve_target_url()
    full_sql = INIT_SQL_PATH.read_text(encoding="utf-8")

    # Split at section 3 (seed inserts) and section 4 (local Docker role setup)
    seed_marker = "-- 3. Deterministic Seed Data"
    role_marker = "-- 4. Least-Privilege Read-Only Role"

    if seed_marker not in full_sql or role_marker not in full_sql:
        raise RuntimeError("db/init.sql missing expected section markers.")

    schema_sql = full_sql.split(seed_marker, 1)[0]
    seed_sql = full_sql.split(seed_marker, 1)[1].split(role_marker, 1)[0]

    with psycopg2.connect(db_url, connect_timeout=15) as conn:
        with conn.cursor() as cur:
            cur.execute(schema_sql)
            cur.execute("SELECT COUNT(*) FROM public.users;")
            existing_users = cur.fetchone()[0]

            if existing_users == 0:
                cur.execute(seed_sql)
                print("Seeded users (60), products (60), orders (200), and order_items (401).")
            else:
                print(f"Database already seeded ({existing_users} users found); skipping duplicate seed.")

        conn.commit()


if __name__ == "__main__":
    seed_remote_database()
