from unittest.mock import MagicMock, patch

import pytest

from src.api.database import get_supabase_client


@pytest.fixture(autouse=True)
def _clear_client_cache():
    get_supabase_client.cache_clear()
    yield
    get_supabase_client.cache_clear()


def test_get_supabase_client_requires_both_env_vars(monkeypatch):
    monkeypatch.delenv("SUPABASE_URL", raising=False)
    monkeypatch.delenv("SUPABASE_SERVICE_ROLE_KEY", raising=False)
    with pytest.raises(ValueError, match="must be set"):
        get_supabase_client()

    monkeypatch.setenv("SUPABASE_URL", "https://example.supabase.co")
    with pytest.raises(ValueError, match="must be set"):
        get_supabase_client()


def test_get_supabase_client_uses_service_role_key_and_caches(monkeypatch):
    monkeypatch.setenv("SUPABASE_URL", "https://example.supabase.co")
    monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", "test-service-role-key")
    fake_client = MagicMock()
    with patch("supabase.create_client", return_value=fake_client) as create_client:
        assert get_supabase_client() is fake_client
        assert get_supabase_client() is fake_client
    create_client.assert_called_once_with(
        "https://example.supabase.co", "test-service-role-key"
    )
