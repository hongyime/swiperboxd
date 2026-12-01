import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import src.api.app as api_module
from src.api.store import InMemoryStore

SNAPSHOT = Path(__file__).parent / "fixtures" / "openapi.json"


def test_openapi_schema_matches_snapshot():
    expected = SNAPSHOT.read_text()
    actual = json.dumps(api_module.app.openapi(), indent=2, sort_keys=True) + "\n"
    assert actual == expected


@pytest.fixture
def client(monkeypatch):
    store = InMemoryStore()
    store.upsert_list_summary({"list_id": "list-a", "title": "List A", "film_count": 1})
    store.replace_list_memberships("list-a", ["film-a"])
    store.upsert_movie({"slug": "film-a", "title": "Film A", "rating": 4.5})
    monkeypatch.setattr(api_module, "store", store)
    with TestClient(api_module.app) as test_client:
        yield test_client


def test_public_response_shapes(client):
    assert client.get("/health").json() == {"status": "ok", "app": "swiperboxd", "store": "InMemoryStore"}
    assert client.get("/discovery/profiles").json()["profiles"] == ["gold-standard", "hidden-gems", "fresh-picks"]
    catalog = client.get("/lists/catalog").json()
    assert catalog["status"] == "ok"
    assert catalog["results"][0]["list_id"] == "list-a"
    assert "is_ready" in catalog["results"][0]


def test_error_shapes(client):
    missing = client.get("/lists/does-not-exist")
    assert missing.status_code == 404
    assert missing.json()["status"] == "error"
    assert missing.json()["code"] == "list_not_found"
    assert missing.json()["path"] == "/lists/does-not-exist"

    invalid = client.get("/lists/catalog", params={"page": 0})
    assert invalid.status_code == 422
    assert "detail" in invalid.json()


def test_guarded_endpoints_reject_missing_token(client):
    response = client.post("/api/extension/batch/watchlist", json={"user_id": "u", "slugs": []})
    assert response.status_code in (401, 422)
    assert response.json()["status"] == "error"
