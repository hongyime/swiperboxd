import json
import os

import pytest
from fastapi.testclient import TestClient

import src.api.app as api_module
from src.api.security import encrypt_session_cookie
from src.api.store import InMemoryStore

MASTER_KEY = os.environ.get("MASTER_ENCRYPTION_KEY", "test-master-key-32-bytes-padding!")


class FakeScraper:
    def pull_rss_diary_slugs(self, username):
        assert username == "alice"
        return ["film-b"]

    def pull_watchlist_slugs(self, session_cookie, username=None, max_pages=5):
        assert username == "alice"
        return {"film-a"}

    def metadata_for_slugs(self, slugs):
        return []

    def discover_site_lists(self, query=None, page=1):
        return []


@pytest.fixture
def seeded_client(monkeypatch):
    store = InMemoryStore()
    store.upsert_list_summary({"list_id": "list-a", "title": "List A", "film_count": 3, "scraped_film_count": 3})
    store.replace_list_memberships("list-a", ["film-a", "film-b", "film-c", "film-d"])
    for slug in ("film-a", "film-b", "film-c", "film-d"):
        store.upsert_movie({"slug": slug, "title": slug.title(), "rating": 4.5, "popularity": 10, "genres": ["Drama"]})
    store.upsert_movie({"slug": "placeholder", "title": "Placeholder"})
    monkeypatch.setattr(api_module, "store", store)
    monkeypatch.setattr(api_module, "scraper", FakeScraper())
    with TestClient(api_module.app) as client:
        yield client, store


def auth_headers(username):
    token = encrypt_session_cookie(json.dumps({"u": username, "public": True}), MASTER_KEY)
    return {"X-Session-Token": token}


def test_public_onboarding_sync_status_swipe_and_deck(seeded_client):
    client, _ = seeded_client
    session = client.post("/auth/public-session", json={"username": "@alice"})
    assert session.status_code == 200
    token = session.json()["encrypted_session_cookie"]
    headers = {"X-Session-Token": token}

    synced = client.post("/ingest/public-sync", json={"user_id": "alice"}, headers=headers)
    assert synced.status_code == 200
    assert synced.json()["diary_added"] == 1
    assert synced.json()["watchlist_added"] == 1

    status = client.get("/users/alice/sync-status", headers=headers)
    assert status.status_code == 200
    assert status.json()["has_synced"] is True

    swipe = client.post("/actions/swipe", json={
        "user_id": "alice", "movie_slug": "film-d", "action": "watchlist",
    }, headers=headers)
    assert swipe.status_code == 200

    deck = client.get("/lists/list-a/deck", params={"user_id": "alice"})
    assert deck.status_code == 200
    slugs = {item["slug"] for item in deck.json()["results"]}
    assert "film-d" not in slugs
    assert "film-a" not in slugs
    assert "film-c" in slugs


def test_public_deck_falls_back_to_seen_catalog(seeded_client):
    client, store = seeded_client
    for slug in ("film-a", "film-b", "film-c", "film-d"):
        store.add_watchlist("alice", slug)
    fallback = client.get("/lists/list-a/deck", params={"user_id": "alice"})
    assert fallback.status_code == 200
    assert fallback.json()["results"] == []

    browse = client.get("/lists/list-a/deck", params={"user_id": "alice", "include_seen": "true"})
    assert browse.status_code == 200
    assert len(browse.json()["results"]) > 0


def test_extension_register_batch_status_and_backfill(seeded_client, monkeypatch):
    client, _ = seeded_client
    monkeypatch.setattr(api_module, "_validate_letterboxd_session", lambda *args, **kwargs: None)
    monkeypatch.setattr(api_module, "_extract_username_from_cookie", lambda *args, **kwargs: "bob")

    registered = client.post("/api/extension/register", json={
        "letterboxd_session_cookie": "fixture-cookie", "username": "ignored",
    })
    assert registered.status_code == 200
    headers = {"X-Session-Token": registered.json()["session_token"]}

    batch = client.post("/api/extension/batch/watchlist", json={
        "user_id": "bob", "slugs": ["film-a", "film-b"], "page": 1, "total_pages": 1,
    }, headers=headers)
    assert batch.status_code == 200

    status = client.post("/api/extension/sync-status", json={
        "user_id": "bob", "phase": "complete", "slugs_found": 2,
    }, headers=headers)
    assert status.status_code == 200
    assert status.json()["progress"] == 100

    backfill = client.get("/api/extension/movies-needing-backfill", params={"limit": 10, "mode": "core"}, headers=headers)
    assert backfill.status_code == 200
    assert "placeholder" in backfill.json()["slugs"]

    metadata = client.post("/api/extension/batch/movies", json={"movies": [
        {"slug": "placeholder", "title": "Placeholder", "poster_url": "https://example.test/p.jpg", "lb_film_id": "99"}
    ]}, headers=headers)
    assert metadata.status_code == 200
    assert metadata.json()["stored"] == 1

    after = client.get("/api/extension/movies-needing-backfill", params={"limit": 10, "mode": "core"}, headers=headers)
    assert "placeholder" not in after.json()["slugs"]


def test_identity_mismatch_is_rejected(seeded_client):
    client, _ = seeded_client
    response = client.post("/api/extension/batch/watchlist", json={
        "user_id": "someone-else", "slugs": ["film-a"],
    }, headers=auth_headers("alice"))
    assert response.status_code == 403
