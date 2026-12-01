import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import src.api.app as api_module
from src.api.app import (
    CacheLbIdRequest,
    ExtensionBatchListMoviesRequest,
    ExtensionBatchListSummariesRequest,
    ExtensionBatchMoviesRequest,
    ExtensionBatchRequest,
    ExtensionSyncStatusRequest,
)
from src.api.security import encrypt_session_cookie
from src.api.store import InMemoryStore

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture
def client(monkeypatch):
    store = InMemoryStore()
    store.upsert_list_summary({"list_id": "list-a", "title": "List A", "film_count": 1})
    store.replace_list_memberships("list-a", ["film-a"])
    store.upsert_movie({"slug": "film-a", "title": "Film A", "rating": 4.5})
    monkeypatch.setattr(api_module, "store", store)
    with TestClient(api_module.app) as test_client:
        yield test_client


def _headers():
    token = encrypt_session_cookie(json.dumps({"u": "fixture", "c": "synthetic"}), "test-master-key-32-bytes-padding!")
    return {"X-Session-Token": token}


def test_openapi_contract_with_generated_cases(client):
    import schemathesis

    schema = schemathesis.openapi.from_asgi("/openapi.json", api_module.app)
    fixtures = {
        ("/health", "get"): {},
        ("/api/cron/health", "get"): {},
        ("/discovery/profiles", "get"): {},
        ("/lists/catalog", "get"): {},
        ("/lists/{list_id}", "get"): {"path_parameters": {"list_id": "list-a"}},
        ("/lists/{list_id}/deck", "get"): {"path_parameters": {"list_id": "list-a"}, "query": {"user_id": "fixture"}},
        ("/discovery/deck", "get"): {"query": {"user_id": "fixture"}},
        ("/discovery/details", "get"): {"query": {"slug": "film-a"}},
        ("/auth/public-session", "post"): {"body": {"username": "fixture"}},
        ("/api/extension/batch/watchlist", "post"): {"headers": _headers(), "body": {"user_id": "fixture", "slugs": ["film-a"]}},
        ("/api/extension/sync-status", "post"): {"headers": _headers(), "body": {"user_id": "fixture", "phase": "idle"}},
    }
    checked = set()
    for result in schema.get_all_operations():
        operation = result.ok()
        key = (operation.path, operation.method)
        if key not in fixtures or key in checked:
            continue
        case = operation.Case(**fixtures[key])
        response = case.call(app=api_module.app)
        case.validate_response(response)
        checked.add(key)
    assert checked == set(fixtures)


def test_extension_payloads_validate_against_models():
    payloads = json.loads((FIXTURES / "extension-payloads.json").read_text())
    ExtensionBatchRequest.model_validate(payloads["watchlist_batch"])
    ExtensionBatchRequest.model_validate(payloads["diary_batch"])
    ExtensionBatchMoviesRequest.model_validate(payloads["movies_batch"])
    ExtensionBatchListSummariesRequest.model_validate(payloads["list_summaries_batch"])
    ExtensionBatchListMoviesRequest.model_validate(payloads["list_movies_batch"])
    ExtensionSyncStatusRequest.model_validate(payloads["sync_status"])
    CacheLbIdRequest.model_validate(payloads["cache_lb_id"])


def test_extension_payloads_are_accepted_by_routes(client):
    payloads = json.loads((FIXTURES / "extension-payloads.json").read_text())
    cases = (
        ("/api/extension/batch/watchlist", "watchlist_batch"),
        ("/api/extension/batch/diary", "diary_batch"),
        ("/api/extension/batch/movies", "movies_batch"),
        ("/api/extension/batch/list-summaries", "list_summaries_batch"),
        ("/api/extension/batch/list-movies", "list_movies_batch"),
        ("/api/extension/sync-status", "sync_status"),
        ("/actions/cache-lb-id", "cache_lb_id"),
    )
    for endpoint, fixture in cases:
        response = client.post(endpoint, json=payloads[fixture], headers=_headers())
        assert response.status_code == 200, (endpoint, response.text)
