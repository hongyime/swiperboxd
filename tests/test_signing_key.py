"""Signing key derives from SUPABASE_SERVICE_ROLE_KEY; legacy/dev fallbacks."""

from src.api.security import (
    decrypt_session_cookie,
    encrypt_session_cookie,
    get_master_key,
)


def test_service_key_wins_over_legacy(monkeypatch):
    monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", "service-role-material")
    monkeypatch.setenv("MASTER_ENCRYPTION_KEY", "legacy-material")

    assert get_master_key() == "service-role-material"


def test_legacy_key_used_when_no_service_key(monkeypatch):
    monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", "")
    monkeypatch.setenv("MASTER_ENCRYPTION_KEY", "legacy-material")

    assert get_master_key() == "legacy-material"


def test_production_without_any_key_returns_none(monkeypatch):
    monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", "")
    monkeypatch.setenv("MASTER_ENCRYPTION_KEY", "")
    monkeypatch.setenv("APP_ENV", "production")

    assert get_master_key() is None


def test_dev_fallback_roundtrip(monkeypatch):
    monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", "")
    monkeypatch.setenv("MASTER_ENCRYPTION_KEY", "")
    monkeypatch.setenv("APP_ENV", "test")
    key = get_master_key()
    assert key is not None

    token = encrypt_session_cookie("cookie-value", key)

    assert decrypt_session_cookie(token, key) == "cookie-value"
