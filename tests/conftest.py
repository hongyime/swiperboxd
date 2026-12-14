"""Keep the automated suite independent of local credentials and live services."""

import os
import socket
from ipaddress import ip_address
from urllib.parse import urlparse

import pytest

LIVE_SUPABASE = os.getenv("SWIPER_LIVE_SUPABASE") == "1"
SUPABASE_HOST = urlparse(os.getenv("SUPABASE_URL", "")).hostname
SUPABASE_IPS = set()
if LIVE_SUPABASE and SUPABASE_HOST:
    try:
        SUPABASE_IPS = {info[4][0] for info in socket.getaddrinfo(SUPABASE_HOST, 443)}
    except OSError:
        SUPABASE_IPS = set()

os.environ["PYTHON_DOTENV_DISABLED"] = "1"
os.environ["SCRAPER_BACKEND"] = "mock"
os.environ["APP_ENV"] = "test"
os.environ["MASTER_ENCRYPTION_KEY"] = "test-master-key-32-bytes-padding!"
for name in ("SUPABASE_URL", "SUPABASE_SERVICE_ROLE_KEY", "REDIS_URL", "QSTASH_URL",
             "QSTASH_TOKEN", "QSTASH_CURRENT_SIGNING_KEY", "QSTASH_NEXT_SIGNING_KEY",
             "UPSTASH_REDIS_REST_URL", "UPSTASH_REDIS_REST_TOKEN"):
    if LIVE_SUPABASE and name in ("SUPABASE_URL", "SUPABASE_SERVICE_ROLE_KEY"):
        continue
    os.environ[name] = ""


def _is_loopback(value):
    try:
        return ip_address(value).is_loopback
    except ValueError:
        return False


def _is_supabase_ip(value):
    if not LIVE_SUPABASE:
        return False
    return value in SUPABASE_IPS


def _is_allowed_ip(value):
    if _is_loopback(value):
        return True
    return _is_supabase_ip(value)


def _allow_connection(address, sock_family):
    if isinstance(address, tuple):
        return _is_allowed_ip(address[0])
    return sock_family == getattr(socket, "AF_UNIX", None)


@pytest.fixture(autouse=True)
def no_live_network(monkeypatch):
    def guarded(original):
        def connect(sock, address, *args, **kwargs):
            # Windows asyncio implements its internal wake-up socketpair over
            # loopback. Keep that local IPC working while rejecting remote IO.
            if _allow_connection(address, sock.family):
                return original(sock, address, *args, **kwargs)
            raise AssertionError("Mock external services in automated tests; remote sockets are disabled")
        return connect

    monkeypatch.setattr(socket.socket, "connect", guarded(socket.socket.connect))
    monkeypatch.setattr(socket.socket, "connect_ex", guarded(socket.socket.connect_ex))
