from __future__ import annotations

import json
import random
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Protocol

import httpx

from .database import get_supabase_client
from .redis_state import RedisState, get_redis_state


def normalize_movie_record(movie: dict) -> dict:
    """Normalize movie payloads so deck building can tolerate partial/legacy records."""
    rating = movie.get("rating", 0.0)
    popularity = movie.get("popularity", 0)

    try:
        rating = float(rating if rating is not None else 0.0)
    except (TypeError, ValueError):
        rating = 0.0

    try:
        popularity = int(popularity if popularity is not None else 0)
    except (TypeError, ValueError):
        popularity = 0

    genres = movie.get("genres")
    if not isinstance(genres, list):
        genres = []

    cast = movie.get("cast")
    if not isinstance(cast, list):
        cast = []

    return {
        **movie,
        "slug": movie.get("slug", ""),
        "title": movie.get("title", ""),
        "poster_url": movie.get("poster_url", ""),
        "rating": rating,
        "popularity": popularity,
        "genres": genres,
        "synopsis": movie.get("synopsis", "") or "",
        "cast": cast,
        "lb_film_id": movie.get("lb_film_id", "") or "",
    }


def _movie_needs_backfill(movie: dict, mode: str) -> bool:
    """Return whether a movie lacks the fields requested by an extension backfill."""
    missing_core = (
        not (movie.get("title") or "").strip()
        or not (movie.get("poster_url") or "").strip()
        or not (movie.get("lb_film_id") or "").strip()
    )
    if mode != "full" or missing_core:
        return missing_core
    return (
        not (movie.get("synopsis") or "").strip()
        or not (movie.get("director") or "").strip()
        or movie.get("year") in (None, "")
        or not isinstance(movie.get("genres"), list)
        or not movie["genres"]
        or not isinstance(movie.get("cast"), list)
        or not movie["cast"]
        or movie.get("rating") in (None, "")
    )


class Store(Protocol):
    """Store protocol defining the interface for state persistence."""

    def resolve_user_id(self, user_id: str) -> str: ...

    def find_user_id(self, user_id: str) -> str | None: ...

    def add_exclusion(self, user_id: str, slug: str) -> None: ...

    def get_exclusions(self, user_id: str, _user_id: str | None = None) -> set[str]: ...

    def add_watchlist(self, user_id: str, slug: str) -> None: ...

    def get_watchlist(self, user_id: str, _user_id: str | None = None) -> set[str]: ...

    def add_diary(self, user_id: str, slug: str) -> None: ...

    def get_diary(self, user_id: str, _user_id: str | None = None) -> set[str]: ...

    def get_sync_status(self, user_id: str) -> dict[str, bool | int]: ...

    def upsert_movie(self, movie: dict) -> None: ...

    def get_movie(self, slug: str) -> dict | None: ...

    def get_movies(
        self, min_rating: float | None = None, max_popularity: int | None = None,
        limit: int | None = None,
    ) -> list[dict]: ...

    def get_movies_needing_backfill(self, mode: str, limit: int) -> list[str]: ...

    def set_ingest_progress(self, user_id: str, value: int) -> None: ...

    def get_ingest_progress(self, user_id: str) -> int: ...

    def set_ingest_error(self, user_id: str, error: dict | None) -> None: ...

    def get_ingest_error(self, user_id: str) -> dict | None: ...

    def should_rate_limit(self, user_id: str, lock_ms: int = 500) -> tuple[bool, int]: ...

    def allow_scrape_request(self, user_id: str, min_interval_seconds: float = 1.0) -> tuple[bool, float]: ...

    def claim_ingest(self, user_id: str) -> bool: ...

    def release_ingest(self, user_id: str) -> None: ...

    def record_genre_preference(self, user_id: str, genres: list[str]) -> None: ...

    def get_genre_weights(self, user_id: str, _user_id: str | None = None) -> dict[str, int]: ...

    def weighted_shuffle(
        self, user_id: str, movies: list[dict], _user_id: str | None = None
    ) -> list[dict]: ...

    def save_user_session(self, username: str, encrypted_session: str) -> None: ...

    def get_all_user_sessions(self) -> list[dict]: ...

    def get_placeholder_movie_slugs(self, limit: int = 200) -> list[str]: ...

    def get_underscraped_lists(self, limit: int = 50, min_coverage: float = 0.96) -> list[dict]: ...

    def upsert_list_summary(self, list_summary: dict) -> None: ...

    def update_list_scrape_count(self, list_id: str, count: int) -> None: ...

    def get_list_summary(self, list_id: str) -> dict | None: ...

    def get_lists(
        self, offset: int = 0, limit: int = 50, q: str | None = None
    ) -> list[dict]: ...

    def delete_list(self, list_id: str) -> None: ...

    def replace_list_memberships(self, list_id: str, movie_slugs: list[str]) -> None: ...

    def add_list_memberships(self, list_id: str, movie_slugs: list[str]) -> None: ...

    def get_list_memberships(self, list_id: str) -> list[str]: ...

    def batch_add_watchlist(self, user_id: str, slugs: list[str]) -> dict: ...

    def batch_add_diary(self, user_id: str, slugs: list[str]) -> dict: ...

    def get_movies_by_slugs(self, slugs: list[str]) -> dict[str, dict]: ...

    def get_deck_movies(
        self, list_id: str, seen: set[str] | list[str], sample_size: int = 200
    ) -> list[dict]: ...


