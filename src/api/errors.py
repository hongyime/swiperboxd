"""Turn unexpected exceptions into client-safe errors.

Exception text can carry database, URL or library internals, so it is logged
server-side and the client only gets a stable code plus a generic reason.
"""

from __future__ import annotations

from fastapi import HTTPException

GENERIC_REASON = "Internal error; details are in the server logs."


def log_failure(code: str, exc: BaseException) -> str:
    """Log ``exc`` under ``code`` and return the client-safe reason."""
    print(f"[error] {code}: {exc!r}", flush=True)
    return GENERIC_REASON


def internal_error(code: str, exc: BaseException, status_code: int = 500) -> HTTPException:
    """Log ``exc`` and build an HTTPException that does not expose it."""
    return HTTPException(status_code=status_code, detail={"code": code, "reason": log_failure(code, exc)})
