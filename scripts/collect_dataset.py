"""Export the public catalog (movies/lists/memberships) to versioned JSONL.

System of record split: git `data` branch holds the public catalog datasets
(this script's output, published weekly by collect-dataset.yml); Supabase
keeps user-private state (accounts, watchlist/diary, queues) and serves the
web app from materialized movies/list_* tables. No user data is exported.

Run: python scripts/collect_dataset.py [--out dataset]
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

PAGE_SIZE = 1000


def _fetch_all(client, table: str) -> list[dict]:
    rows: list[dict] = []
    offset = 0
    while True:
        resp = client.table(table).select("*").range(offset, offset + PAGE_SIZE - 1).execute()
        page = resp.data or []
        rows.extend(page)
        if len(page) < PAGE_SIZE:
            return rows
        offset += PAGE_SIZE


def _jsonl(rows: list[dict]) -> bytes:
    lines = [json.dumps(row, sort_keys=True, default=str) for row in rows]
    return ("\n".join(lines) + "\n").encode() if lines else b""


def write_dataset(
    out_dir: Path,
    movies: list[dict],
    lists: list[dict],
    memberships: list[dict],
) -> dict:
    """Write sorted JSONL datasets + manifest; return the manifest dict."""
    out_dir.mkdir(parents=True, exist_ok=True)
    datasets = {
        "movies.jsonl": sorted(movies, key=lambda r: str(r.get("slug", ""))),
        "lists.jsonl": sorted(lists, key=lambda r: str(r.get("list_id", ""))),
        "memberships.jsonl": sorted(
            memberships,
            key=lambda r: (str(r.get("list_id", "")), str(r.get("movie_slug", ""))),
        ),
    }
    files: dict[str, dict] = {}
    for name, rows in datasets.items():
        payload = _jsonl(rows)
        (out_dir / name).write_bytes(payload)
        files[name] = {"rows": len(rows), "sha256": hashlib.sha256(payload).hexdigest()}
    manifest = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "source": "supabase:movies,list_summaries,list_memberships",
        "files": files,
    }
    (out_dir / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    return manifest


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", default="dataset", help="output directory")
    args = parser.parse_args()

    from src.api.database import is_supabase_configured
    from src.api.store import SupabaseStore

    if not is_supabase_configured():
        print("[dataset] ERROR: SUPABASE_URL + SUPABASE_SERVICE_ROLE_KEY not set", file=sys.stderr)
        return 2
    client = SupabaseStore().client
    manifest = write_dataset(
        Path(args.out),
        _fetch_all(client, "movies"),
        _fetch_all(client, "list_summaries"),
        _fetch_all(client, "list_memberships"),
    )
    print(json.dumps(manifest["files"], indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