@dataclass
class InMemoryStore:
    """In-memory implementation of Store for testing and development."""

    exclusions: dict[str, set[str]] = field(default_factory=dict)
    watchlist: dict[str, set[str]] = field(default_factory=dict)
    diary: dict[str, set[str]] = field(default_factory=dict)
    movies: dict[str, dict] = field(default_factory=dict)
    actions: list[dict] = field(default_factory=list)
    ingest_progress: dict[str, int] = field(default_factory=dict)
    ingest_progress_updated_at: dict[str, float] = field(default_factory=dict)
    ingest_errors: dict[str, dict] = field(default_factory=dict)
    last_action_at: dict[str, float] = field(default_factory=dict)
    last_scrape_at: dict[str, float] = field(default_factory=dict)
    ingest_running: set[str] = field(default_factory=set)
    genre_weights: dict[str, dict[str, int]] = field(default_factory=dict)
    list_summaries: dict[str, dict[str, Any]] = field(default_factory=dict)
    list_memberships: dict[str, list[str]] = field(default_factory=dict)
    user_sessions: dict[str, str] = field(default_factory=dict)
    last_synced_at: dict[str, float] = field(default_factory=dict)
    writeback_events: dict[tuple[str, str, str], dict] = field(default_factory=dict)
    lock: threading.Lock = field(default_factory=threading.Lock)

    def save_user_session(self, username: str, encrypted_session: str) -> None:
        """Store encrypted session for a user (in-memory)."""
        with self.lock:
            self.user_sessions[username] = encrypted_session

    def get_all_user_sessions(self) -> list[dict]:
        with self.lock:
            return [
                {"username": u, "encrypted_session": s}
                for u, s in self.user_sessions.items()
                if s
            ]

    def get_users_due_for_sync(self, limit: int = 25) -> list[dict]:
        """Return users with a session, stalest first (never synced first)."""
        with self.lock:
            rows = [
                {"username": u, "encrypted_session": s}
                for u, s in self.user_sessions.items()
                if s
            ]
            rows.sort(key=lambda row: self.last_synced_at.get(row["username"], 0.0))
            return rows[:max(0, limit)]

    def mark_user_synced(self, username: str) -> None:
        with self.lock:
            self.last_synced_at[username] = time.time()

    def get_placeholder_movie_slugs(self, limit: int = 200) -> list[str]:
        """Return movies whose metadata was never backfilled (placeholder title/no poster)."""
        placeholders: list[str] = []
        with self.lock:
            for slug, movie in self.movies.items():
                if len(placeholders) >= limit:
                    break
                expected_placeholder_title = slug.replace("-", " ").title()
                if movie.get("title") == expected_placeholder_title and not movie.get("poster_url"):
                    placeholders.append(slug)
        return placeholders

    def get_underscraped_lists(self, limit: int = 50, min_coverage: float = 0.96) -> list[dict]:
        """Return list summaries where scraped_film_count < min_coverage * film_count."""
        out: list[dict] = []
        threshold = max(0.0, min(1.0, float(min_coverage)))
        with self.lock:
            for summary in self.list_summaries.values():
                if len(out) >= limit:
                    break
                film_count = int(summary.get("film_count", 0) or 0)
                scraped = int(summary.get("scraped_film_count", 0) or 0)
                if film_count > 0 and scraped < film_count * threshold:
                    out.append(dict(summary))
        return out

    def resolve_user_id(self, user_id: str) -> str:
        """In-memory store keys on the username, so the id is the username."""
        return user_id

    def find_user_id(self, user_id: str) -> str | None:
        return user_id

    def add_exclusion(self, user_id: str, slug: str) -> None:
        """Add a movie to user's exclusion list."""
        with self.lock:
            self.exclusions.setdefault(user_id, set()).add(slug)

    def add_watchlist(self, user_id: str, slug: str) -> None:
        """Add a movie to user's watchlist."""
        with self.lock:
            self.watchlist.setdefault(user_id, set()).add(slug)

    def add_diary(self, user_id: str, slug: str) -> None:
        """Add a movie to user's diary (watched films)."""
        with self.lock:
            self.diary.setdefault(user_id, set()).add(slug)

    def get_exclusions(self, user_id: str, _user_id: str | None = None) -> set[str]:
        """Get user's exclusion list (movies to skip)."""
        with self.lock:
            return set(self.exclusions.get(user_id, set()))

    def get_watchlist(self, user_id: str, _user_id: str | None = None) -> set[str]:
        """Get user's watchlist (saved to watch)."""
        with self.lock:
            return set(self.watchlist.get(user_id, set()))

    def get_diary(self, user_id: str, _user_id: str | None = None) -> set[str]:
        """Get user's diary (already watched films)."""
        with self.lock:
            return set(self.diary.get(user_id, set()))

    def merge_guest(self, guest_id: str, target_id: str) -> dict[str, int]:
        """Move a guest's memberships into a verified account."""
        if guest_id == target_id:
            return {"watchlist": 0, "diary": 0, "exclusions": 0}
        counts: dict[str, int] = {}
        with self.lock:
            for name, table in (
                ("watchlist", self.watchlist),
                ("diary", self.diary),
                ("exclusions", self.exclusions),
            ):
                source = table.pop(guest_id, set())
                target = table.setdefault(target_id, set())
                before = len(target)
                target.update(source)
                counts[name] = len(target) - before
            self.user_sessions.pop(guest_id, None)
            self.last_synced_at.pop(guest_id, None)
        return counts

    def record_writeback(
        self, user_id: str, movie_slug: str, action: str, status: str,
        error: str | None = None, extension_version: str | None = None,
    ) -> dict:
        with self.lock:
            key = (user_id, movie_slug, action)
            existing = self.writeback_events.get(key)
            attempts = int((existing or {}).get("attempts", 0)) + 1
            self.writeback_events[key] = {
                "user_id": user_id,
                "movie_slug": movie_slug,
                "action": action,
                "status": status,
                "attempts": attempts,
                "error": error,
                "extension_version": extension_version,
                "updated_at": time.time(),
            }
            return dict(self.writeback_events[key])

    def get_writeback(self, user_id: str, movie_slug: str, action: str) -> dict | None:
        with self.lock:
            row = self.writeback_events.get((user_id, movie_slug, action))
            return dict(row) if row else None

    def get_sync_status(self, user_id: str) -> dict[str, bool | int]:
        """Count memberships without creating state or copying all movie slugs."""
        with self.lock:
            watchlist = len(self.watchlist.get(user_id, ()))
            diary = len(self.diary.get(user_id, ()))
        return {"has_synced": bool(watchlist or diary), "watchlist_count": watchlist,
                "diary_count": diary}

    def upsert_movie(self, movie: dict) -> None:
        normalized = normalize_movie_record(movie)
        status = movie.get("metadata_status")
        if status:
            normalized["metadata_status"] = status
        elif normalized.get("synopsis") and normalized.get("poster_url"):
            normalized["metadata_status"] = "complete"
        with self.lock:
            self.movies[normalized["slug"]] = normalized

    def get_movie(self, slug: str) -> dict | None:
        with self.lock:
            movie = self.movies.get(slug)
        return normalize_movie_record(movie) if movie else None

    def get_movies(
        self, min_rating: float | None = None, max_popularity: int | None = None,
        limit: int | None = None,
    ) -> list[dict]:
        with self.lock:
            movies = list(self.movies.values())
        normalized = [normalize_movie_record(movie) for movie in movies]
        if min_rating is not None:
            normalized = [movie for movie in normalized if movie["rating"] >= min_rating]
        if max_popularity is not None:
            normalized = [movie for movie in normalized if movie["popularity"] <= max_popularity]
        return normalized[:limit] if limit is not None else normalized

    def get_movies_needing_backfill(self, mode: str, limit: int) -> list[str]:
        with self.lock:
            movies = list(self.movies.values())
        return [movie["slug"] for movie in movies if movie.get("slug") and _movie_needs_backfill(movie, mode)][:limit]

    def set_ingest_progress(self, user_id: str, value: int) -> None:
        with self.lock:
            # -1 is the error sentinel; preserve it so the client can detect failure
            self.ingest_progress[user_id] = -1 if value == -1 else max(0, min(100, value))
            self.ingest_progress_updated_at[user_id] = time.time()

    def get_ingest_progress(self, user_id: str) -> int:
        with self.lock:
            return self.ingest_progress.get(user_id, 0)

    def set_ingest_error(self, user_id: str, error: dict | None) -> None:
        with self.lock:
            if error is None:
                self.ingest_errors.pop(user_id, None)
            else:
                self.ingest_errors[user_id] = dict(error)

    def get_ingest_error(self, user_id: str) -> dict | None:
        with self.lock:
            error = self.ingest_errors.get(user_id)
        return dict(error) if error else None

    def should_rate_limit(self, user_id: str, lock_ms: int = 500) -> tuple[bool, int]:
        now = time.time() * 1000
        with self.lock:
            previous = self.last_action_at.get(user_id, 0)
            delta = now - previous
            if delta < lock_ms:
                return True, int(lock_ms - delta)
            self.last_action_at[user_id] = now
            return False, 0

    def allow_scrape_request(self, user_id: str, min_interval_seconds: float = 1.0) -> tuple[bool, float]:
        now = time.time()
        with self.lock:
            previous = self.last_scrape_at.get(user_id, 0.0)
            delta = now - previous
            if delta < min_interval_seconds:
                return False, min_interval_seconds - delta
            self.last_scrape_at[user_id] = now
            return True, 0.0

    def claim_ingest(self, user_id: str) -> bool:
        with self.lock:
            if user_id in self.ingest_running:
                return False
            self.ingest_running.add(user_id)
            return True

    def release_ingest(self, user_id: str) -> None:
        with self.lock:
            self.ingest_running.discard(user_id)

    def record_genre_preference(self, user_id: str, genres: list[str]) -> None:
        with self.lock:
            bucket = self.genre_weights.setdefault(user_id, {})
            for genre in genres:
                bucket[genre] = bucket.get(genre, 0) + 1

    def get_genre_weights(self, user_id: str, _user_id: str | None = None) -> dict[str, int]:
        """Get user's genre weights from in-memory store."""
        with self.lock:
            return dict(self.genre_weights.get(user_id, {}))

    def weighted_shuffle(
        self, user_id: str, movies: list[dict], _user_id: str | None = None
    ) -> list[dict]:
        with self.lock:
            weights = self.genre_weights.get(user_id, {})

        if not weights:
            random.shuffle(movies)
            return movies

        def score(movie: dict) -> int:
            return sum(weights.get(g, 0) for g in movie.get("genres", []))

        boosted = sorted(movies, key=score, reverse=True)
        head = boosted[:8]
        tail = boosted[8:]
        random.shuffle(tail)
        return head + tail

    def upsert_list_summary(self, list_summary: dict) -> None:
        normalized = {
            "list_id": list_summary.get("list_id", ""),
            "slug": list_summary.get("slug", ""),
            "url": list_summary.get("url", ""),
            "title": list_summary.get("title", ""),
            "owner_name": list_summary.get("owner_name", ""),
            "owner_slug": list_summary.get("owner_slug", ""),
            "description": list_summary.get("description", "") or "",
            "film_count": int(list_summary.get("film_count", 0) or 0),
            "like_count": int(list_summary.get("like_count", 0) or 0),
            "comment_count": int(list_summary.get("comment_count", 0) or 0),
            "is_official": bool(list_summary.get("is_official", False)),
            "tags": list_summary.get("tags", []) if isinstance(list_summary.get("tags", []), list) else [],
            "scraped_film_count": int(list_summary.get("scraped_film_count", 0) or 0),
        }
        with self.lock:
            self.list_summaries[normalized["list_id"]] = normalized

    def update_list_scrape_count(self, list_id: str, count: int) -> None:
        with self.lock:
            if list_id in self.list_summaries:
                self.list_summaries[list_id]["scraped_film_count"] = count

    def get_list_summary(self, list_id: str) -> dict | None:
        with self.lock:
            summary = self.list_summaries.get(list_id)
        return dict(summary) if summary else None

    def get_lists(
        self, offset: int = 0, limit: int = 50, q: str | None = None
    ) -> list[dict]:
        with self.lock:
            items = [dict(summary) for summary in self.list_summaries.values()]
        if q:
            q_lower = q.lower()
            items = [
                item for item in items
                if q_lower in (item.get("title") or "").lower()
                or q_lower in (item.get("description") or "").lower()
            ]
        items.sort(key=lambda item: (
            not item.get("is_official", False),
            -(item.get("like_count") or 0),
            item.get("title") or "",
        ))
        return items[offset:offset + limit]

    def replace_list_memberships(self, list_id: str, movie_slugs: list[str]) -> None:
        deduped = list(dict.fromkeys(slug for slug in movie_slugs if slug))
        self._bulk_ensure_movies(deduped)
        with self.lock:
            self.list_memberships[list_id] = deduped

    def add_list_memberships(self, list_id: str, movie_slugs: list[str]) -> None:
        deduped = list(dict.fromkeys(slug for slug in movie_slugs if slug))
        self._bulk_ensure_movies(deduped)
        with self.lock:
            existing = self.list_memberships.get(list_id, [])
            seen = set(existing)
            added = []
            for slug in deduped:
                if slug not in seen:
                    seen.add(slug)
                    added.append(slug)
            if added:
                self.list_memberships[list_id] = list(existing) + added

    def get_list_memberships(self, list_id: str) -> list[str]:
        with self.lock:
            memberships = self.list_memberships.get(list_id, [])
        return list(memberships)

    def _bulk_ensure_movies(self, slugs: list[str]) -> list[str]:
        """Bulk insert stub movies for missing slugs. Returns list of missing metadata slugs."""
        if not slugs:
            return []
        missing = []
        with self.lock:
            for slug in slugs:
                if slug in self.movies:
                    continue
                missing.append(slug)
                self.movies[slug] = normalize_movie_record({
                    "slug": slug,
                    "title": slug.replace("-", " ").title(),
                })
        return missing

    def batch_add_watchlist(self, user_id: str, slugs: list[str]) -> dict:
        """Add many watchlist slugs using bulk operations."""
        valid_slugs = [s.strip() for s in slugs if s and s.strip()]
        if not valid_slugs:
            return {"added": 0, "errors": [], "missing_metadata": [], "total": 0}

        missing_metadata = self._bulk_ensure_movies(valid_slugs)
        with self.lock:
            self.watchlist.setdefault(user_id, set()).update(valid_slugs)

        return {
            "added": len(valid_slugs),
            "errors": [],
            "missing_metadata": missing_metadata,
            "total": len(slugs)
        }

    def batch_add_diary(self, user_id: str, slugs: list[str]) -> dict:
        """Add many diary slugs using bulk operations."""
        valid_slugs = [s.strip() for s in slugs if s and s.strip()]
        if not valid_slugs:
            return {"added": 0, "errors": [], "missing_metadata": [], "total": 0}

        missing_metadata = self._bulk_ensure_movies(valid_slugs)
        with self.lock:
            self.diary.setdefault(user_id, set()).update(valid_slugs)

        return {
            "added": len(valid_slugs),
            "errors": [],
            "missing_metadata": missing_metadata,
            "total": len(slugs)
        }

    def get_movies_by_slugs(self, slugs: list[str]) -> dict[str, dict]:
        """Return a slug→movie dict for all requested slugs (in-memory)."""
        with self.lock:
            return {
                slug: normalize_movie_record(self.movies[slug])
                for slug in slugs
                if slug in self.movies
            }

    def get_deck_movies(
        self, list_id: str, seen: set[str] | list[str], sample_size: int = 200
    ) -> list[dict]:
        """Return a random sample of unseen list movies (in-memory)."""
        seen_slugs = set(seen)
        with self.lock:
            movies = [
                normalize_movie_record(self.movies[slug])
                for slug in self.list_memberships.get(list_id, [])
                if slug not in seen_slugs and slug in self.movies
            ]
        random.shuffle(movies)
        return movies[:sample_size]

    def cleanup_expired_progress(self, ttl_seconds: float = 3600.0) -> int:
        """Remove ingest progress entries older than TTL. Returns count removed."""
        cutoff = time.time() - ttl_seconds
        removed = 0

        with self.lock:
            to_remove = [
                user_id for user_id, last_updated
                in self.ingest_progress_updated_at.items()
                if last_updated < cutoff
            ]

            for user_id in to_remove:
                del self.ingest_progress[user_id]
                del self.ingest_progress_updated_at[user_id]
                removed += 1

        return removed

    # NOTE: archive_old_actions is a future cleanup hook for the `actions` list.
    # The list is currently never populated by any active code path (queue.enqueue
    # was removed in Cycle 2). Wire this to a scheduler when the actions list gains
    # active writers.
    def archive_old_actions(self, keep_days: float = 7.0) -> int:
        """Remove action entries older than keep_days. Returns remaining count."""
        cutoff = time.time() - (keep_days * 86400)

        with self.lock:
            self.actions = [
                action for action in self.actions
                if action.get("timestamp", 0) >= cutoff
                or "timestamp" not in action
            ]

        return len(self.actions)


