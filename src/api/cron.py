"""Cron job handlers for scheduled tasks."""

from __future__ import annotations

import json
import os
import time
from datetime import datetime, timezone
from fastapi import APIRouter, Header, HTTPException
from typing import Literal

from .providers.letterboxd import HttpLetterboxdScraper
from .security import decrypt_session_cookie
from .errors import internal_error, log_failure

router = APIRouter()

# Cron secret to prevent unauthorized access. Vercel auto-provides CRON_SECRET
# and sends it as `Authorization: Bearer <secret>`; VERCEL_CRON_SECRET is the
# local/dev fallback.
CRON_SECRET = os.getenv("CRON_SECRET") or os.getenv("VERCEL_CRON_SECRET")


def _require_cron_secret(authorization: str | None) -> None:
    secret = os.getenv("CRON_SECRET") or os.getenv("VERCEL_CRON_SECRET")
    provided = None
    if authorization and authorization.lower().startswith("bearer "):
        provided = authorization[7:].strip()
    if not secret or provided != secret:
        raise HTTPException(status_code=403, detail="Unauthorized: Invalid cron secret")


def _get_store():
    """Lazy import to avoid circular dep and pick up env-configured backend."""
    from .database import is_supabase_configured
    if is_supabase_configured():
        from .store import SupabaseStore
        return SupabaseStore()
    from .store import InMemoryStore
    return InMemoryStore()


@router.get("/refresh-lists", operation_id="refresh_lists_cron_get")
@router.post("/refresh-lists", operation_id="refresh_lists_cron_post")
async def refresh_lists_cron(
    authorization: str | None = Header(default=None, alias="Authorization"),
):
    """Vercel Chron cron job endpoint to refresh Letterboxd lists.

    Protected by VERCEL_CRON_SECRET header to ensure only authorized calls.

    Returns:
        JSON response with refresh stats
    """
    _require_cron_secret(authorization)

    scraper = HttpLetterboxdScraper()
    store = _get_store()
        
    print("\n[cron] Starting scheduled list refresh...", flush=True)
    
    try:
        # Fetch lists from Letterboxd (page 1 for most popular)
        lists_data = scraper.discover_site_lists(page=1)
        print(f"[cron] Fetched {len(lists_data)} lists from Letterboxd", flush=True)
        
        # Track changes
        updated_count = 0
        skipped_count = 0
        error_count = 0
        
        # Update only if data changed
        for item in lists_data:
            try:
                existing = store.get_list_summary(item.list_id)
                
                # Update if:
                # - List doesn't exist, OR
                # - Like count changed (indicates activity), OR
                # - Film count changed
                needs_update = (
                    not existing or
                    existing.get('like_count') != item.like_count or
                    existing.get('film_count') != item.film_count
                )
                
                if needs_update:
                    store.upsert_list_summary(item.__dict__)
                    updated_count += 1
                    print(f"  ✓ Updated: {item.title}")
                else:
                    skipped_count += 1
                    print(f"  ⊘ Skipped: {item.title} (no change)")
                    
            except Exception as e:
                error_count += 1
                print(f"  ✗ Error processing {item.title}: {e}")
        
        print(f"[cron] Refresh complete: {updated_count} updated, {skipped_count} skipped, {error_count} errors", flush=True)

        # Prune stale ingest progress entries (older than 1 hour) to prevent
        # unbounded dict growth in long-running processes.
        store.cleanup_expired_progress()

        return {
            "status": "ok",
            "fetched": len(lists_data),
            "updated": updated_count,
            "skipped": skipped_count,
            "errors": error_count
        }
        
    except RuntimeError as e:
        error_msg = str(e)
        if "rate_limited" in error_msg.lower():
            print(f"[cron] Rate limited by Letterboxd, using cached data", flush=True)
            return {
                "status": "rate_limited",
                "message": "Letterboxd rate limiting - cached data returned"
            }
        else:
            raise internal_error("scraper_failed", e) from e
    except Exception as e:
        raise internal_error("internal_error", e) from e


