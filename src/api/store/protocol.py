"""Store protocol + shared record normalization (split from store.py, T11)."""

from __future__ import annotations

from typing import Protocol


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


