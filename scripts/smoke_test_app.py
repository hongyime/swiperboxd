from __future__ import annotations

import json
import os
import time

from fastapi.testclient import TestClient

from src.api.app import app
from src.api.security import encrypt_session_cookie, get_master_key


def _require_env(name: str) -> str:
    value = os.getenv(name, "").strip()
    if not value:
        raise RuntimeError(f"missing_env:{name}")
    return value


def _require_signing_key() -> str:
    key = get_master_key()
    if not key:
        raise RuntimeError("missing_env:SUPABASE_SERVICE_ROLE_KEY")
    return key


def _ingest_headers(user_id: str, signing_key: str) -> dict[str, str]:
    token = encrypt_session_cookie(json.dumps({"u": user_id, "c": "smoke"}), signing_key)
    return {"X-Session-Token": token}


def main() -> int:
    # Requires a pre-obtained Letterboxd session cookie (letterboxd.user.CURRENT from browser DevTools).
    user = os.getenv("TEST_TARGET_USERNAME") or os.getenv("LETTERBOXD_USERNAME")
    session_cookie = os.getenv("TEST_SESSION_COOKIE") or os.getenv("LETTERBOXD_SESSION_COOKIE")
    if not user or not session_cookie:
        print("ERROR missing TEST_TARGET_USERNAME + TEST_SESSION_COOKIE (or LETTERBOXD_USERNAME + LETTERBOXD_SESSION_COOKIE)")
        return 1

    signing_key = _require_signing_key()

    client = TestClient(app)

    health = client.get("/health")
    assert health.status_code == 200, health.text

    profiles = client.get("/discovery/profiles")
    assert profiles.status_code == 200, profiles.text

    user_id = "smoke-user"
    ingest_headers = _ingest_headers(user_id, signing_key)
    ingest = client.post("/ingest/start", json={"user_id": user_id, "source": "trending", "depth_pages": 2})
    assert ingest.status_code == 200, ingest.text
    deadline = time.time() + 3
    while time.time() < deadline:
        progress = client.get("/ingest/progress", params={"user_id": user_id}, headers=ingest_headers)
        assert progress.status_code == 200, progress.text
        payload = progress.json()
        if payload.get("progress") == 100 and not payload.get("running"):
            break
        time.sleep(0.1)

    deck = client.get("/discovery/deck", params={"user_id": user_id, "profile": "gold-standard"})
    assert deck.status_code == 200, deck.text
    results = deck.json().get("results")
    assert isinstance(results, list)
    if results:
        details = client.get("/discovery/details", params={"slug": results[0]["slug"]})
        assert details.status_code == 200, details.text
    else:
        print("WARN discovery/deck returned no results for current scraper backend")

    auth = client.post("/auth/session", json={"username": user, "session_cookie": session_cookie})
    if auth.status_code == 200:
        print("OK auth/session succeeded")
        return 0

    print(f"WARN auth/session failed status={auth.status_code} body={auth.text}")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
