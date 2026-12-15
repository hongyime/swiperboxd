"""InMemoryStore implementation (split from store.py, T11)."""

from __future__ import annotations

import random
import threading
import time
from dataclasses import dataclass, field
from typing import Any

from .protocol import _movie_needs_backfill, normalize_movie_record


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


