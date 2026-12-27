import json
import os
import time

import pytest
from fastapi.testclient import TestClient

# Force mock scraper and in-memory store for all tests.
# Set Supabase vars to empty strings BEFORE importing app so that load_dotenv()
# inside app.py (which skips already-set vars) does not inject real credentials.
os.environ["SCRAPER_BACKEND"] = "mock"
os.environ.setdefault("MASTER_ENCRYPTION_KEY", "test-master-key-32-bytes-padding!")
os.environ["SUPABASE_URL"] = ""
os.environ["SUPABASE_SERVICE_ROLE_KEY"] = ""

from src.api.app import app
from src.api.resilience import exponential_backoff_seconds
from src.api.security import decrypt_session_cookie, encrypt_session_cookie


client = TestClient(app)

def _auth_headers(user: str) -> dict:
    """Fresh identity-bound token for a specific user (keeps per-test isolation)."""
    token = encrypt_session_cookie(
        json.dumps({"u": user, "c": "fake-cookie"}),
        os.environ["MASTER_ENCRYPTION_KEY"],
    )
    return {"X-Session-Token": token}

# New-format token (JSON payload) — exercises the identity binding guard.
# verified_user will be "testuser" when this token is decrypted.
_NEW_FORMAT_SESSION = encrypt_session_cookie(
    json.dumps({"u": "testuser", "c": "fake-cookie"}),
    os.environ["MASTER_ENCRYPTION_KEY"],
)
_NEW_FORMAT_HEADERS = {"X-Session-Token": _NEW_FORMAT_SESSION}
# Default identity-bound token used by tests that operate as "testuser".
_AUTH_HEADERS = _NEW_FORMAT_HEADERS


def test_encrypt_roundtrip():
    token = encrypt_session_cookie("session::abc", "test-master-key")
    plain = decrypt_session_cookie(token, "test-master-key")
    assert plain == "session::abc"


@pytest.mark.parametrize("table", ["watchlist", "diary"])
def test_extension_batch_failure_is_not_reported_as_success(monkeypatch, table):
    import src.api.app as app_module

    result = {"added": 0, "errors": ["bulk_insert_failed"], "missing_metadata": [], "total": 1}
    monkeypatch.setattr(app_module.store, f"batch_add_{table}", lambda *_: result)
    response = client.post(f"/api/extension/batch/{table}", headers=_NEW_FORMAT_HEADERS,
                           json={"user_id": "testuser", "slugs": ["film"], "page": 2, "total_pages": 3})
    assert response.status_code == 503
    assert response.json()["status"] == "error"
    assert response.json()["result"] == result


def test_auth_session_endpoint(monkeypatch):
    import src.api.app as app_module
    monkeypatch.setattr(app_module, "_extract_username_from_cookie", lambda cookie: "u")
    response = client.post("/auth/session", json={"username": "u", "session_cookie": "fake-session-value"})
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["encrypted_session_cookie"]


def test_register_ignores_supplied_username_without_valid_cookie(monkeypatch):
    import src.api.app as app_module

    def _reject(*args, **kwargs):
        raise RuntimeError("session_expired_or_invalid")

    monkeypatch.setattr(app_module, "_validate_letterboxd_session", _reject)
    response = client.post(
        "/api/extension/register",
        json={"letterboxd_session_cookie": "x", "username": "victim"},
    )
    assert response.status_code in {401, 422}
    assert "session_token" not in response.json()


def test_register_derives_username_server_side(monkeypatch):
    import src.api.app as app_module

    monkeypatch.setattr(app_module, "_validate_letterboxd_session", lambda *args, **kwargs: None)
    monkeypatch.setattr(app_module, "_extract_username_from_cookie", lambda *args, **kwargs: "derived")
    response = client.post(
        "/api/extension/register",
        json={"letterboxd_session_cookie": "x", "username": "attacker"},
    )
    assert response.status_code == 200
    assert response.json()["username"] == "derived"