@router.get("/health")
async def cron_health():
    """Health check for cron endpoints."""
    return {
        "status": "ok",
        "service": "cron_scheduler",
        "configured": bool(CRON_SECRET)
    }


def _decrypt_user_session(encrypted_session: str) -> str | None:
    """Decrypt a stored session blob and return the raw Letterboxd cookie, or None."""
    master_key = os.getenv("MASTER_ENCRYPTION_KEY")
    if not master_key:
        print("[cron] MASTER_ENCRYPTION_KEY not set — cannot decrypt sessions", flush=True)
        return None
    try:
        raw = decrypt_session_cookie(encrypted_session, master_key)
    except Exception as exc:
        print(f"[cron] session decrypt failed: {type(exc).__name__}: {exc}", flush=True)
        return None
    try:
        data = json.loads(raw)
        return data.get("c")
    except (json.JSONDecodeError, ValueError):
        # Old-format token stored as raw cookie
        return raw or None


@router.get("/sync-users", operation_id="sync_users_cron_get")
@router.post("/sync-users", operation_id="sync_users_cron_post")
async def sync_users_cron(
    authorization: str | None = Header(default=None, alias="Authorization"),
    max_users: int | None = None,
    max_pages: int | None = None,
):
    """Iterate every user with a stored Letterboxd session and refresh their
    watchlist + diary. Runs from Vercel even though Letterboxd may 403 AWS IPs —
    the extension is the reliable channel, but we keep this as best-effort so
    the catalog stays fresh when a given proxy tier does make it through.
    """
    _require_cron_secret(authorization)

    scraper = HttpLetterboxdScraper(timeout_seconds=2.0)
    store = _get_store()

    try:
        configured_batch = max(1, int(os.getenv("SYNC_USERS_BATCH", "5")))
    except ValueError:
        configured_batch = 5
    batch_limit = max(1, min(int(max_users if max_users is not None else configured_batch), 50))
    try:
        time_budget = float(os.getenv("SYNC_USERS_TIME_BUDGET_SECONDS", "20"))
    except ValueError:
        time_budget = 20.0
    try:
        configured_pages = max(1, int(os.getenv("SYNC_USERS_MAX_PAGES", "2")))
    except ValueError:
        configured_pages = 2
    max_pages = max(1, min(int(max_pages if max_pages is not None else configured_pages), 10))

    try:
        due = getattr(store, "get_users_due_for_sync", None)
        sessions = due(limit=batch_limit) if due else store.get_all_user_sessions()[:batch_limit]
    except Exception as exc:
        print(f"[cron/sync-users] failed to load sessions: {exc}", flush=True)
        raise internal_error("sessions_unavailable", exc) from exc

    started = time.monotonic()
    print(
        f"[cron/sync-users] processing up to {len(sessions)} user(s) "
        f"(max_pages={max_pages}, budget={time_budget}s)",
        flush=True,
    )

    per_user = []
    for idx, entry in enumerate(sessions, 1):
        if time.monotonic() - started > time_budget:
            print(f"[cron/sync-users] time budget exhausted before user {idx}; remaining will run next tick", flush=True)
            break
        username = entry.get("username")
        user_id = entry.get("user_id") or username
        encrypted = entry.get("encrypted_session")
        if not username or not encrypted:
            continue
        cookie = _decrypt_user_session(encrypted)
        if not cookie:
            per_user.append({"username": username, "status": "decrypt_failed"})
            continue

        print(f"[cron/sync-users] [{idx}/{len(sessions)}] user={username}", flush=True)
        user_stats: dict = {"username": username, "watchlist": 0, "diary": 0, "errors": []}

        try:
            slugs = scraper.pull_watchlist_slugs(cookie, username=username, max_pages=max_pages)
            result = store.batch_add_watchlist(user_id, list(slugs))
            user_stats["watchlist"] = result.get("added", 0)
            user_stats["errors"].extend(result.get("errors") or [])
            print(f"  watchlist: scraped={len(slugs)} added={user_stats['watchlist']}", flush=True)
        except Exception as exc:
            log_failure("cron_watchlist_fetch", exc)
            user_stats["errors"].append(f"watchlist fetch: {type(exc).__name__}")
            print(f"  watchlist failed: {exc}", flush=True)

        try:
            slugs = scraper.pull_diary_slugs(cookie, username=username, max_pages=max_pages)
            result = store.batch_add_diary(user_id, list(slugs))
            user_stats["diary"] = result.get("added", 0)
            user_stats["errors"].extend(result.get("errors") or [])
            print(f"  diary: scraped={len(slugs)} added={user_stats['diary']}", flush=True)
        except Exception as exc:
            log_failure("cron_diary_fetch", exc)
            user_stats["errors"].append(f"diary fetch: {type(exc).__name__}")
            print(f"  diary failed: {exc}", flush=True)

        per_user.append(user_stats)
        mark = getattr(store, "mark_user_synced", None)
        if mark:
            try:
                mark(username)
            except Exception as exc:
                print(f"[cron/sync-users] mark_user_synced failed for {username}: {exc}", flush=True)

    total_wl = sum(u.get("watchlist", 0) for u in per_user)
    total_diary = sum(u.get("diary", 0) for u in per_user)
    print(f"[cron/sync-users] DONE users={len(per_user)} watchlist={total_wl} diary={total_diary}", flush=True)
    return {
        "status": "ok",
        "users_processed": len(per_user),
        "watchlist_total": total_wl,
        "diary_total": total_diary,
        "per_user": per_user,
    }


