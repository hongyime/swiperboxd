# Plan: swiperboxd follow-ups after the 2026-12-09 release

Date: 2026-12-09 / Author: Claude Code / Status: READY
Baseline: `main` at `8829a01` (PR #251). Production READY, `/health` 200 on
`swiperboxd.vercel.app` and `swiperboxd.hong-yi.me`. No open PRs. No open CodeQL or
Semgrep alerts; 17 Scorecard alerts open.

## How to work this plan

- Read `AGENTS.md` and `.agents/STATE.md` first.
- `main` is protected: required checks `Build` + `Vercel`, branches must be up to
  date, all review conversations resolved. Every change goes through a PR.
- One ticket = one branch = one PR. Update `.agents/STATE.md` in the PR; add a
  `.agents/JOURNAL.md` line for fix/feat/refactor/perf.
- Run before every push: `PATH=$PWD/.venv/bin:$PATH npm test`, `ruff check .`,
  `mypy src`, `npm run lint:js`. Delete `src/**/__pycache__` if results look stale
  (stale bytecode caused two false readings this week).
- **One agent per checkout.** On 2026-12-09 two agents shared
  `~/Projects/swiperboxd`; one switched branches mid-task and a commit landed on the
  wrong branch. If another agent may be active, work in a temporary clone (delete it
  afterwards) and never `git checkout` in the shared checkout.
- **GitHub API budget is 5,000/hour, shared by every agent.** Do not poll PR checks
  in tight loops; wait ≥60 s between polls. When a PR changes `.github/workflows/`,
  `PUT /pulls/{n}/update-branch` fails silently; merge `main` into the branch
  locally and push instead.
- Never write to live Supabase application data, never run load against production
  beyond a smoke request, never re-enable sourcerepo config sync for this repo.

## Tickets (in order)

### T1 — Delete stale remote branches (chore, ~10 min)
Why: 74 branches from closed PRs clutter the repo.
- Delete `origin/chore/config-sync-*` (72), `origin/dependabot/pip/httpx-0.29.0`,
  `origin/sync-34864413485-1`. First confirm each has no open PR:
  `gh pr list --state open --head <branch>` must be empty.
- **Keep `automation/heartbeat`**: it is the activity bot's branch (no merge base
  with `main` by design).
- Acceptance: `git ls-remote --heads origin | grep -c config-sync` → 0.

### T2 — Scorecard token permissions (ci, ~30 min)
Alerts: `TokenPermissionsID` on `bandit.yml:31`, `semgrep.yml:52`, `heartbeat.yml:16`,
`supabase-keepalive.yml:1`, `auto-merge-bots.yml:28`, `dependabot-auto-merge.yml:28`.
- `bandit.yml`, `semgrep.yml`: move `security-events: write` from workflow level to
  the scan job only; keep top-level `permissions: contents: read`.
- `heartbeat.yml`, `supabase-keepalive.yml`: already fixed in #249; these alerts
  predate the fix. Wait for the next weekly Scorecard run; if still open, read the
  alert text before changing anything.
- Auto-merge workflows need job-level `contents/pull-requests: write` to merge.
  Dismiss as "won't fix" with that reason after confirming top level is read-only.
- Acceptance: Bandit and Semgrep still upload SARIF on a PR; required checks green.

### T3 — Hash-pin CI Python installs (ci, ~1 h)
Alerts: `PinnedDependenciesID` on `ci.yml:36`, `bandit.yml:63`, `swiper-tests.yml:20-29`.
- Generate a hashed lock for CI: `uv pip compile pyproject.toml --generate-hashes`
  (or `pip-compile --generate-hashes`) into `requirements-ci.txt`; install with
  `pip install --require-hashes -r requirements-ci.txt`. Keep `requirements.txt`
  as the Vercel runtime file and keep both in sync (add a CI check that diffs them).
- `bandit.yml`: pin `bandit[sarif]` with `--hash` or move it into the hashed file.
- `swiper-tests.yml`: it duplicates Build Check (its own header says so). Prefer
  deleting it after confirming no required check or branch rule references it.
- Acceptance: Build green; Dependabot still opens pip PRs (update its config if the
  file name changes).

### T4 — Clear the 10 ESLint warnings (refactor, ~30 min)
- Unused: `lbIdentifier` (background.js:1126), `opts` (1321), `browseReason`
  (src/web/app.js:776), `err` (899), `_port` (popup.js:35), `_` params (1186, 1432).
  Remove each or use it; prefix intentionally unused params with `_` and configure
  `no-unused-vars` with `argsIgnorePattern: "^_"`.
