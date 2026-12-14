"""POST /db/migrate runs in production behind CRON_SECRET, never a session."""

import os
import subprocess
import sys
from pathlib import Path

from fastapi.testclient import TestClient

from src.api.app import app
import src.api.routers.auth as auth_router

client = TestClient(app)


def test_migrate_without_bearer_is_forbidden(monkeypatch):
    monkeypatch.setenv("CRON_SECRET", "cronsecret")
    monkeypatch.setenv("APP_ENV", "production")

    response = client.post("/db/migrate")

    assert response.status_code == 403
    assert response.json()["code"] == "invalid_cron_secret"


def test_migrate_with_wrong_bearer_is_forbidden(monkeypatch):
    monkeypatch.setenv("CRON_SECRET", "cronsecret")
    monkeypatch.setenv("APP_ENV", "production")

    response = client.post(
        "/db/migrate", headers={"Authorization": "Bearer wrong"}
    )

    assert response.status_code == 403


def test_migrate_with_session_token_only_is_forbidden(monkeypatch):
    monkeypatch.setenv("CRON_SECRET", "cronsecret")
    monkeypatch.setenv("APP_ENV", "production")

    response = client.post(
        "/db/migrate", headers={"X-Session-Token": "anything"}
    )

    assert response.status_code == 403


def test_migrate_with_cron_secret_runs_in_production(monkeypatch):
    monkeypatch.setenv("CRON_SECRET", "cronsecret")
    monkeypatch.delenv("VERCEL_CRON_SECRET", raising=False)
    monkeypatch.setenv("APP_ENV", "production")
    calls = []
    monkeypatch.setattr(auth_router, "is_supabase_configured", lambda: True)
    monkeypatch.setattr(auth_router, "run_migrations", lambda: calls.append(True))

    response = client.post(
        "/db/migrate", headers={"Authorization": "Bearer cronsecret"}
    )

    assert response.status_code == 200
    assert calls == [True]


def test_migrate_without_configured_secret_is_server_error(monkeypatch):
    monkeypatch.delenv("CRON_SECRET", raising=False)
    monkeypatch.delenv("VERCEL_CRON_SECRET", raising=False)

    response = client.post(
        "/db/migrate", headers={"Authorization": "Bearer cronsecret"}
    )

    assert response.status_code == 500
    assert response.json()["code"] == "server_misconfigured"


def test_app_refuses_production_without_supabase():
    env = {
        **os.environ,
        "APP_ENV": "production",
        "SUPABASE_URL": "",
        "SUPABASE_SERVICE_ROLE_KEY": "",
        "SCRAPER_BACKEND": "mock",
        "PYTHON_DOTENV_DISABLED": "1",
        "PYTHONPATH": ".",
    }
    proc = subprocess.run(
        [sys.executable, "-c", "import src.api.app"],
        capture_output=True,
        text=True,
        env=env,
        cwd=Path(__file__).parent.parent,
        timeout=60,
    )

    assert proc.returncode != 0
    assert "refusing ephemeral InMemoryStore" in proc.stderr
