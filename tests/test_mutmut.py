import base64
import hashlib
import json
import math
import time
from pathlib import Path

import pytest
from cryptography.fernet import Fernet, InvalidToken

from api.resilience import exponential_backoff_seconds
from api.security import (
    _DEV_KEY,
    _derive_fernet_key,
    decrypt_session_cookie,
    decrypt_session_token,
    encrypt_session_cookie,
    get_master_key,
)

KEY = "test-master-key-32-bytes-padding!"


def test_derive_key_is_sha256_urlsafe_b64():
    expected = base64.urlsafe_b64encode(hashlib.sha256(KEY.encode("utf-8")).digest())
    assert _derive_fernet_key(KEY) == expected


def test_encrypt_decrypt_roundtrip_and_tamper():
    token = encrypt_session_cookie("payload", KEY)
    assert decrypt_session_cookie(token, KEY) == "payload"
    raw = bytearray(base64.urlsafe_b64decode(token))
    raw[-1] ^= 1
    with pytest.raises(InvalidToken):
        decrypt_session_cookie(base64.urlsafe_b64encode(raw).decode("ascii"), KEY)


def test_known_tokens_still_decrypt():
    cases = json.loads((Path(__file__).parent / "fixtures" / "session-cryptography-48.json").read_text())["cases"]
    for case in cases:
        assert decrypt_session_cookie(case["token"], case["master_key"]) == case["plaintext"]


def test_expired_token_is_rejected():
    fernet = Fernet(_derive_fernet_key(KEY))
    token = fernet.encrypt_at_time(b'{"u":"alice","c":"cookie"}', int(time.time()) - 31 * 86400)
    with pytest.raises(InvalidToken):
        decrypt_session_token(token.decode("utf-8"), KEY)


def test_backoff_exact_and_bounded():
    assert exponential_backoff_seconds(0, base=0.5, jitter=False) == 0.5
    assert exponential_backoff_seconds(2, base=0.5, jitter=False) == 2.0
    assert exponential_backoff_seconds(20, base=0.5, jitter=False) == 30.0
    assert 0 <= exponential_backoff_seconds(10**9) <= 30.0


def test_backoff_default_base_and_overflow_fallback():
    assert exponential_backoff_seconds(0, jitter=False) == 0.5
    assert exponential_backoff_seconds(10**9, base=1e300, cap=30.0, jitter=False) == 30.0


def test_backoff_jitter_stays_inside_half_to_full_value(monkeypatch):
    monkeypatch.setattr("api.resilience.random.random", lambda: 0.5)
    assert exponential_backoff_seconds(2, base=0.5, jitter=True) == 1.5
    assert exponential_backoff_seconds(2, base=0.5, cap=1.0, jitter=True) <= 1.0


def test_session_token_roundtrip_within_ttl():
    payload = '{"u":"alice","c":"cookie"}'
    token = encrypt_session_cookie(payload, KEY)
    assert decrypt_session_token(token, KEY) == payload
    assert decrypt_session_token(token, KEY, ttl_seconds=60) == payload


def test_backoff_applies_jitter_by_default(monkeypatch):
    monkeypatch.setattr("api.resilience.random.random", lambda: 0.0)
    assert exponential_backoff_seconds(2, base=0.5) == 1.0


def test_backoff_clamps_exponent_at_64_under_a_large_cap():
    assert exponential_backoff_seconds(1000, base=0.5, cap=1e30, jitter=False) == math.ldexp(0.5, 64)


def test_get_master_key_service_key_wins_and_is_stripped(monkeypatch):
    monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", "  service-material  ")
    monkeypatch.setenv("MASTER_ENCRYPTION_KEY", "legacy-material")
    monkeypatch.setenv("APP_ENV", "production")

    assert get_master_key() == "service-material"


def test_get_master_key_legacy_when_no_service_key(monkeypatch):
    monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", "   ")
    monkeypatch.setenv("MASTER_ENCRYPTION_KEY", "  legacy-material  ")
    monkeypatch.setenv("APP_ENV", "production")

    assert get_master_key() == "legacy-material"


def test_get_master_key_production_without_keys_is_none(monkeypatch):
    monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", "")
    monkeypatch.setenv("MASTER_ENCRYPTION_KEY", "   ")
    monkeypatch.setenv("APP_ENV", "production")

    assert get_master_key() is None


def test_get_master_key_dev_fallback_outside_production(monkeypatch):
    monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", "")
    monkeypatch.delenv("MASTER_ENCRYPTION_KEY", raising=False)
    monkeypatch.setenv("APP_ENV", "test")

    assert get_master_key() == _DEV_KEY


def test_get_master_key_unset_service_key_uses_legacy(monkeypatch):
    monkeypatch.delenv("SUPABASE_SERVICE_ROLE_KEY", raising=False)
    monkeypatch.setenv("MASTER_ENCRYPTION_KEY", "legacy-material")
    monkeypatch.setenv("APP_ENV", "production")

    assert get_master_key() == "legacy-material"


def test_get_master_key_unset_app_env_is_non_production(monkeypatch):
    monkeypatch.delenv("SUPABASE_SERVICE_ROLE_KEY", raising=False)
    monkeypatch.delenv("MASTER_ENCRYPTION_KEY", raising=False)
    monkeypatch.delenv("APP_ENV", raising=False)

    assert get_master_key() == _DEV_KEY
