import os
import shutil
from pathlib import Path

import psycopg
import pytest

pytestmark = pytest.mark.skipif(shutil.which("docker") is None, reason="docker CLI is not available")

MIGRATIONS = Path(__file__).resolve().parents[1] / "db" / "migrations"
APP_TABLES = (
    "users",
    "movies",
    "watchlist",
    "diary",
    "exclusions",
    "genre_preferences",
    "list_summaries",
    "list_memberships",
    "user_throttle",
)


@pytest.fixture(scope="module")
def postgres():
    try:
        from testcontainers.community.postgres import PostgresContainer
    except ImportError:
        pytest.skip("testcontainers is not installed")

    try:
        with PostgresContainer("postgres:16-alpine") as container:
            url = container.get_connection_url().replace("postgresql+psycopg2://", "postgresql://")
            with psycopg.connect(url) as conn:
                with conn.cursor() as cur:
                    cur.execute("create extension if not exists pgcrypto")
                    for role in ("anon", "authenticated", "service_role"):
                        cur.execute(f"do $$ begin if not exists (select from pg_roles where rolname = '{role}') then create role {role} nologin; end if; end $$;")
                    cur.execute("alter role service_role bypassrls")
                conn.commit()
                apply_migrations(conn)
            yield url, conn
    except Exception as exc:
        pytest.skip(f"Docker Postgres unavailable: {exc}")


def apply_migrations(conn):
    with conn.cursor() as cur:
        for path in sorted(MIGRATIONS.glob("*.sql")):
            cur.execute(path.read_text(encoding="utf-8"))
    conn.commit()


def test_migrations_apply_and_are_idempotent(postgres):
    url, _ = postgres
    with psycopg.connect(url) as conn:
        apply_migrations(conn)
        apply_migrations(conn)
        with conn.cursor() as cur:
            cur.execute("select table_name from information_schema.tables where table_schema = 'public'")
            tables = {row[0] for row in cur.fetchall()}
    assert set(APP_TABLES).issubset(tables)
    assert "keepalive_logs" in tables


def test_rls_enabled_and_forced_on_app_tables(postgres):
    url, _ = postgres
    with psycopg.connect(url) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "select c.relname, c.relrowsecurity, c.relforcerowsecurity "
                "from pg_class c join pg_namespace n on n.oid = c.relnamespace "
                "where n.nspname = 'public' and c.relkind = 'r'"
            )
            rls = {row[0]: (row[1], row[2]) for row in cur.fetchall()}
    for table in APP_TABLES:
        assert rls[table] == (True, True), table
    assert rls["keepalive_logs"][0] is True


def test_anon_and_authenticated_have_no_execute_on_rpcs(postgres):
    url, _ = postgres
    functions = (
        "public.exec_sql(text)",
        "public.keep_alive_ping()",
        "public.throttle_claim(text, text, double precision)",
        "public.throttle_release(text)",
        "public.replace_list_memberships_atomic(text, jsonb)",
        "public.deck_sample(text, text[], integer)",
        "public.discovery_sample(double precision, integer, integer)",
    )
    with psycopg.connect(url) as conn:
        with conn.cursor() as cur:
            for role in ("anon", "authenticated"):
                for function in functions:
                    cur.execute(
                        "select has_function_privilege(%s, %s, 'EXECUTE')",
                        (role, function),
                    )
                    assert cur.fetchone()[0] is False, (role, function)
            for function in functions:
                cur.execute(
                    "select has_function_privilege(%s, %s, 'EXECUTE')",
                    ("service_role", function),
                )
                assert cur.fetchone()[0] is True, function


def test_unique_constraints_exist(postgres):
    url, _ = postgres
    expected = {
        "users_letterboxd_username_key": "users",
        "uq_watchlist_user_movie": "watchlist",
        "uq_diary_user_movie": "diary",
        "uq_exclusions_user_movie": "exclusions",
        "uq_genre_pref_user_genre": "genre_preferences",
        "uq_list_membership": "list_memberships",
    }
    with psycopg.connect(url) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "select conname, c.relname from pg_constraint co "
                "join pg_class c on c.oid = co.conrelid "
                "join pg_namespace n on n.oid = c.relnamespace "
                "where n.nspname = 'public' and co.contype in ('u', 'p')"
            )
            constraints = dict(cur.fetchall())
    for name, table in expected.items():
        assert constraints.get(name) == table, (name, constraints.get(name))


def test_keepalive_anon_access_is_revoked(postgres):
    url, _ = postgres
    with psycopg.connect(url) as conn:
        with conn.cursor() as cur:
            cur.execute("select policyname from pg_policies where schemaname = 'public' and tablename = 'keepalive_logs'")
            policies = [row[0] for row in cur.fetchall()]
            for privilege in ("SELECT", "INSERT"):
                cur.execute(
                    "select has_table_privilege(%s, 'public.keepalive_logs', %s)",
                    ("anon", privilege),
                )
                assert cur.fetchone()[0] is False, privilege
    assert "Allow keepalive for all" not in policies