@dataclass
class SupabaseStore:
    """Supabase-based implementation of Store for production persistence."""

    ingest_progress: dict = field(default_factory=dict)
    ingest_errors: dict = field(default_factory=dict)
    last_action_at: dict = field(default_factory=dict)
    last_scrape_at: dict = field(default_factory=dict)
    ingest_running: set = field(default_factory=set)
    genre_weights: dict = field(default_factory=dict)
    lock: threading.Lock = field(default_factory=threading.Lock)

    def __init__(self):
        self.client = get_supabase_client()
        self._redis: RedisState | None = get_redis_state()
        self.ingest_progress = {}
        self.ingest_errors = {}
        self.last_action_at = {}
        self.last_scrape_at = {}
        self.ingest_running = set()
        self.genre_weights = {}
        self.lock = threading.Lock()

    def cleanup_expired_progress(self, ttl_seconds: float = 3600.0) -> int:
        """No-op for Supabase; progress is stateless."""
        return 0

    def get_sync_status(self, user_id: str) -> dict[str, bool | int]:
        """Read exact counts without membership payloads or implicit user inserts."""
        users = (self.client.table("users").select("id")
                 .eq("letterboxd_username", user_id).limit(1).execute()).data
        counts = {"watchlist_count": 0, "diary_count": 0}
        if users:
            for table in ("watchlist", "diary"):
                response = (self.client.table(table).select("movie_slug", count="exact", head=True)
                            .eq("user_id", users[0]["id"]).execute())
                count = response.count
                if type(count) is not int or count < 0:
                    raise ValueError("Membership count unavailable")
                counts[f"{table}_count"] = count
        return {"has_synced": any(counts.values()), **counts}

    def resolve_user_id(self, user_id: str) -> str:
        """Resolve the database user id for a Letterboxd username."""
        return self._get_or_create_user_id(user_id)

    def find_user_id(self, user_id: str) -> str | None:
        """Return the id only for an existing username; never insert."""
        rows = (
            self.client.table("users")
            .select("id")
            .eq("letterboxd_username", user_id)
            .limit(1)
            .execute()
        ).data
        return rows[0]["id"] if rows else None

    def _get_or_create_user_id(self, letterboxd_username: str) -> str:
        """Read an existing user before creating one, handling a concurrent insert."""
        existing = (
            self.client.table("users")
            .select("id")
            .eq("letterboxd_username", letterboxd_username)
            .limit(1)
            .execute()
        )
        if existing.data:
            return existing.data[0]["id"]
        try:
            created = self.client.table("users").insert(
                {"letterboxd_username": letterboxd_username}
            ).select("id").execute()
            if created.data:
                return created.data[0]["id"]
        except Exception as insert_error:
            race_error = insert_error
        else:
            race_error = None
        row = (
            self.client.table("users")
            .select("id")
            .eq("letterboxd_username", letterboxd_username)
            .limit(1)
            .execute()
        )
        if row.data:
            return row.data[0]["id"]
        if race_error:
            raise race_error
        raise ValueError(f"Could not create user {letterboxd_username!r}")

    def save_user_session(self, username: str, encrypted_session: str) -> None:
        """Store encrypted session in Supabase users table."""
        actual_user_id = self._get_or_create_user_id(username)
        self.client.table("users").update(
            {"letterboxd_session": encrypted_session}
        ).eq("id", actual_user_id).execute()
        print(f"[store] saved encrypted session for user {username}", flush=True)

    def get_all_user_sessions(self) -> list[dict]:
        """Return every user with a non-null letterboxd_session blob."""
        response = (
            self.client.table("users")
            .select("id, letterboxd_username, letterboxd_session")
            .not_.is_("letterboxd_session", "null")
            .execute()
        )
        rows = response.data or []
        out = []
        for row in rows:
            if row.get("letterboxd_session") and row.get("letterboxd_username"):
                out.append({
                    "user_id": row.get("id"),
                    "username": row.get("letterboxd_username"),
                    "encrypted_session": row.get("letterboxd_session"),
                })
        print(f"[store] get_all_user_sessions: {len(out)} users with sessions", flush=True)
        return out

    def get_users_due_for_sync(self, limit: int = 25) -> list[dict]:
        response = (
            self.client.table("users")
            .select("id, letterboxd_username, letterboxd_session, last_synced_at")
            .not_.is_("letterboxd_session", "null")
            .order("last_synced_at", desc=False, nullsfirst=True)
            .limit(max(0, limit))
            .execute()
        )
        rows = response.data or []
        return [
            {
                "user_id": row["id"],
                "username": row["letterboxd_username"],
                "encrypted_session": row["letterboxd_session"],
            }
            for row in rows
            if row.get("letterboxd_session") and row.get("letterboxd_username")
        ]

    def mark_user_synced(self, username: str) -> None:
        self.client.table("users").update(
            {"last_synced_at": datetime.now(timezone.utc).isoformat()}
        ).eq("letterboxd_username", username).execute()

    def get_placeholder_movie_slugs(self, limit: int = 200) -> list[str]:
        """Return movies that only have the placeholder title from _ensure_movie_placeholder.

        Detection: poster_url is NULL and popularity = 0 and genres = []. The title
        derived from the slug is hard to filter in SQL, so we pull candidates and
        check client-side.
        """
        response = (
            self.client.table("movies")
            .select("slug, title, poster_url, popularity, genres")
            .is_("poster_url", "null")
            .limit(max(limit * 2, limit))
            .execute()
        )
        rows = response.data or []
        placeholders: list[str] = []
        for row in rows:
            slug = row.get("slug", "")
            if not slug:
                continue
            expected = slug.replace("-", " ").title()
            if row.get("title") == expected and not row.get("genres"):
                placeholders.append(slug)
            if len(placeholders) >= limit:
                break
        print(f"[store] get_placeholder_movie_slugs: {len(placeholders)} placeholders", flush=True)
        return placeholders

    def get_underscraped_lists(self, limit: int = 50, min_coverage: float = 0.96) -> list[dict]:
        """Return list summaries where scraped_film_count < min_coverage * film_count."""
        threshold = max(0.0, min(1.0, float(min_coverage)))
        response = (
            self.client.table("list_summaries")
            .select("*")
            .gt("film_count", 0)
            .order("film_count", desc=False)
            .limit(500)
            .execute()
        )
        rows = response.data or []
        out = []
        for row in rows:
            film_count = int(row.get("film_count", 0) or 0)
            scraped = int(row.get("scraped_film_count", 0) or 0)
            if film_count > 0 and scraped < film_count * threshold:
                out.append(row)
            if len(out) >= limit:
                break
        print(
            f"[store] get_underscraped_lists: {len(out)} lists under {int(threshold * 100)}% scraped",
            flush=True,
        )
        return out

    def add_exclusion(self, user_id: str, slug: str) -> None:
        """Add a movie to user's exclusion list in Supabase.
        
        REQUIRES: Movie must exist in movies table with complete metadata.
        If movie doesn't exist, this will raise an exception.
        Caller is responsible for fetching metadata first.
        """
        actual_user_id = self._get_or_create_user_id(user_id)
        try:
            self.client.table("exclusions").insert({"user_id": actual_user_id, "movie_slug": slug}).execute()
        except Exception as e:
            err = str(e).lower()
            if "duplicate" in err or "unique" in err:
                return  # Already in exclusions, OK
            
            if "foreign key" in err or "23503" in err:
                # Movie doesn't exist - this is now an ERROR, not auto-fixed
                raise ValueError(
                    f"Cannot add {slug} to exclusions: movie metadata not found. "
                    f"Fetch metadata first using scraper.metadata_for_slugs(['{slug}'])"
                ) from e
            
            # Other errors
            print(f"[store] ERROR: exclusion insert failed for {slug}: {e}", flush=True)
            raise

    def get_exclusions(self, user_id: str, _user_id: str | None = None) -> set[str]:
        """Get user's exclusion list from Supabase."""
        actual_user_id = _user_id or self.resolve_user_id(user_id)
        response = self.client.table("exclusions").select("movie_slug").eq("user_id", actual_user_id).execute()
        return {row["movie_slug"] for row in response.data}

    def add_watchlist(self, user_id: str, slug: str) -> None:
        """Add a movie to user's watchlist in Supabase.
        
        REQUIRES: Movie must exist in movies table with complete metadata.
        If movie doesn't exist, this will raise an exception.
        Caller is responsible for fetching metadata first.
        """
        actual_user_id = self._get_or_create_user_id(user_id)
        try:
            self.client.table("watchlist").insert({
                "user_id": actual_user_id,
                "movie_slug": slug
            }).execute()
        except Exception as e:
            err = str(e).lower()
            if "duplicate" in err or "unique" in err:
                return  # Already in watchlist, OK
            
            if "foreign key" in err or "23503" in err:
                try:
                    self.upsert_movie({"slug": slug, "title": slug.replace("-", " ").title()})
                    self.client.table("watchlist").insert({
                        "user_id": actual_user_id,
                        "movie_slug": slug
                    }).execute()
                except Exception:
                    print(f"[store] placeholder movie insert failed for {slug}", flush=True)
                raise ValueError(
                    f"Cannot add {slug} to watchlist: movie metadata not found. "
                    f"Fetch metadata first using scraper.metadata_for_slugs(['{slug}'])"
                ) from e
            
            # Other errors
            print(f"[store] ERROR: watchlist insert failed for {slug}: {e}", flush=True)
            raise

    def get_watchlist(self, user_id: str, _user_id: str | None = None) -> set[str]:
        """Get user's watchlist from Supabase."""
        actual_user_id = _user_id or self.resolve_user_id(user_id)
        response = self.client.table("watchlist").select("movie_slug").eq("user_id", actual_user_id).execute()
        print(f"[store] get_watchlist: {len(response.data)} slugs for user_id={actual_user_id}", flush=True)
        return {row["movie_slug"] for row in response.data}

    def add_diary(self, user_id: str, slug: str) -> None:
        """Add a movie to user's diary in Supabase.
        
        REQUIRES: Movie must exist in movies table with complete metadata.
        If movie doesn't exist, this will raise an exception.
        Caller is responsible for fetching metadata first.
        """
        actual_user_id = self._get_or_create_user_id(user_id)
        try:
            self.client.table("diary").insert({
                "user_id": actual_user_id,
                "movie_slug": slug
            }).execute()
        except Exception as e:
            err = str(e).lower()
            if "duplicate" in err or "unique" in err:
                return  # Already in diary, OK
            
            if "foreign key" in err or "23503" in err:
                try:
                    self.upsert_movie({"slug": slug, "title": slug.replace("-", " ").title()})
                    self.client.table("diary").insert({
                        "user_id": actual_user_id,
                        "movie_slug": slug
                    }).execute()
                except Exception:
                    print(f"[store] placeholder movie insert failed for {slug}", flush=True)
                raise ValueError(
                    f"Cannot add {slug} to diary: movie metadata not found. "
                    f"Fetch metadata first using scraper.metadata_for_slugs(['{slug}'])"
                ) from e
            
            # Other errors
            print(f"[store] ERROR: diary insert failed for {slug}: {e}", flush=True)
            raise

    def get_diary(self, user_id: str, _user_id: str | None = None) -> set[str]:
        """Get user's diary from Supabase."""
        actual_user_id = _user_id or self.resolve_user_id(user_id)
        response = self.client.table("diary").select("movie_slug").eq("user_id", actual_user_id).execute()
        print(f"[store] get_diary: {len(response.data)} slugs for user_id={actual_user_id}", flush=True)
        return {row["movie_slug"] for row in response.data}

    def merge_guest(self, guest_id: str, target_id: str) -> dict[str, int]:
        if guest_id == target_id:
            return {"watchlist": 0, "diary": 0, "exclusions": 0}
        guest_db_id = self.find_user_id(guest_id)
        if not guest_db_id:
            return {"watchlist": 0, "diary": 0, "exclusions": 0}
        target_db_id = self._get_or_create_user_id(target_id)
        counts: dict[str, int] = {}
        for table in ("watchlist", "diary", "exclusions"):
            rows = (
                self.client.table(table).select("movie_slug")
                .eq("user_id", guest_db_id).execute()
            ).data or []
            slugs = [row["movie_slug"] for row in rows if row.get("movie_slug")]
            if slugs:
                self._bulk_ensure_movies(slugs)
                records = [{"user_id": target_db_id, "movie_slug": slug} for slug in slugs]
                for start in range(0, len(records), 200):
                    self.client.table(table).upsert(
                        records[start:start + 200], on_conflict="user_id,movie_slug",
                        ignore_duplicates=True, returning="minimal",
                    ).execute()
            self.client.table(table).delete().eq("user_id", guest_db_id).execute()
            counts[table] = len(slugs)
        self.client.table("users").delete().eq("id", guest_db_id).execute()
        return counts

    def record_writeback(
        self, user_id: str, movie_slug: str, action: str, status: str,
        error: str | None = None, extension_version: str | None = None,
    ) -> dict:
        actual_user_id = self._get_or_create_user_id(user_id)
        existing = (
            self.client.table("writeback_events")
            .select("attempts")
            .eq("user_id", actual_user_id)
            .eq("movie_slug", movie_slug)
            .eq("action", action)
            .limit(1)
            .execute()
        ).data
        record = {
            "user_id": actual_user_id,
            "movie_slug": movie_slug,
            "action": action,
            "status": status,
            "attempts": int(existing[0]["attempts"]) + 1 if existing else 1,
            "error": error,
            "extension_version": extension_version,
            "updated_at": "now()",
        }
        self.client.table("writeback_events").upsert(
            record, on_conflict="user_id,movie_slug,action"
        ).execute()
        return record

    def get_writeback(self, user_id: str, movie_slug: str, action: str) -> dict | None:
        actual_user_id = self.find_user_id(user_id)
        if not actual_user_id:
            return None
        rows = (
            self.client.table("writeback_events")
            .select("*")
            .eq("user_id", actual_user_id)
            .eq("movie_slug", movie_slug)
            .eq("action", action)
            .limit(1)
            .execute()
        ).data
        return rows[0] if rows else None

    def upsert_movie(self, movie: dict) -> None:
        """Upsert movie metadata to Supabase cache.
        
        Only includes non-empty fields to avoid overwriting existing metadata 
        with placeholders during partial updates (like LID backfills).
        """
        normalized = normalize_movie_record(movie)
        
        # Start with required slug
        record = {"slug": normalized["slug"]}
        
        # Only add fields if they have meaningful data
        if normalized.get("title") and normalized["title"] != normalized["slug"].replace("-", " ").title():
            record["title"] = normalized["title"]
        
        if normalized.get("poster_url"):
            record["poster_url"] = normalized["poster_url"]
        
        if normalized.get("rating") is not None and normalized["rating"] > 0:
            record["rating"] = normalized["rating"]
            
        if normalized.get("popularity") is not None and normalized["popularity"] > 0:
            record["popularity"] = normalized["popularity"]
            
        if normalized.get("genres"):
            record["genres"] = normalized["genres"]
            
        if normalized.get("synopsis"):
            record["synopsis"] = normalized["synopsis"]
            
        if normalized.get("cast"):
            record["cast"] = normalized["cast"]

        if movie.get("year"):
            record["year"] = movie["year"]
            
        if movie.get("director"):
            record["director"] = movie["director"]
            
        if movie.get("lb_film_id"):
            record["lb_film_id"] = movie["lb_film_id"]

        status = movie.get("metadata_status")
        if status:
            record["metadata_status"] = status
        elif normalized.get("synopsis") and normalized.get("poster_url"):
            record["metadata_status"] = "complete"

        self.client.table("movies").upsert(record, on_conflict="slug").execute()

    def get_movie(self, slug: str) -> dict | None:
        """Get movie metadata from Supabase cache."""
        response = self.client.table("movies").select("*").eq("slug", slug).execute()
        if response.data:
            return normalize_movie_record(response.data[0])
        return None

    def get_movies(
        self, min_rating: float | None = None, max_popularity: int | None = None,
        limit: int | None = None,
    ) -> list[dict]:
        """Get an optionally filtered, bounded set of movies from Supabase."""
        if min_rating is not None and limit is not None:
            response = self.client.rpc("discovery_sample", {
                "p_min_rating": min_rating,
                "p_max_popularity": max_popularity,
                "p_sample_size": limit,
            }).execute()
            return [normalize_movie_record(row) for row in (response.data or [])]
        query = self.client.table("movies").select("*")
        if min_rating is not None:
            query = query.gte("rating", min_rating)
        if max_popularity is not None:
            query = query.lte("popularity", max_popularity)
        if limit is not None:
            query = query.limit(limit)
        response = query.execute()
        return [normalize_movie_record(row) for row in (response.data or [])]

    def get_movies_needing_backfill(self, mode: str, limit: int) -> list[str]:
        response = (
            self.client.table("movies")
            .select("slug,title,poster_url,lb_film_id,year,director,synopsis,genres,cast,rating")
            .limit(min(5000, max(limit * 3, limit)))
            .execute()
        )
        return [
            row["slug"] for row in (response.data or [])
            if row.get("slug") and _movie_needs_backfill(row, mode)
        ][:limit]

    def get_movies_by_slugs(self, slugs: list[str]) -> dict[str, dict]:
        """Fetch multiple movies in a single query. Returns slug→movie dict."""
        if not slugs:
            return {}
        results = {}
        # Supabase/PostgREST URIs can exceed length limits if too many slugs are passed in a single .in_()
        # We chunk them into batches of 50 to be safe
        chunk_size = 50
        slugs_list = list(slugs)
        for i in range(0, len(slugs_list), chunk_size):
            chunk = slugs_list[i:i + chunk_size]
            response = (
                self.client.table("movies")
                .select("*")
                .in_("slug", chunk)
                .execute()
            )
            for row in (response.data or []):
                if row.get("slug"):
                    results[row["slug"]] = normalize_movie_record(row)
        return results

    def get_deck_movies(
        self, list_id: str, seen: set[str] | list[str], sample_size: int = 200
    ) -> list[dict]:
        """Fetch a random unseen sample of a list's movies in one query."""
        resp = self.client.rpc(
            "deck_sample",
            {"p_list_id": list_id, "p_seen": list(seen), "p_sample_size": sample_size},
        ).execute()
        return [normalize_movie_record(row) for row in (resp.data or [])]

    def set_ingest_progress(self, user_id: str, value: int) -> None:
        """Persist ingest progress so polling can use any serverless instance."""
        progress = -1 if value == -1 else max(0, min(100, value))
        if self._redis is not None:
            try:
                self._redis.set(f"swiper:ingest:progress:{user_id}", str(progress), 3600)
                return
            except httpx.HTTPError:
                pass  # fall through to Postgres
        self.client.table("user_throttle").upsert({
            "user_id": user_id,
            "ingest_progress": progress,
            "ingest_progress_updated_at": datetime.now(timezone.utc).isoformat(),
        }, on_conflict="user_id").execute()

    def _redis_get_text(self, key: str) -> str | None:
        """Redis GET with fallback semantics: None on miss or Redis error."""
        if self._redis is None:
            return None
        try:
            return self._redis.get(key)
        except httpx.HTTPError:
            return None

    def get_ingest_progress(self, user_id: str) -> int:
        raw = self._redis_get_text(f"swiper:ingest:progress:{user_id}")
        if raw is not None:
            try:
                value = int(raw)
                return value if -1 <= value <= 100 else 0
            except ValueError:
                pass
        response = (self.client.table("user_throttle").select("ingest_progress")
                    .eq("user_id", user_id).limit(1).execute())
        rows = response.data or []
        value = rows[0].get("ingest_progress") if rows else 0
        return value if isinstance(value, int) and -1 <= value <= 100 else 0

    def set_ingest_error(self, user_id: str, error: dict | None) -> None:
        if self._redis is not None:
            try:
                key = f"swiper:ingest:error:{user_id}"
                if error:
                    self._redis.set(key, json.dumps(dict(error)), 3600)
                else:
                    self._redis.delete(key)
                return
            except httpx.HTTPError:
                pass
        self.client.table("user_throttle").upsert({
            "user_id": user_id,
            "ingest_error": dict(error) if error else None,
        }, on_conflict="user_id").execute()

    def get_ingest_error(self, user_id: str) -> dict | None:
        raw = self._redis_get_text(f"swiper:ingest:error:{user_id}")
        if raw is not None:
            try:
                error = json.loads(raw)
                return dict(error) if isinstance(error, dict) else None
            except ValueError:
                pass
        response = (self.client.table("user_throttle").select("ingest_error")
                    .eq("user_id", user_id).limit(1).execute())
        rows = response.data or []
        error = rows[0].get("ingest_error") if rows else None
        return dict(error) if isinstance(error, dict) else None

    def should_rate_limit(self, user_id: str, lock_ms: int = 500) -> tuple[bool, int]:
        """Atomically claim a swipe slot (Redis first, Postgres fallback)."""
        if self._redis is not None:
            try:
                claimed = self._redis.claim(
                    f"swiper:throttle:action:{user_id}", int(lock_ms)
                )
                return (False, 0) if claimed else (True, int(lock_ms))
            except httpx.HTTPError:
                pass
        response = self.client.rpc("throttle_claim", {
            "p_user_id": user_id,
            "p_column": "last_action_at",
            "p_window_seconds": lock_ms / 1000.0,
        }).execute()
        if response.data:
            return False, 0
        return True, int(lock_ms)

    def allow_scrape_request(self, user_id: str, min_interval_seconds: float = 1.0) -> tuple[bool, float]:
        """Atomically claim a scrape slot (Redis first, Postgres fallback)."""
        if self._redis is not None:
            try:
                claimed = self._redis.claim(
                    f"swiper:throttle:scrape:{user_id}",
                    int(float(min_interval_seconds) * 1000),
                )
                return (True, 0.0) if claimed else (False, float(min_interval_seconds))
            except httpx.HTTPError:
                pass
        response = self.client.rpc("throttle_claim", {
            "p_user_id": user_id,
            "p_column": "last_scrape_at",
            "p_window_seconds": float(min_interval_seconds),
        }).execute()
        if response.data:
            return True, 0.0
        return False, float(min_interval_seconds)

    def claim_ingest(self, user_id: str) -> bool:
        """Atomically claim the ingest lease; stale after 120 s."""
        if self._redis is not None:
            try:
                return self._redis.claim(
                    f"swiper:ingest:running:{user_id}", 120_000
                )
            except httpx.HTTPError:
                pass
        response = self.client.rpc("throttle_claim", {
            "p_user_id": user_id,
            "p_column": "ingest_running_at",
            "p_window_seconds": 120.0,
        }).execute()
        return bool(response.data)

    def release_ingest(self, user_id: str) -> None:
        if self._redis is not None:
            try:
                self._redis.delete(f"swiper:ingest:running:{user_id}")
                return
            except httpx.HTTPError:
                pass
        self.client.rpc("throttle_release", {"p_user_id": user_id}).execute()

    def record_genre_preference(self, user_id: str, genres: list[str]) -> None:
        """Record user's genre preferences in Supabase."""
        actual_user_id = self._get_or_create_user_id(user_id)
        weights = self.get_genre_weights(user_id)
        now = datetime.now(timezone.utc).isoformat()
        records: dict[str, dict] = {}
        for genre in genres:
            weights[genre] = weights.get(genre, 0) + 1
            records[genre] = {
                "user_id": actual_user_id,
                "genre": genre,
                "score": weights[genre],
                "updated_at": now,
            }
        if not records:
            return
        try:
            self.client.table("genre_preferences").upsert(
                list(records.values()), on_conflict="user_id,genre"
            ).execute()
        except Exception as e:
            print(f"[store] genre_preference upsert failed: {e}", flush=True)

    def get_genre_weights(self, user_id: str, _user_id: str | None = None) -> dict[str, int]:
        """Get user's genre weights from Supabase."""
        actual_user_id = _user_id or self.find_user_id(user_id)
        if actual_user_id is None:
            return {}
        response = self.client.table("genre_preferences").select("genre", "score").eq("user_id", actual_user_id).execute()
        return {row["genre"]: int(row["score"]) for row in response.data}

    def weighted_shuffle(
        self, user_id: str, movies: list[dict], _user_id: str | None = None
    ) -> list[dict]:
        """Shuffle movies with genre bias using persisted genre weights."""
        weights = self.get_genre_weights(user_id, _user_id=_user_id)

        if not weights:
            random.shuffle(movies)
            return movies

        def score(movie: dict) -> int:
            return sum(weights.get(g, 0) for g in movie.get("genres", []))

        boosted = sorted(movies, key=score, reverse=True)
        head = boosted[:8]
        tail = boosted[8:]
        random.shuffle(tail)
        return head + tail

    # Flips to True on first PGRST204 to avoid retrying until the migration is run.
    _scraped_col_missing: bool = False

    def upsert_list_summary(self, list_summary: dict) -> None:
        normalized = {
            "list_id": list_summary.get("list_id", ""),
            "slug": list_summary.get("slug", ""),
            "url": list_summary.get("url", ""),
            "title": list_summary.get("title", ""),
            "owner_name": list_summary.get("owner_name", ""),
            "owner_slug": list_summary.get("owner_slug", ""),
            "description": list_summary.get("description", "") or "",
            "film_count": int(list_summary.get("film_count", 0) or 0),
            "like_count": int(list_summary.get("like_count", 0) or 0),
            "comment_count": int(list_summary.get("comment_count", 0) or 0),
            "is_official": bool(list_summary.get("is_official", False)),
            "tags": list_summary.get("tags", []) if isinstance(list_summary.get("tags", []), list) else [],
            "updated_at": "now()",
        }
        if "scraped_film_count" in list_summary and not SupabaseStore._scraped_col_missing:
            normalized["scraped_film_count"] = int(list_summary["scraped_film_count"] or 0)
        if not normalized["list_id"]:
            return
        try:
            self.client.table("list_summaries").upsert(normalized, on_conflict="list_id").execute()
        except Exception as exc:
            if "PGRST204" in str(exc) and "scraped_film_count" in str(exc):
                # Column not yet migrated on this Supabase instance. Drop the field
                # and retry; remember for subsequent calls so we don't log-spam.
                print(
                    "[store] scraped_film_count column missing — run migration 000. "
                    "Falling back to schema-without-it for this instance.",
                    flush=True,
                )
                SupabaseStore._scraped_col_missing = True
                normalized.pop("scraped_film_count", None)
                self.client.table("list_summaries").upsert(normalized, on_conflict="list_id").execute()
                return
            raise

    def update_list_scrape_count(self, list_id: str, count: int) -> None:
        if SupabaseStore._scraped_col_missing:
            return
        try:
            self.client.table("list_summaries").update(
                {"scraped_film_count": count}
            ).eq("list_id", list_id).execute()
        except Exception as exc:
            if "PGRST204" in str(exc) and "scraped_film_count" in str(exc):
                print(
                    "[store] scraped_film_count column missing — skipping update. "
                    "Run migration 000 on Supabase to enable list-scrape tracking.",
                    flush=True,
                )
                SupabaseStore._scraped_col_missing = True
                return
            raise

    def get_list_summary(self, list_id: str) -> dict | None:
        response = self.client.table("list_summaries").select("*").eq("list_id", list_id).execute()
        return response.data[0] if response.data else None

    def get_lists(
        self, offset: int = 0, limit: int = 50, q: str | None = None
    ) -> list[dict]:
        query = self.client.table("list_summaries").select("*")
        if q:
            query = query.or_(f"title.ilike.%{q}%,description.ilike.%{q}%")
        response = (
            query.order("is_official", desc=True)
            .order("like_count", desc=True)
            .order("title")
            .range(offset, offset + limit - 1)
            .execute()
        )
        return list(response.data)

    def delete_list(self, list_id: str) -> None:
        self.client.table("list_summaries").delete().eq("list_id", list_id).execute()
        # list_memberships are deleted automatically via Supabase foreign key CASCADE

    def replace_list_memberships(self, list_id: str, movie_slugs: list[str]) -> None:
        seen: set[str] = set()
        deduped: list[str] = []
        for slug in movie_slugs:
            if slug and slug not in seen:
                seen.add(slug)
                deduped.append(slug)

        self._bulk_ensure_movies(deduped)

        self.client.rpc(
            "replace_list_memberships_atomic",
            {"p_list_id": list_id, "p_slugs": deduped},
        ).execute()

    def add_list_memberships(self, list_id: str, movie_slugs: list[str]) -> None:
        deduped = list(dict.fromkeys(slug for slug in movie_slugs if slug))
        self._bulk_ensure_movies(deduped)
        # position is NOT NULL, so the current rows must be read once to offset it.
        existing = self.get_list_memberships(list_id)
        existing_set = set(existing)
        new = [slug for slug in deduped if slug not in existing_set]
        if not new:
            return

        start = len(existing)
        records = [
            {"list_id": list_id, "movie_slug": slug, "position": start + i}
            for i, slug in enumerate(new)
        ]
        for offset in range(0, len(records), 200):
            self.client.table("list_memberships").upsert(
                records[offset:offset + 200],
                on_conflict="list_id,movie_slug",
                ignore_duplicates=True,
                returning="minimal",
            ).execute()

    def get_list_memberships(self, list_id: str) -> list[str]:
        response = (
            self.client.table("list_memberships")
            .select("movie_slug")
            .eq("list_id", list_id)
            .order("position")
            .execute()
        )
        return [row["movie_slug"] for row in response.data]

    def _bulk_ensure_movies(self, slugs: list[str]) -> list[str]:
        """Insert only absent movies; return the new placeholders for enrichment.

        Conflict handling is atomic, so another sync's metadata cannot be replaced
        by a placeholder. Bounded POST bodies avoid long slug-filter URLs, and
        selecting only inserted slugs keeps the response small.
        """
        unique_slugs = list(dict.fromkeys(slugs))
        inserted = []
        for start in range(0, len(unique_slugs), 200):
            stubs = [{"slug": slug, "title": slug.replace("-", " ").title()}
                     for slug in unique_slugs[start:start + 200]]
            response = (self.client.table("movies")
                        .upsert(stubs, on_conflict="slug", ignore_duplicates=True)
                        .select("slug").execute())
            inserted.extend(row["slug"] for row in response.data)
        return inserted

    def batch_add_watchlist(self, user_id: str, slugs: list[str]) -> dict:
        """Add many watchlist slugs using bulk operations."""
        return self._batch_add_memberships("watchlist", user_id, slugs)

    def batch_add_diary(self, user_id: str, slugs: list[str]) -> dict:
        """Add many diary slugs using bulk operations."""
        return self._batch_add_memberships("diary", user_id, slugs)

    def _batch_add_memberships(self, table: str, user_id: str, slugs: list[str]) -> dict:
        """Ensure memberships without updating existing rows.

        `added` retains its API meaning: accepted nonblank input entries, including
        existing memberships. It is not the count of newly inserted database rows.
        """
        valid_slugs = [s.strip() for s in slugs if s and s.strip()]
        if not valid_slugs:
            return {"added": 0, "errors": [], "missing_metadata": [], "total": 0}
        unique_slugs = list(dict.fromkeys(valid_slugs))
        missing_metadata = []
        added = 0
        errors = []
        try:
            # User lookup/creation can time out before any membership write.
            # Keep that failure in the same retryable batch response contract.
            actual_user_id = self._get_or_create_user_id(user_id)
            missing_metadata = self._bulk_ensure_movies(unique_slugs)
            records = [{"user_id": actual_user_id, "movie_slug": slug} for slug in unique_slugs]
            for start in range(0, len(records), 200):
                self.client.table(table).upsert(
                    records[start:start + 200], on_conflict="user_id,movie_slug",
                    ignore_duplicates=True, returning="minimal",
                ).execute()
            added = len(valid_slugs)
        except Exception as e:
            errors.append("bulk_insert_failed")
            print(f"[store] batch_add_{table} error: {e}", flush=True)
            
        print(
            f"[store] batch_add_{table}: added={added} missing_metadata={len(missing_metadata)} "
            f"errors={len(errors)} total={len(slugs)}",
            flush=True
        )
        return {
            "added": added,
            "errors": errors,
            "missing_metadata": missing_metadata,
            "total": len(slugs)
        }
