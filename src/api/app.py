from __future__ import annotations

import json
import os
from pathlib import Path
from collections.abc import Mapping
from typing import Callable, Literal, Protocol

from dotenv import load_dotenv

load_dotenv()

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import JSONResponse
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from pydantic import BaseModel, Field

from .security import decrypt_session_token, get_master_key
from .deps import (  # noqa: F401
    _SESSION_COOKIE_NAME,
    _extract_username_from_cookie,
    _matches_profile,
    _validate_letterboxd_session,
    PROFILES,
    verify_extension_user,
    verify_session,
    AuthSessionRequest,
    AuthSessionResponse,
    CacheLbIdRequest,
    ExtensionBatchListMoviesRequest,
    ExtensionBatchListSummariesRequest,
    ExtensionBatchMoviesRequest,
    ExtensionBatchRequest,
    ExtensionListSummaryPayload,
    ExtensionMoviePayload,
    ExtensionRegisterRequest,
    ExtensionRegisterResponse,
    ExtensionSyncStatusRequest,
    GuestSessionResponse,
    IngestStartRequest,
    MergeGuestRequest,
    PublicSessionRequest,
    PublicSessionResponse,
    PublicSyncRequest,
    SwipeActionRequest,
    WritebackEventRequest,
)
from .providers.letterboxd import HttpLetterboxdScraper, MockLetterboxdScraper
from .database import is_supabase_configured
from .store import normalize_movie_record
from .cron import router as cron_router

# src/api/app.py → parent = src/api, parent.parent = src, / "web" = src/web
_WEB_DIR = Path(__file__).parent.parent / "web"

SCRAPER_BACKEND = os.getenv("SCRAPER_BACKEND", "http").lower()
if SCRAPER_BACKEND == "mock" and os.getenv("APP_ENV", "development") != "development":
    print("[startup] WARNING: SCRAPER_BACKEND=mock in non-development environment", flush=True)
scraper = HttpLetterboxdScraper() if SCRAPER_BACKEND == "http" else MockLetterboxdScraper()
app = FastAPI(title="Swiperboxd API", version="0.6.0")

# CORS: Allow web app and extension to communicate
allowed_origins = [
    "https://swiperboxd.vercel.app",
    "https://swiperboxd.hong-yi.me",
    "http://localhost:3000",
    "http://localhost:8000",
    "http://127.0.0.1:3000",
    "http://127.0.0.1:8000",
]

app.add_middleware(
    CORSMiddleware,
    allow_origins=allowed_origins,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
    allow_headers=["*"],
    max_age=3600,
)

# Security: Reject requests from untrusted hosts.
# Keep production strict while allowing test clients (`testserver`) in non-prod.
_trusted_hosts = ["swiperboxd.vercel.app", "swiperboxd.hong-yi.me", "localhost", "127.0.0.1"]
if os.getenv("APP_ENV", "development") != "production":
    _trusted_hosts.extend(["testserver", "*.localhost"])
app.add_middleware(TrustedHostMiddleware, allowed_hosts=_trusted_hosts)

# Conditional store selection
if is_supabase_configured():
    from .store import SupabaseStore
    store = SupabaseStore()
    print("[startup] store=SupabaseStore", flush=True)
else:
    if os.getenv("APP_ENV", "development") == "production":
        raise RuntimeError(
            "[startup] APP_ENV=production but SUPABASE_URL/SUPABASE_SERVICE_ROLE_KEY "
            "missing — refusing ephemeral InMemoryStore in production"
        )
    from .store import InMemoryStore
    store = InMemoryStore()
    print("[startup] store=InMemoryStore (Supabase not configured)", flush=True)

# Lists are now refreshed via cron job (every 3 hours on Vercel)
# No startup scraping - reads from database
print("[startup] lists loaded from database (refreshed via cron job)", flush=True)

print(f"[startup] scraper={SCRAPER_BACKEND} web_dir={_WEB_DIR}", flush=True)

# Include cron router for scheduled tasks
app.include_router(cron_router, prefix="/api/cron", tags=["cron"])

from .routers import auth as _auth_router, lists as _lists_router, extension as _extension_router  # noqa: E402

app.include_router(_auth_router.router)
app.include_router(_lists_router.router)
app.include_router(_extension_router.router)


@app.middleware("http")
async def add_security_headers(request: Request, call_next):
    """Add security headers to all responses."""
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["X-XSS-Protection"] = "1; mode=block"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    if os.getenv("APP_ENV") == "production":
        response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
    return response


@app.exception_handler(HTTPException)
async def http_exception_handler(request: Request, exc: HTTPException):
    """Error envelope: top-level code/message plus the original detail.

    The web client reads ``detail.code``/``detail.reason``; scripts read ``code``.
    """
    if isinstance(exc.detail, dict):
        detail = dict(exc.detail)
        code = str(detail.get("code", "http_error"))
        message = str(detail.get("message") or detail.get("reason") or code)
    else:
        code = "http_error"
        message = str(exc.detail)
        detail = {"code": code, "reason": message}
    return JSONResponse(
        status_code=exc.status_code,
        headers=exc.headers,
        content={
            "status": "error",
            "code": code,
            "message": message,
            "detail": detail,
            "path": str(request.url.path),
        },
    )


# Split modules: handlers and tests resolve workers through this module (app_module).
from .workers.sync import _run_user_history_sync, _filter_first_pipeline, _run_ingest_worker  # noqa: F401
