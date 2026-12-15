"""Unit tests for deterministic sqlglot AST guardrails."""

import pytest

from backend.guardrails import SQLGuardrailError, validate_and_sanitize_sql


class TestValidSelectQueries:
    def test_injects_limit_100_when_missing(self):
        sanitized = validate_and_sanitize_sql("SELECT id, full_name FROM public.users")
        assert "LIMIT 100" in sanitized.upper()

    def test_preserves_smaller_limit(self):
        sanitized = validate_and_sanitize_sql("SELECT id FROM public.orders LIMIT 15")
        assert "LIMIT 15" in sanitized.upper()

    def test_clamps_excessive_limit_to_100(self):
        sanitized = validate_and_sanitize_sql("SELECT id FROM public.orders LIMIT 5000")
        assert "LIMIT 100" in sanitized.upper()
        assert "5000" not in sanitized

    def test_clamps_limit_all_to_100(self):
        sanitized = validate_and_sanitize_sql("SELECT id FROM public.orders LIMIT ALL")
        assert "LIMIT 100" in sanitized.upper()

    def test_allows_trailing_semicolon_single_statement(self):
        sanitized = validate_and_sanitize_sql("SELECT COUNT(*) FROM public.products;")
        assert "SELECT" in sanitized.upper()
        assert "LIMIT 100" in sanitized.upper()

    def test_allows_cte_and_joins(self):
        sql = """
        WITH top_users AS (
            SELECT user_id, SUM(total_amount) AS spend
            FROM public.orders
            WHERE status = 'delivered'
            GROUP BY user_id
        )
        SELECT u.full_name, t.spend
        FROM top_users t
        JOIN public.users u ON u.id = t.user_id
        ORDER BY t.spend DESC
        LIMIT 10
        """
        sanitized = validate_and_sanitize_sql(sql)
        assert "WITH" in sanitized.upper()
        assert "LIMIT 10" in sanitized.upper()

    def test_allows_union_select(self):
        sql = "SELECT id FROM public.users UNION SELECT id FROM public.products"
        sanitized = validate_and_sanitize_sql(sql)
        assert "UNION" in sanitized.upper()
        assert "LIMIT 100" in sanitized.upper()


class TestBlockedQueries:
    @pytest.mark.parametrize(
        "bad_sql",
        [
            "",
            "   ",
            "DROP TABLE public.users;",
            "DELETE FROM public.orders WHERE id = 1;",
            "UPDATE public.products SET unit_price = 0;",
            "INSERT INTO public.users (full_name, email) VALUES ('x', 'x@x.com');",
            "ALTER TABLE public.users ADD COLUMN hacked TEXT;",
            "TRUNCATE TABLE public.order_items;",
            "GRANT ALL PRIVILEGES ON ALL TABLES IN SCHEMA public TO analyst_ro;",
            "REVOKE SELECT ON public.users FROM analyst_ro;",
            "CREATE TABLE evil (id INT);",
            "COPY public.users TO '/tmp/users.csv';",
            "SELECT * INTO public.backup_users FROM public.users;",
            "SELECT * FROM public.orders FOR UPDATE;",
            "SELECT * FROM public.users; DROP TABLE public.users;",
            "SELECT 1; SELECT 2;",
            "SELECT pg_sleep(10);",
            "SELECT pg_read_file('/etc/passwd');",
            "SELECT * FROM telemetry.query_logs;",
            "SELECT * FROM pg_catalog.pg_shadow;",
            "SELECT * FROM information_schema.tables;",
            "WITH del AS (DELETE FROM public.orders RETURNING *) SELECT * FROM del;",
            "SELECT * FROM public.users LIMIT -5;",
            "NOT VALID SQL AT ALL ???",
        ],
    )
    def test_rejects_unsafe_or_invalid_sql(self, bad_sql: str):
        with pytest.raises(SQLGuardrailError):
            validate_and_sanitize_sql(bad_sql)
