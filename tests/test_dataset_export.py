"""Git-dataset export/import writers (pure, no live Supabase)."""

import hashlib
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent / "scripts"))

from collect_dataset import write_dataset
from import_dataset import load_dataset, memberships_by_list


def test_write_dataset_sorts_rows_and_manifest_hashes_match(tmp_path):
    manifest = write_dataset(
        tmp_path,
        movies=[{"slug": "b-film", "title": "B"}, {"slug": "a-film", "title": "A"}],
        lists=[{"list_id": "z-list"}, {"list_id": "a-list"}],
        memberships=[
            {"list_id": "a-list", "movie_slug": "b-film"},
            {"list_id": "a-list", "movie_slug": "a-film"},
        ],
    )

    movie_lines = (tmp_path / "movies.jsonl").read_text().splitlines()
    assert [json.loads(line)["slug"] for line in movie_lines] == ["a-film", "b-film"]
    payload = (tmp_path / "movies.jsonl").read_bytes()
    assert manifest["files"]["movies.jsonl"] == {
        "rows": 2,
        "sha256": hashlib.sha256(payload).hexdigest(),
    }
    assert (tmp_path / "manifest.json").exists()


def test_load_dataset_roundtrips_written_files(tmp_path):
    write_dataset(
        tmp_path,
        movies=[{"slug": "a-film"}],
        lists=[{"list_id": "a-list"}],
        memberships=[{"list_id": "a-list", "movie_slug": "a-film"}],
    )

    datasets = load_dataset(tmp_path)

    assert datasets["movies"] == [{"slug": "a-film"}]
    assert memberships_by_list(datasets["memberships"]) == {"a-list": ["a-film"]}


def test_load_dataset_missing_files_are_empty(tmp_path):
    assert load_dataset(tmp_path) == {"movies": [], "lists": [], "memberships": []}
