"""Coverage for guest sessions, write-back events, enrichment, and packaging."""

from __future__ import annotations

import io
import json
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import src.api.app as api_module
from src.api.security import encrypt_session_cookie
from src.api.store import InMemoryStore

MASTER_KEY = "unit-test-master-key"
VERSION_FILE = Path(__file__).resolve().parents[1] / "extension" / "manifest.json"


def _token(username: str) -> str:
    return encrypt_session_cookie(json.dumps({"u": username}), MASTER_KEY)


@pytest.fixture
def store(monkeypatch) -> InMemoryStore:
    monkeypatch.setenv("MASTER_ENCRYPTION_KEY", MASTER_KEY)
    instance = InMemoryStore()
    monkeypatch.setattr(api_module, "store", instance)
    return instance


@pytest.fixture
def client(store):
    with TestClient(api_module.app) as test_client:
        yield test_client


class _FakeScraper:
    def __init__(self, movies=None):
        self.movies = movies or []
        self.diary_slugs: list[str] = []
        self.watchlist_slugs: list[str] = []

    def pull_rss_diary_slugs(self, _username):
        return list(self.diary_slugs)

    def pull_watchlist_slugs(self, _cookie, username=None):
        return set(self.watchlist_slugs)

    def metadata_for_slugs(self, _slugs):
        return list(self.movies)


class _FakeMovie:
    def __init__(self, slug: str):
        self.slug = slug
        self.title = slug.replace("-", " ").title()
        self.synopsis = "A test synopsis"
        self.poster_url = "https://example.test/poster.jpg"


def test_guest_session_swipe_and_merge(client, store):
    guest = client.post("/auth/guest-session").json()
    assert guest["status"] == "ok"
    assert guest["mode"] == "guest"
    guest_id = guest["username"]
    guest_token = guest["encrypted_session_cookie"]

    swipe = client.post(
        "/actions/swipe",
        json={"user_id": guest_id, "movie_slug": "film-x", "action": "watchlist"},
        headers={"X-Session-Token": guest_token},
    )
    assert swipe.status_code == 200
    assert "film-x" in store.get_watchlist(guest_id)

    target_token = _token("real_user")
    merged = client.post(
        "/auth/merge-guest",
        json={"guest_id": guest_id, "guest_token": guest_token},
        headers={"X-Session-Token": target_token},
    )
    assert merged.status_code == 200
    assert merged.json()["watchlist"] == 1
    assert "film-x" in store.get_watchlist("real_user")
    assert store.get_watchlist(guest_id) == set()


def test_merge_guest_rejects_a_mismatched_guest_token(client):
    guest = client.post("/auth/guest-session").json()
    other = client.post("/auth/guest-session").json()
    response = client.post(
        "/auth/merge-guest",
        json={"guest_id": guest["username"], "guest_token": other["encrypted_session_cookie"]},
        headers={"X-Session-Token": _token("real_user")},
    )
    assert response.status_code == 403


def test_writeback_events_accumulate_attempts(client, store):
    headers = {"X-Session-Token": _token("writer")}
    body = {
        "user_id": "writer",
        "movie_slug": "film-x",
        "action": "watchlist",
        "status": "synced",
        "extension_version": "0.2.0",
    }
    first = client.post("/actions/writeback", json=body, headers=headers)
    assert first.status_code == 200
    assert first.json()["event"]["attempts"] == 1

    second = client.post("/actions/writeback", json={**body, "status": "failed", "error": "boom"}, headers=headers)
    assert second.status_code == 200
    event = second.json()["event"]
    assert event["attempts"] == 2
    assert event["status"] == "failed"
    assert event["error"] == "boom"
    assert store.get_writeback("writer", "film-x", "watchlist")["attempts"] == 2


def test_enrich_returns_movie_and_rejects_unknown_slug(client, monkeypatch):
    fake = _FakeScraper(movies=[_FakeMovie("film-y")])
    monkeypatch.setattr(api_module, "scraper", fake)

    headers = {"X-Session-Token": _token("enricher")}
    response = client.post("/movies/film-y/enrich", headers=headers)
    assert response.status_code == 200
    assert response.json()["movie"]["slug"] == "film-y"

    fake.movies = []
    missing = client.post(
        "/movies/not-real/enrich",
        headers={"X-Session-Token": _token("other_enricher")},
    )
    assert missing.status_code == 404


def test_public_sync_uses_source_username(client, monkeypatch):
    fake = _FakeScraper()
    fake.diary_slugs = ["diary-film"]
    fake.watchlist_slugs = ["watch-film"]
    monkeypatch.setattr(api_module, "scraper", fake)

    guest = client.post("/auth/guest-session").json()
    response = client.post(
        "/ingest/public-sync",
        json={
            "user_id": guest["username"],
            "source_username": "letterboxd_user",
        },
        headers={"X-Session-Token": guest["encrypted_session_cookie"]},
    )
    assert response.status_code == 200
    payload = response.json()
    assert payload["source_username"] == "letterboxd_user"
    assert payload["diary_added"] == 1
    assert payload["watchlist_added"] == 1


def test_install_page_version_and_extension_zip(client):
    page = client.get("/install")
    assert page.status_code == 200
    assert "Install Swiperboxd Sync" in page.text

    version = client.get("/extension/version.json")
    assert version.status_code == 200
    assert version.json()["version"] == json.loads(VERSION_FILE.read_text())["version"]

    archive = client.get("/downloads/swiperboxd-sync.zip")
    assert archive.status_code == 200
    with zipfile.ZipFile(io.BytesIO(archive.content)) as bundle:
        assert "manifest.json" in bundle.namelist()


def test_store_merge_guest_and_sync_cursor():
    store = InMemoryStore()
    store.add_watchlist("guest_1", "film-a")
    store.add_diary("guest_1", "film-b")
    store.save_user_session("guest_1", "encrypted")
    store.add_exclusion("guest_1", "film-c")

    counts = store.merge_guest("guest_1", "real")
    assert counts == {"watchlist": 1, "diary": 1, "exclusions": 1}
    assert store.get_watchlist("guest_1") == set()
    assert store.get_all_user_sessions() == []

    store.save_user_session("alpha", "a")
    store.save_user_session("beta", "b")
    due = store.get_users_due_for_sync(limit=1)
    assert len(due) == 1
    store.mark_user_synced(due[0]["username"])
    remaining = store.get_users_due_for_sync(limit=2)
    assert len(remaining) == 2
    assert remaining[0]["username"] != due[0]["username"]
