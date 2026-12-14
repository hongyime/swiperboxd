"""Import a git-dataset export back into Supabase (restore/reseed path).

Dry-run by default: prints row counts. Pass --apply to write.
Movies/lists upsert by primary key; memberships replace per list via the
atomic replace_list_memberships RPC (db/migrations/005).

Run: python scripts/import_dataset.py [--from dataset] [--apply]
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

BATCH = 500


def load_dataset(dataset_dir: Path) -> dict[str, list[dict]]:
    """Parse the three JSONL datasets from *dataset_dir*."""
    datasets: dict[str, list[dict]] = {}
    for name in ("movies", "lists", "memberships"):
        path = dataset_dir / f"{name}.jsonl"
        if not path.exists():
            datasets[name] = []
            continue
        datasets[name] = [
            json.loads(line) for line in path.read_text().splitlines() if line.strip()
        ]
    return datasets


def memberships_by_list(memberships: list[dict]) -> dict[str, list[str]]:
    grouped: dict[str, list[str]] = {}
    for row in memberships:
        list_id, slug = row.get("list_id"), row.get("movie_slug")
        if list_id and slug:
            grouped.setdefault(str(list_id), []).append(str(slug))
    return grouped


def apply_dataset(store, datasets: dict[str, list[dict]]) -> dict[str, int]:
    """Upsert catalog rows through the store; return written counts."""
    movies = datasets["movies"]
    for start in range(0, len(movies), BATCH):
        for row in movies[start : start + BATCH]:
            store.upsert_movie(row)
    lists = datasets["lists"]
    for row in lists:
        store.upsert_list_summary(row)
    grouped = memberships_by_list(datasets["memberships"])
    for list_id, slugs in grouped.items():
        store.replace_list_memberships(list_id, slugs)
    return {"movies": len(movies), "lists": len(lists), "membership_lists": len(grouped)}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--from", dest="dataset_dir", default="dataset")
    parser.add_argument("--apply", action="store_true", help="write to Supabase (default: dry-run)")
    args = parser.parse_args()

    datasets = load_dataset(Path(args.dataset_dir))
    counts = {
        "movies": len(datasets["movies"]),
        "lists": len(datasets["lists"]),
        "membership_lists": len(memberships_by_list(datasets["memberships"])),
    }
    if not args.apply:
        print(f"[import] dry-run counts: {counts} (pass --apply to write)")
        return 0

    from src.api.database import is_supabase_configured
    from src.api.store import SupabaseStore

    if not is_supabase_configured():
        print("[import] ERROR: SUPABASE_URL + SUPABASE_SERVICE_ROLE_KEY not set", file=sys.stderr)
        return 2
    written = apply_dataset(SupabaseStore(), datasets)
    print(f"[import] applied: {written}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