def test_public_session_endpoint_and_swipes():
    # 1. Invalid username checks
    bad_res = client.post("/auth/public-session", json={"username": "bad user!"})
    assert bad_res.status_code == 400

    # 2. Valid username registration
    res = client.post("/auth/public-session", json={"username": "cinephile_99"})
    assert res.status_code == 200
    data = res.json()
    assert data["status"] == "ok"
    assert data["username"] == "cinephile_99"
    assert data["mode"] == "public"
    token = data["encrypted_session_cookie"]
    assert token

    headers = {"X-Session-Token": token}

    # 3. Public sync endpoint
    sync_res = client.post("/ingest/public-sync", headers=headers, json={"user_id": "cinephile_99"})
    assert sync_res.status_code == 200
    sync_data = sync_res.json()
    assert sync_data["status"] == "ok"
    assert sync_data["user_id"] == "cinephile_99"

    # 4. Sync status endpoint works with public user token
    status_res = client.get("/users/cinephile_99/sync-status", headers=headers)
    assert status_res.status_code == 200

    # 5. Swipe action works with public user token
    swipe_res = client.post(
        "/actions/swipe",
        headers=headers,
        json={"user_id": "cinephile_99", "movie_slug": "film-test-public", "action": "dismiss"}
    )
    assert swipe_res.status_code == 200
    assert swipe_res.json()["status"] == "accepted"


def test_profiles_and_discovery_deck():
    profiles = client.get("/discovery/profiles")
    assert profiles.status_code == 200
    assert "gold-standard" in profiles.json()["profiles"]

    client.post("/ingest/start", headers=_auth_headers("u1"), json={"user_id": "u1", "source": "trending", "depth_pages": 2})
    time.sleep(0.35)
    deck = client.get("/discovery/deck", params={"user_id": "u1", "profile": "gold-standard"})
    assert deck.status_code == 200
    assert isinstance(deck.json()["results"], list)


def test_discovery_details():
    client.post("/ingest/start", headers=_auth_headers("u2"), json={"user_id": "u2", "source": "trending", "depth_pages": 2})
    time.sleep(0.35)
    details = client.get("/discovery/details", params={"slug": "film-c"})
    assert details.status_code == 200
    assert "genres" in details.json()


def test_list_catalog_returns_mixed_lists():
    # Seed the store via the extension batch endpoint (mirrors real extension sync)
    seed = client.post(
        "/api/extension/batch/list-summaries",
        headers=_NEW_FORMAT_HEADERS,
        json={
            "lists": [
                {
                    "list_id": "letterboxd-official-top250",
                    "slug": "official-top250",
                    "url": "https://letterboxd.com/letterboxd/list/official-top250/",
                    "title": "Official Top 250",
                    "owner_name": "Letterboxd",
                    "owner_slug": "letterboxd",
                    "description": "Top 250 narrative films",
                    "film_count": 250,
                    "like_count": 50000,
                    "comment_count": 100,
                    "is_official": True,
                    "tags": ["official"],
                },
                {
                    "list_id": "someuser-hidden-gems",
                    "slug": "hidden-gems",
                    "url": "https://letterboxd.com/someuser/list/hidden-gems/",
                    "title": "Hidden Gems",
                    "owner_name": "someuser",
                    "owner_slug": "someuser",
                    "description": "Underrated films",
                    "film_count": 42,
                    "like_count": 300,
                    "comment_count": 5,
                    "is_official": False,
                    "tags": [],
                },
            ],
            "source": "popular",
        },
    )
    assert seed.status_code == 200

    response = client.get("/lists/catalog")
    assert response.status_code == 200
    payload = response.json()
    assert payload["results"]
    assert any(item["is_official"] for item in payload["results"])
    assert any(not item["is_official"] for item in payload["results"])