- `common.js` helpers are globals consumed by other scripts: add
  `/* exported normalizeApiBase, stripTags, decodeEntities */` at the top.
- Then make warnings fatal: `eslint --max-warnings 0` in `lint:js`.
- Acceptance: `npm run lint:js` → 0 problems; `npm test` green; Stryker ≥ 71.

### T5 — Raise Python coverage, starting with the scraper (test, 2–3 h)
Coverage is 65.28% (gate 62). Lowest modules: `providers/letterboxd.py` 44%,
`proxy_manager.py` 54%, `cron.py` 67%, `store.py` 68%.
- Add fixture-driven tests for `letterboxd.py` parsers (list pages, film pages, RSS)
  using saved HTML under `tests/fixtures/` (synthetic or trimmed; no live fetches —
  `tests/conftest.py` blocks sockets).
- Add `proxy_manager.py` tier-fallback tests with a fake fetcher.
- After each step raise `--cov-fail-under` in `.github/workflows/ci.yml` and
  `fail_under` in `pyproject.toml` to floor(measured) − 1.
- Acceptance: total ≥ 72%, gate raised to match.

### T6 — Raise JS mutation score in `src/web/state.js` (test, 2 h)
Stryker 73.41% overall; `state.js` 70.14% with 106 survivors.
- `npx stryker run`, read survivors for `state.js` in the clear-text report, add
  tests in `tests/*.test.js` that pin the behaviour (not the implementation).
- Remove equivalent or dead code rather than excluding mutants (see JOURNAL
  2026-12-09 for the reasoning used on `common.js`).
- Raise `thresholds.break` in `stryker.conf.json` to floor(score) − 2.
- Acceptance: `state.js` ≥ 80%, break raised.

### T7 — Clear test-run deprecation warnings (chore, ~30 min)
- `starlette.testclient` warns that using `httpx` is deprecated in favour of
  `httpx2`. Check Starlette's changelog for the supported migration before changing
  anything; note `supabase==2.34.1` pins `httpx<0.29`, so do not bump httpx.
- `tests/test_migrations_postgres.py`: import `PostgresContainer` from
  `testcontainers.community.postgres` if that module exists in the pinned version.
- Acceptance: `pytest -W error::DeprecationWarning tests/test_migrations_postgres.py`
  passes (or the warning is documented as upstream-only).

### T8 — Put visual/a11y tests in CI (ci, 1 h)
`npm run test:a11y` (6 tests: desktop, mobile, dark a11y) runs only locally.
- Add a Build step after Chromium install: `python tests/visual_a11y.py`.
- Screenshot bytes can differ across Chromium builds. If CI and local baselines
  disagree, generate baselines in CI (upload as an artifact) and commit those, or
  compare with a small pixel tolerance instead of exact bytes.
- Acceptance: Build runs the suite and passes; a deliberate CSS change fails it.

### T9 — README accuracy pass (docs, ~45 min)
The overview, connect flow and test table were rewritten in #249. Still stale:
- "Supabase Database Setup" says run `000_init_schema.sql` and that it creates
  `exec_sql()`; live production applied 003–008 and `exec_sql` is revoked/absent.
  Describe the real migration order and that 000 drops policies.
- "Production Readiness Checklist" / "Known Limitations" / "Project Structure":
  check each claim against the code (e.g. removed queue/qstash code, router split).
- Acceptance: every command in the README runs as written on a fresh clone.

### T10 — httpx 0.29 (deps, blocked)
Blocked: `supabase==2.34.1` requires `httpx<0.29`. When Dependabot proposes a
supabase release that allows 0.29, merge that first, then let Dependabot reopen
httpx. Do not force-resolve.

### Not planned (decisions already made)
- Dark theme visual baselines: the UI has no dark theme; dark runs a11y only.
- Scorecard Fuzzing / CII badge / CodeReview / SAST: process-level, not bugs.
  Revisit only if the owner wants a Scorecard score target.
- Re-enabling sourcerepo config sync: opted out on purpose (`no-config-sync`).

## Verification at the end of each ticket
| Check | How |
|---|---|
| Local suite | `npm test`, `ruff check .`, `mypy src`, `npm run lint:js` |
| Hosted | `gh pr checks <n>` all pass; no unresolved review threads |
| Prod | after merge: deployment for the merge SHA is `success`; `curl -s https://swiperboxd.vercel.app/health` returns 200 with `SupabaseStore` |
| State | STATE.md updated in the PR; JOURNAL line added for fix/feat/refactor/perf |
