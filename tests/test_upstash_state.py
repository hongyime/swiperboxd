"""Upstash RedisState over a fake REST transport + SupabaseStore wiring."""

import json

import httpx
import pytest

from src.api.redis_state import RedisState, get_redis_state
from src.api.store import SupabaseStore


class _FakeUpstash:
    """In-memory Upstash pipeline REST: JSON command arrays, no expiry modelling."""

    def __init__(self):
        self.data: dict[str, str] = {}

    def handler(self, request: httpx.Request) -> httpx.Response:
        parts = json.loads(request.content)[0]
        command, rest = parts[0], parts[1:]
        if command == "SET":
            key, value = rest[0], rest[1]
            flags = rest[2:]
            if "NX" in flags and key in self.data:
                return httpx.Response(200, json=[{"result": None}])
            self.data[key] = value
            return httpx.Response(200, json=[{"result": "OK"}])
        if command == "GET":
            return httpx.Response(200, json=[{"result": self.data.get(rest[0])}])
        if command == "DEL":
            self.data.pop(rest[0], None)
            return httpx.Response(200, json=[{"result": 1}])
        return httpx.Response(400, json=[{"error": f"unknown command {command}"}])


def _state(fake: _FakeUpstash) -> RedisState:
    return RedisState(
        "https://fake.upstash.io",
        "token",
        transport=httpx.MockTransport(fake.handler),
    )


def test_claim_is_exclusive_until_deleted():
    state = _state(_FakeUpstash())

    assert state.claim("swiper:throttle:action:alice", 500) is True
    assert state.claim("swiper:throttle:action:alice", 500) is False
    state.delete("swiper:throttle:action:alice")
    assert state.claim("swiper:throttle:action:alice", 500) is True


def test_set_get_roundtrip_and_missing_key():
    state = _state(_FakeUpstash())

    assert state.get("swiper:ingest:progress:bob") is None
    state.set("swiper:ingest:progress:bob", "42", 3600)
    assert state.get("swiper:ingest:progress:bob") == "42"


def test_service_error_raises_http_error():
    def handler(_request):
        return httpx.Response(200, json=[{"error": "WRONGPASS invalid password"}])

    state = RedisState(
        "https://fake.upstash.io",
        "token",
        transport=httpx.MockTransport(handler),
    )

    with pytest.raises(httpx.HTTPError):
        state.get("anything")


def test_get_redis_state_gated_on_env(monkeypatch):
    monkeypatch.delenv("UPSTASH_REDIS_REST_URL", raising=False)
    monkeypatch.delenv("UPSTASH_REDIS_REST_TOKEN", raising=False)
    assert get_redis_state() is None

    monkeypatch.setenv("UPSTASH_REDIS_REST_URL", "https://x.upstash.io")
    monkeypatch.setenv("UPSTASH_REDIS_REST_TOKEN", "tok")
    assert isinstance(get_redis_state(), RedisState)


class _EmptyTable:
    def select(self, *_a, **_k):
        return self

    def eq(self, *_a, **_k):
        return self

    def limit(self, *_a, **_k):
        return self

    def execute(self):
        class _Resp:
            data = []

        return _Resp()


class _EmptyClient:
    def table(self, _name):
        return _EmptyTable()


def _store_with_redis(state: RedisState) -> SupabaseStore:
    store = object.__new__(SupabaseStore)
    store._redis = state
    store.client = _EmptyClient()
    return store


def test_supabase_store_throttle_uses_redis_without_client():
    store = _store_with_redis(_state(_FakeUpstash()))

    assert store.should_rate_limit("carol", lock_ms=500) == (False, 0)
    assert store.should_rate_limit("carol", lock_ms=500) == (True, 500)
    assert store.allow_scrape_request("carol", 1.0) == (True, 0.0)
    assert store.allow_scrape_request("carol", 1.0) == (False, 1.0)


def test_supabase_store_ingest_state_uses_redis():
    store = _store_with_redis(_state(_FakeUpstash()))

    assert store.claim_ingest("dave") is True
    assert store.claim_ingest("dave") is False
    store.set_ingest_progress("dave", 55)
    assert store.get_ingest_progress("dave") == 55
    store.set_ingest_error("dave", {"code": "boom"})
    assert store.get_ingest_error("dave") == {"code": "boom"}
    store.release_ingest("dave")
    assert store.claim_ingest("dave") is True
    store.set_ingest_error("dave", None)
    assert store.get_ingest_error("dave") is None


def test_supabase_store_falls_back_to_postgres_on_redis_error():
    def handler(_request):
        raise httpx.ConnectError("down", request=httpx.Request("POST", "https://fake"))

    store = _store_with_redis(
        RedisState("https://fake.upstash.io", "t", transport=httpx.MockTransport(handler))
    )
    calls = []

    class _Resp:
        data = True

    class _Client:
        def rpc(self, name, params):
            calls.append((name, params))

            class _Exec:
                def execute(self):
                    return _Resp()

            return _Exec()

    store.client = _Client()

    assert store.should_rate_limit("erin", lock_ms=500) == (False, 0)
    assert calls and calls[0][0] == "throttle_claim"
    assert json.dumps(calls[0][1])  # params recorded, no exception leaked


class _BrokenRedis:
    def claim(self, *_a, **_k):
        raise httpx.ConnectError("down", request=httpx.Request("POST", "https://fake"))

    def set(self, *_a, **_k):
        raise httpx.ConnectError("down", request=httpx.Request("POST", "https://fake"))

    def get(self, *_a, **_k):
        raise httpx.ConnectError("down", request=httpx.Request("POST", "https://fake"))

    def delete(self, *_a, **_k):
        raise httpx.ConnectError("down", request=httpx.Request("POST", "https://fake"))


class _PgClient:
    """Minimal PostgREST stand-in recording calls, returning one PG row."""

    def __init__(self):
        self.calls = []

    def rpc(self, name, params):
        self.calls.append(("rpc", name, params))

        class _Exec:
            def execute(self_inner):
                class _Resp:
                    data = True

                return _Resp()

        return _Exec()

    def table(self, name):
        client = self

        class _Table:
            def upsert(self, row, **kw):
                client.calls.append(("upsert", name, row))
                return self

            def select(self, *_a, **_k):
                return self

            def eq(self, *_a, **_k):
                return self

            def limit(self, *_a, **_k):
                return self

            def execute(self):
                class _Resp:
                    data = [{"ingest_progress": 3, "ingest_error": {"code": "pg"}}]

                return _Resp()

        return _Table()


def test_all_supabase_store_throttle_methods_fall_back_to_postgres():
    store = object.__new__(SupabaseStore)
    store._redis = _BrokenRedis()
    store.client = _PgClient()

    store.set_ingest_progress("frank", 80)
    assert store.get_ingest_progress("frank") == 3
    store.set_ingest_error("frank", {"code": "x"})
    assert store.get_ingest_error("frank") == {"code": "pg"}
    assert store.should_rate_limit("frank", lock_ms=500) == (False, 0)
    assert store.allow_scrape_request("frank", 2.0) == (True, 0.0)
    assert store.claim_ingest("frank") is True
    store.release_ingest("frank")

    kinds = [call[:2] for call in store.client.calls]
    assert ("upsert", "user_throttle") in kinds
    assert ("rpc", "throttle_claim") in kinds
    assert ("rpc", "throttle_release") in kinds
