"""Upstash Redis REST state for throttles and ingest progress.

Thin client over the Upstash REST pipeline API (POST /pipeline with a
JSON command array; path-style commands mishandle NX on plain keys).
Raises httpx.HTTPError on transport or service errors; callers in
SupabaseStore fall back to the Postgres throttle RPCs when Redis is
unconfigured or unreachable.
"""

from __future__ import annotations

import os

import httpx


class RedisState:
    """Minimal Upstash REST client: SET NX PX / SET EX / GET / DEL."""

    def __init__(
        self,
        base_url: str,
        token: str,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._token = token
        self._transport = transport

    def claim(self, key: str, ttl_ms: int) -> bool:
        """Atomically set *key* with NX+PX expiry; True when claimed."""
        result = self._command(["SET", key, "1", "NX", "PX", str(ttl_ms)])
        return result == "OK"

    def set(self, key: str, value: str, ttl_seconds: int) -> None:
        self._command(["SET", key, value, "EX", str(ttl_seconds)])

    def get(self, key: str) -> str | None:
        result = self._command(["GET", key])
        return result if isinstance(result, str) else None

    def delete(self, key: str) -> None:
        self._command(["DEL", key])

    def _command(self, parts: list[str]) -> str | None:
        headers = {
            "Authorization": f"Bearer {self._token}",
            "Content-Type": "application/json",
        }
        with httpx.Client(
            timeout=5.0, transport=self._transport, headers=headers
        ) as client:
            resp = client.post(f"{self._base_url}/pipeline", json=[parts])
        resp.raise_for_status()
        payload = resp.json()
        entry = payload[0] if isinstance(payload, list) and payload else {}
        error = entry.get("error") if isinstance(entry, dict) else None
        if error:
            raise httpx.HTTPError(f"upstash error: {error}")
        result = entry.get("result") if isinstance(entry, dict) else None
        return result if isinstance(result, str) else None


def get_redis_state() -> RedisState | None:
    """Return a RedisState when UPSTASH_REDIS_REST_URL/TOKEN are set."""
    url = os.getenv("UPSTASH_REDIS_REST_URL", "").strip()
    token = os.getenv("UPSTASH_REDIS_REST_TOKEN", "").strip()
    if not url or not token:
        return None
    return RedisState(url, token)