def test_extension_user_history_exports_watchlist_and_diary_sets():
    seed_watchlist = client.post(
        "/api/extension/batch/watchlist",
        headers=_NEW_FORMAT_HEADERS,
        json={
            "user_id": "testuser",
            "slugs": ["film-c", "film-d"],
        },
    )
    assert seed_watchlist.status_code == 200

    seed_diary = client.post(
        "/api/extension/batch/diary",
        headers=_NEW_FORMAT_HEADERS,
        json={
            "user_id": "testuser",
            "slugs": ["film-a"],
        },
    )
    assert seed_diary.status_code == 200

    response = client.get("/api/extension/user-history", headers=_NEW_FORMAT_HEADERS)
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["user_id"] == "testuser"
    assert "film-c" in body["watchlist_slugs"]
    assert "film-d" in body["watchlist_slugs"]
    assert "film-a" in body["diary_slugs"]


def test_extension_batch_movies_persists_lb_film_id():
    import src.api.app as app_module

    response = client.post(
        "/api/extension/batch/movies",
        headers=_NEW_FORMAT_HEADERS,
        json={
            "movies": [
                {
                    "slug": "film-lid",
                    "title": "Film With LID",
                    "poster_url": "https://example.com/poster.jpg",
                    "rating": 4.1,
                    "popularity": 101,
                    "genres": ["Drama"],
                    "synopsis": "x",
                    "cast": ["A", "B"],
                    "lb_film_id": "123456",
                }
            ]
        },
    )
    assert response.status_code == 200

    movie = app_module.store.get_movie("film-lid")
    assert movie is not None
    assert movie["lb_film_id"] == "123456"


def test_extension_movies_needing_backfill_works_without_supabase():
    import src.api.app as app_module

    app_module.store.upsert_movie({"slug": "needs-backfill", "title": "Needs Backfill"})
    response = client.get("/api/extension/movies-needing-backfill", headers=_NEW_FORMAT_HEADERS)

    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "ok"
    assert "needs-backfill" in payload["slugs"]


def test_extension_sync_status_clears_a_previous_error():
    import src.api.app as app_module

    app_module.store.set_ingest_error("testuser", {"code": "extension_error", "reason": "old"})
    response = client.post(
        "/api/extension/sync-status",
        headers=_NEW_FORMAT_HEADERS,
        json={"user_id": "testuser", "phase": "complete"},
    )

    assert response.status_code == 200
    assert app_module.store.get_ingest_error("testuser") is None


def _seed_official_best_picture():
    import src.api.app as app_module

    slugs = ["film-c", "film-d", "film-e", "film-a"]
    app_module.store.upsert_list_summary({
        "list_id": "official-best-picture",
        "slug": "official-best-picture",
        "url": "https://letterboxd.com/official/list/best-picture/",
        "title": "Oscar-winning films: Best Picture",
        "film_count": len(slugs),
        "is_official": True,
    })
    app_module.store.replace_list_memberships("official-best-picture", slugs)
    for slug in slugs:
        app_module.store.upsert_movie({"slug": slug, "title": slug})


def test_list_detail_returns_preview():
    _seed_official_best_picture()
    response = client.get("/lists/official-best-picture")
    assert response.status_code == 200
    payload = response.json()
    assert payload["list"]["list_id"] == "official-best-picture"
    assert isinstance(payload["movie_slugs"], list)
    assert isinstance(payload["preview"], list)


def test_list_deck_returns_movies():
    _seed_official_best_picture()
    response = client.get("/lists/official-best-picture/deck", params={"user_id": "list-user"})
    assert response.status_code == 200
    payload = response.json()
    assert payload["list"]["list_id"] == "official-best-picture"
    assert isinstance(payload["results"], list)
    assert payload["results"]


def test_store_failure_does_not_leak_exception_text(monkeypatch):
    import src.api.app as app_module

    _seed_official_best_picture()

    def boom(*args, **kwargs):
        raise RuntimeError("postgres://secret-host:5432 relation list_memberships missing")

    monkeypatch.setattr(app_module.store, "get_list_memberships", boom)
    response = client.get("/lists/official-best-picture/deck", params={"user_id": "list-user"})
    assert response.status_code == 500
    detail = response.json()["detail"]
    assert detail["code"] == "store_error"
    assert "secret-host" not in response.text
    assert "list_memberships" not in detail["reason"]


