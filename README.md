# Swiperboxd catalog datasets

Versioned snapshots of the **public catalog only**, exported weekly from
Supabase by `.github/workflows/collect-dataset.yml` on `main`
(`scripts/collect_dataset.py`):

- `dataset/movies.jsonl` - film metadata keyed by slug
- `dataset/lists.jsonl` - Letterboxd list summaries keyed by list_id
- `dataset/memberships.jsonl` - list_id -> movie_slug memberships
- `dataset/manifest.json` - row counts + SHA-256 per file

Supabase remains the serving store (accounts, watchlist, diary, scrape
queue, writeback). This branch is the versioned catalog/audit copy.
Restore into Supabase with `scripts/import_dataset.py --from dataset --apply`
on `main`. No user-private data belongs in this branch.
