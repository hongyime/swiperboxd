import base64
import hashlib
import os
from typing import Final

from cryptography.fernet import Fernet

_DEV_KEY: Final = "swiperboxd-dev-only-signing-key"


def get_master_key() -> str | None:
    """Fernet key material for session tokens.

    Production derives from SUPABASE_SERVICE_ROLE_KEY (already required for
    the DB), so there is no separate MASTER_ENCRYPTION_KEY to manage. A legacy
    MASTER_ENCRYPTION_KEY is still honored when no service key exists
    (tests/local), and non-production falls back to a fixed dev key.
    Returns None only in production with neither key configured.
    """
    service_key = os.getenv("SUPABASE_SERVICE_ROLE_KEY", "").strip()
    if service_key:
        return service_key
    legacy = os.getenv("MASTER_ENCRYPTION_KEY", "").strip()
    if legacy:
        return legacy
    if os.getenv("APP_ENV", "development") == "production":
        return None
    return _DEV_KEY


def _derive_fernet_key(master_key: str) -> bytes:
    digest = hashlib.sha256(master_key.encode()).digest()
    return base64.urlsafe_b64encode(digest)


def encrypt_session_cookie(session_cookie: str, master_key: str) -> str:
    fernet = Fernet(_derive_fernet_key(master_key))
    return fernet.encrypt(session_cookie.encode()).decode()


def decrypt_session_cookie(token: str, master_key: str) -> str:
    fernet = Fernet(_derive_fernet_key(master_key))
    return fernet.decrypt(token.encode()).decode()


def decrypt_session_token(token: str, master_key: str, ttl_seconds: int = 30 * 86400) -> str:
    """Decrypt a client session token, rejecting tokens older than ttl_seconds."""
    fernet = Fernet(_derive_fernet_key(master_key))
    return fernet.decrypt(token.encode(), ttl=ttl_seconds).decode()