@router.get("/backfill-scrapes", operation_id="backfill_scrapes_cron_get")
@router.post("/backfill-scrapes", operation_id="backfill_scrapes_cron_post")
async def backfill_scrapes_cron(
    authorization: str | None = Header(default=None, alias="Authorization"),
    max_movies: int | None = None,
):
    """Backfill ONLY:
    1. Old placeholder movies (from before metadata-during-sync fix)
    2. Under-scraped lists
    
    This is now a cleanup job, not the primary metadata source.
    """
    _require_cron_secret(authorization)

    scraper = HttpLetterboxdScraper(timeout_seconds=2.0)
    store = _get_store()

    # Keep scheduled cleanup bounded; the scrape worker handles bulk metadata.
    try:
        configured = int(os.getenv("BACKFILL_MAX_MOVIES", "1"))
    except ValueError:
        configured = 1
    requested = max_movies if max_movies is not None else configured
    max_movies = max(1, min(int(requested), 50))

    # ── Movies: Only placeholders (legacy cleanup) ────────────────────────
    movie_stats = {"targeted": 0, "fetched": 0, "failed": 0}
    try:
        placeholder_slugs = store.get_placeholder_movie_slugs(limit=max_movies)
    except Exception as exc:
        print(f"[cron/backfill] placeholder query failed: {exc}", flush=True)
        placeholder_slugs = []
    
    movie_stats["targeted"] = len(placeholder_slugs)
    
    if placeholder_slugs:
        print(
            f"[cron/backfill] WARNING: Found {len(placeholder_slugs)} placeholder movies. "
            f"These should not exist after metadata-during-sync fix. Backfilling...",
            flush=True
        )
        try:
            movies = scraper.metadata_for_slugs(placeholder_slugs)
            for movie in movies:
                try:
                    store.upsert_movie(movie.__dict__)
                    movie_stats["fetched"] += 1
                except Exception as exc:
                    movie_stats["failed"] += 1
                    print(f"  upsert failed {movie.slug}: {exc}", flush=True)
        except Exception as exc:
            movie_stats["failed"] += len(placeholder_slugs)
            print(f"[cron/backfill] movie scrape failed: {exc}", flush=True)

    list_stats = {"targeted": 0, "scraped": 0, "failed": 0, "extension_owned": True}

    print(f"[cron/backfill] DONE movies={movie_stats} lists={list_stats}", flush=True)
    return {"status": "ok", "movies": movie_stats, "lists": list_stats}
