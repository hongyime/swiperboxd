"""Guardrails for migration 001: PostgreSQL has no CREATE POLICY IF NOT EXISTS."""

from pathlib import Path

MIGRATION = Path(__file__).parent.parent / "db" / "migrations" / "001_keepalive_rpc.sql"


def test_migration_001_uses_idempotent_create_policy():
    sql = MIGRATION.read_text()
    lowered = sql.lower()

    assert "create policy if not exists" not in lowered
    assert "do $$" in lowered
    assert "pg_policies" in lowered
    assert 'create policy "allow keepalive for all"' in lowered
    assert "grant select, insert on public.keepalive_logs to anon" in lowered
    assert "keep_alive_ping" in lowered


def test_migration_008_revokes_anon_keepalive_access():
    sql = (MIGRATION.parent / "008_harden_keepalive.sql").read_text().lower()

    assert "revoke execute on function public.keep_alive_ping() from public, anon, authenticated" in sql
    assert "drop policy if exists \"allow keepalive for all\" on public.keepalive_logs" in sql
    assert "revoke select, insert on public.keepalive_logs from anon, authenticated" in sql
    assert "grant execute on function public.keep_alive_ping() to service_role" in sql
