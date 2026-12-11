"""Claim queued scrape jobs and process them on a GitHub runner.

Run from the repository root: uv run python scripts/scrape_worker.py

Requires SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY. The worker is safe to run
in parallel: claim_scrape_jobs uses FOR UPDATE SKIP LOCKED.
"""

from __future__ import annotations

import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.api.providers.letterboxd import HttpLetterboxdScraper  # noqa: E402
from src.api.store import SupabaseStore  # noqa: E402

MAX_JOBS = int(os.getenv("SCRAPE_MAX_JOBS", "50"))
TIME_BUDGET = float(os.getenv("SCRAPE_TIME_BUDGET_SECONDS", "480"))
MAX_ATTEMPTS = int(os.getenv("SCRAPE_MAX_ATTEMPTS", "3"))
CLAIM_BATCH = int(os.getenv("SCRAPE_CLAIM_BATCH", "10"))
KINDS = ("film_metadata", "list_members")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _claim(store: SupabaseStore, kind: str, limit: int) -> list[dict]:
    response = store.client.rpc(
        "claim_scrape_jobs", {"p_kind": kind, "p_limit": limit}
    ).execute()
    return response.data or []


def _finish(store: SupabaseStore, job: dict, ok: bool, error: Exception | None = None) -> None:
    attempts = int(job.get("attempts") or 0)
    patch: dict = {"updated_at": _now().isoformat(), "locked_at": None}
    if ok:
        patch.update({"status": "done", "last_error": None})
    elif attempts >= MAX_ATTEMPTS:
        patch.update({"status": "failed", "last_error": str(error)[:500]})
    else:
        backoff = min(300, 30 * (2 ** max(0, attempts - 1)))
        patch.update({
            "status": "pending",
            "last_error": str(error)[:500],
            "next_run_at": (_now() + timedelta(seconds=backoff)).isoformat(),
        })
    store.client.table("scrape_jobs").update(patch).eq("id", job["id"]).execute()


def _process(store: SupabaseStore, scraper: HttpLetterboxdScraper, job: dict) -> tuple[int, int]:
    kind = job["kind"]
    payload = job.get("payload") or {}
    target = job.get("target") or ""

    if kind == "film_metadata":
        slug = payload.get("slug") or target
        movies = scraper.metadata_for_slugs([slug])
        if not movies:
            raise RuntimeError(f"no metadata for {slug}")
        for movie in movies:
            store.upsert_movie(movie.__dict__)
        return len(movies), 0

    if kind == "list_members":
        list_id = payload.get("list_id") or target
        slugs = scraper.fetch_list_movie_slugs(list_id, list_url=payload.get("list_url"))
        if not slugs:
            raise RuntimeError(f"no members for list {list_id}")
        store.replace_list_memberships(list_id, slugs)
        return 0, 1

    raise RuntimeError(f"unsupported kind {kind}")


def main() -> int:
    store = SupabaseStore()
    scraper = HttpLetterboxdScraper(
        timeout_seconds=float(os.getenv("SCRAPE_TIMEOUT_SECONDS", "10"))
    )
    run = store.client.table("scrape_runs").insert({
        "trigger_source": os.getenv("GITHUB_EVENT_NAME", "manual"),
        "host": os.getenv("RUNNER_NAME", "local"),
        "status": "running",
    }).execute().data[0]

    started = time.monotonic()
    done = failed = films = lists = 0
    errors: list[dict] = []

    for kind in KINDS:
        while done + failed < MAX_JOBS and time.monotonic() - started < TIME_BUDGET:
            jobs = _claim(store, kind, min(CLAIM_BATCH, MAX_JOBS - done - failed))
            if not jobs:
                break
            for job in jobs:
                try:
                    film_count, list_count = _process(store, scraper, job)
                    _finish(store, job, True)
                    done += 1
                    films += film_count
                    lists += list_count
                except Exception as exc:  # noqa: BLE001 - one bad job must not stop the run
                    failed += 1
                    errors.append({
                        "job": job.get("id"),
                        "kind": kind,
                        "error": str(exc)[:300],
                    })
                    _finish(store, job, False, exc)
                    print(
                        f"[scrape] job {job.get('id')} {kind} failed: {exc}",
                        file=sys.stderr,
                        flush=True,
                    )

    status = "ok" if not failed else ("partial" if done else "failed")
    store.client.table("scrape_runs").update({
        "finished_at": _now().isoformat(),
        "status": status,
        "jobs_done": done,
        "jobs_failed": failed,
        "films_upserted": films,
        "lists_updated": lists,
        "errors": errors,
    }).eq("id", run["id"]).execute()

    print(json.dumps({
        "status": status,
        "jobs_done": done,
        "jobs_failed": failed,
        "films_upserted": films,
        "lists_updated": lists,
    }), flush=True)
    return 0 if status != "failed" else 1


if __name__ == "__main__":
    sys.exit(main())