def test_discovery_deck_tolerates_invalid_movie_records(monkeypatch):
    import src.api.app as app_module

    app_module.store.upsert_movie({
        "slug": "broken-film",
        "title": "Broken Film",
        "poster_url": "",
        "rating": None,
        "popularity": None,
        "genres": None,
    })
    app_module.store.upsert_movie({
        "slug": "good-film",
        "title": "Good Film",
        "poster_url": "",
        "rating": 4.7,
        "popularity": 12,
        "genres": ["Drama"],
    })

    deck = client.get("/discovery/deck", params={"user_id": "deck-safe", "profile": "gold-standard"})
    assert deck.status_code == 200
    body = deck.json()
    assert isinstance(body["results"], list)
    assert any(movie["slug"] == "good-film" for movie in body["results"])
    assert body["meta"]["matched_count"] >= 1


def test_ingest_progress_returns_error_details(monkeypatch):
    import src.api.app as app_module

    def boom(*args, **kwargs):
        raise RuntimeError("upstream exploded")

    monkeypatch.setattr(app_module.scraper, "pull_source_slugs", boom)

    response = client.post(
        "/ingest/start",
        headers=_auth_headers("u-ingest-error"),
        json={"user_id": "u-ingest-error", "source": "trending", "depth_pages": 1},
    )
    assert response.status_code == 200

    time.sleep(0.15)
    progress = client.get("/ingest/progress", params={"user_id": "u-ingest-error"},
                          headers=_auth_headers("u-ingest-error"))
    assert progress.status_code == 200
    payload = progress.json()
    assert payload["progress"] == -1
    assert payload["error"]["code"] == "ingest_worker_failed"
    assert "upstream exploded" in payload["error"]["reason"]


def test_ingest_progress_requires_session():
    response = client.get("/ingest/progress", params={"user_id": "testuser"})
    assert response.status_code == 401


def test_ingest_progress_rejects_other_user_identity():
    response = client.get("/ingest/progress", params={"user_id": "victim"}, headers=_NEW_FORMAT_HEADERS)
    assert response.status_code == 403
    assert response.json()["code"] == "user_id_mismatch"


def test_ingest_progress_is_private_and_not_cached():
    response = client.get("/ingest/progress", params={"user_id": "testuser"}, headers=_NEW_FORMAT_HEADERS)
    assert response.status_code == 200
    assert "no-store" in response.headers["Cache-Control"]


def test_ingest_rate_limit():
    headers = _auth_headers("u-rate")
    first = client.post("/ingest/start", headers=headers, json={"user_id": "u-rate", "source": "trending", "depth_pages": 1})
    assert first.status_code == 200
    second = client.post("/ingest/start", headers=headers, json={"user_id": "u-rate", "source": "trending", "depth_pages": 1})
    assert second.status_code == 429


def test_swipe_has_sync_lock():
    headers = _auth_headers("u-lock")
    client.post("/ingest/start", headers=headers, json={"user_id": "u-lock", "source": "trending", "depth_pages": 2})
    time.sleep(0.35)

    payload = {"user_id": "u-lock", "movie_slug": "film-a", "action": "dismiss"}
    first = client.post("/actions/swipe", headers=headers, json=payload)
    assert first.status_code == 200

    second = client.post("/actions/swipe", headers=headers, json=payload)
    assert second.status_code == 429
    assert second.json()["code"] == "sync_lock"


def test_guarded_endpoints_reject_missing_token():
    """Mutating endpoints must return 422 when X-Session-Token header is absent."""
    r = client.post("/ingest/start", json={"user_id": "x", "source": "trending", "depth_pages": 1})
    assert r.status_code == 422

    r = client.post("/actions/swipe", json={"user_id": "x", "movie_slug": "film-a", "action": "dismiss"})
    assert r.status_code == 422


def test_guarded_endpoints_reject_invalid_token():
    """Mutating endpoints must return 401 when X-Session-Token is not decryptable."""
    bad_headers = {"X-Session-Token": "not-a-valid-token"}
    r = client.post("/ingest/start", headers=bad_headers, json={"user_id": "x", "source": "trending", "depth_pages": 1})
    assert r.status_code == 401


