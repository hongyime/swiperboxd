import os

import pytest
from fastapi.testclient import TestClient

import src.api.app as api_module
from src.api.providers.letterboxd import _parse_member_count
from src.api.resilience import exponential_backoff_seconds
from src.api.store import InMemoryStore, normalize_movie_record

pytestmark = pytest.mark.skipif(
    os.getenv("SWIPER_BENCHMARK") != "1",
    reason="set SWIPER_BENCHMARK=1 to run benchmarks",
)


@pytest.fixture
def client(monkeypatch):
    store = InMemoryStore()
    store.upsert_list_summary({"list_id": "bench-list", "title": "Bench", "film_count": 20})
    slugs = [f"film-{i}" for i in range(20)]
    store.replace_list_memberships("bench-list", slugs)
    for slug in slugs:
        store.upsert_movie({"slug": slug, "title": slug, "rating": 4.5, "popularity": 10, "genres": ["Drama"]})
    monkeypatch.setattr(api_module, "store", store)
    with TestClient(api_module.app) as test_client:
        yield test_client


def test_benchmark_parse_member_count(benchmark):
    assert benchmark(_parse_member_count, "1.2M") == 1_200_000


def test_benchmark_backoff(benchmark):
    assert benchmark(exponential_backoff_seconds, 3, 0.5, 30.0, False) == 4.0


def test_benchmark_normalize_movie_record(benchmark):
    result = benchmark(normalize_movie_record, {"slug": "film-a", "rating": "4.5", "popularity": "10"})
    assert result["rating"] == 4.5


def test_benchmark_health_endpoint(benchmark, client):
    response = benchmark(client.get, "/health")
    assert response.status_code == 200


def test_benchmark_catalog_endpoint(benchmark, client):
    response = benchmark(client.get, "/lists/catalog")
    assert response.status_code == 200


def test_benchmark_deck_endpoint(benchmark, client):
    response = benchmark(client.get, "/lists/bench-list/deck", params={"user_id": "bench-user"})
    assert response.status_code == 200