def test_expired_token_is_rejected():
    """Tokens older than the 30-day TTL must not authenticate."""
    from datetime import datetime, timedelta, timezone
    from cryptography.fernet import Fernet
    from fastapi import HTTPException
    from src.api.app import verify_session
    from src.api.security import _derive_fernet_key

    key = os.environ["MASTER_ENCRYPTION_KEY"]
    fernet = Fernet(_derive_fernet_key(key))
    stale_ts = (datetime.now(timezone.utc) - timedelta(days=31)).timestamp()
    payload = json.dumps({"u": "testuser", "c": "fake-cookie"}).encode("utf-8")
    expired = fernet.encrypt_at_time(payload, int(stale_ts)).decode("utf-8")

    with pytest.raises(HTTPException) as exc:
        verify_session(expired)
    assert exc.value.status_code == 401

    fresh = encrypt_session_cookie(payload.decode("utf-8"), key)
    assert verify_session(fresh) == "testuser"


def test_identity_binding_rejects_mismatched_user_id():
    """New-format token: user_id in body must match the username in the token."""
    r = client.post(
        "/ingest/start",
        headers=_NEW_FORMAT_HEADERS,
        json={"user_id": "other-user", "source": "trending", "depth_pages": 1},
    )
    assert r.status_code == 403
    assert r.json()["code"] == "user_id_mismatch"

    r = client.post(
        "/actions/swipe",
        headers=_NEW_FORMAT_HEADERS,
        json={"user_id": "other-user", "movie_slug": "film-a", "action": "dismiss"},
    )
    assert r.status_code == 403
    assert r.json()["code"] == "user_id_mismatch"


def test_identity_binding_passes_matching_user_id():
    """New-format token: matching user_id must be accepted."""
    r = client.post(
        "/ingest/start",
        headers=_NEW_FORMAT_HEADERS,
        json={"user_id": "testuser", "source": "trending", "depth_pages": 1},
    )
    assert r.status_code == 200
    assert r.json()["status"] in {"queued", "already_running"}


def test_old_format_token_is_rejected():
    """Legacy non-JSON tokens no longer authenticate."""
    legacy = encrypt_session_cookie("session::testuser", os.environ["MASTER_ENCRYPTION_KEY"])
    r = client.post(
        "/ingest/start",
        headers={"X-Session-Token": legacy},
        json={"user_id": "any-random-user", "source": "trending", "depth_pages": 1},
    )
    assert r.status_code == 401
    assert r.json()["code"] == "invalid_session"


def test_resilience_helpers():
    assert exponential_backoff_seconds(2, jitter=False) == 2.0


def test_error_envelope_exposes_detail_for_web_client():
    response = client.get("/lists/does-not-exist/deck", params={"user_id": "list-user"})
    assert response.status_code == 404
    payload = response.json()
    assert payload["code"] == "list_not_found"
    assert payload["detail"]["code"] == "list_not_found"
    assert not payload["message"].startswith("{")


def test_web_assets_reject_sibling_prefix_and_traversal(tmp_path, monkeypatch):
    import src.api.routers.web_assets as web_assets_module

    web = tmp_path / "web"
    web.mkdir()
    (web / "app.js").write_text("ok")
    sibling = tmp_path / "web-private"
    sibling.mkdir()
    (sibling / "secret.txt").write_text("TOP-SECRET-CONTENT")
    monkeypatch.setattr(web_assets_module, "_WEB_DIR", web)

    assert client.get("/web/app.js").text == "ok"
    for path in ("/web/../web-private/secret.txt", "/web/%2e%2e/web-private/secret.txt", "/web/missing.js"):
        response = client.get(path)
        assert response.status_code == 404, path
        assert "TOP-SECRET-CONTENT" not in response.text


def test_root_and_favicon_serve_web_assets():
    root = client.get("/")
    assert root.status_code == 200
    assert "text/html" in root.headers["content-type"]

    favicon = client.get("/favicon.ico")
    assert favicon.status_code == 200
    assert favicon.headers["content-type"].startswith("image/svg+xml")
