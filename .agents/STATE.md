# Current work

## 2026-12-06 — backlog cleared, testing gates enforced

Spec: `.agents/handoffs/spec-backlog-20261206.md`.

- PR backlog: closed 21 duplicate config-sync PRs; reconciled #234 to keep #218's
  security gates (pip/npm Dependabot, blocking Bandit/Semgrep, nosec annotations,
  mutation ignores) while accepting the summary-delimiter and scorecard fixes.
  Merged #225 cryptography, #226/#219/#221/#205/#209 action bumps, #229 python-dotenv,
  #222 eslint + @eslint/js 10 (new-rule fixes in background.js/app.js), #223 FastAPI
  0.165 (218 Py tests + OpenAPI snapshot green), #234 config. #224 folded into #222.
- PR `test/deepening-20261206`: Python coverage fail-under 62 (measured 64.35%), Node
  coverage lines 94 / branches 83 / functions 92; Stryker full run 65.28% with
  break 63 (`npm run test:mutation`; dry run is `test:mutation:dry`); Stryker now
  ignores `.vercel`/venvs (full run used to crash); mobile visual baselines; dark-mode
  a11y run; `_parse_member_count` OverflowError fix found by Hypothesis.
- Local load (Locust, 50 users, 60 s, InMemoryStore): 7,955 requests, 0 failures,
  ~134 req/s, median 2 ms, p95 19 ms, p99 73 ms. Not run against production.
- Next / open: mutmut finds no tests covering mutants (mutmut 3.9.0; not caused by
  pytest 9.2) — investigate module naming under `src/` layout. `extension/common.js`
  has 0% mutation score (30 mutants, no tests). Mobile deck: the sync toast overlaps
  the action buttons. sourcerepo's config sync keeps re-proposing gate removals for
  this repo — needs an opt-out or template fix there.

## 2026-12-01 — multi-layer testing strategy

Implemented the approved 13-item rollout and merged it to `main` as PR #218 (`ba9e65e`):

- Phase 1: CI coverage steps, direct unit tests + fixtures, OpenAPI snapshot + response-shape tests, token-gated Vercel build verification + `postdeploy-smoke.yml`, stricter SAST/dependency/lint/type gates, bounded backoff with regression tests.
- Phase 2: real-Postgres migration tests (found and fixed reserved `cast` column in migration 000), Hypothesis/fast-check properties, Schemathesis + extension payload contract, mutmut/StrykerJS configs, Locust/pytest-benchmark, Playwright screenshot baselines + axe-core WCAG (fixed real colour-contrast violations), and TestClient E2E journeys.
- Extra fixes: `008_harden_keepalive.sql` revokes anon keepalive access; public `/lists/{id}/deck` no longer creates users; extension DISCOVER/FILL no longer scrapes history; cron operation IDs are unique; OpenAPI error responses documented.
- Final local verification: 218 Python passed / 8 skipped, `npm test` green, ruff/mypy/eslint/pip-audit/npm audit(high)/YAML/compileall/`git diff --check` green; visual/a11y, benchmarks, mutmut, Stryker dry-run and local Postgres migrations green.

Live Supabase follow-up (2026-12-01): a supplied Supabase PAT reached project `ppluujxuevublgdgmzcq` (`swiperboxd`, ap-northeast-1). Read-only inspection found the base tables but no `user_throttle`, no RPCs from 003–007, and the permissive keepalive policy. Applied only missing migrations 003–008 via the Management API (not 000, which drops all policies; not 002, whose `exec_sql` target is absent live). Verified: `user_throttle` columns, six RPCs with anon/authenticated EXECUTE revoked and service_role allowed, keepalive anon SELECT/INSERT and EXECUTE revoked, RLS intact; PostgREST reads and `deck_sample`/`discovery_sample` calls returned 200. Public smoke on both production domains: `/health`, `/lists/catalog`, `/discovery/profiles` returned 200 with `SupabaseStore`; anonymous batch write was rejected. No live writes to application data. Vercel build verification was then completed with a supplied token: `vercel pull` + `vercel build` succeeded and `tests/verify_vercel_output.py` passed (7 static files, 9 public routes, 22 API method routes). Committed as `84dedc2` on local main; protected main required PR #218 (`test/multi-layer-coverage-20261201`). Hosted checks initially failed for missing `npm ci`, Semgrep shell-interpolation/cooldown alerts, Bandit findings, npm moderate advisories and CodeScene complexity. Follow-up fixes: npm ci, workflow input env vars, Dependabot cooldowns, npm overrides, deck-route refactor with decorator restored, Bandit nosec/nosemgrep, Semgrep origin/regexp handling, and `uv.lock` regenerated with only patched `soupsieve`. All hosted checks passed, PR #218 merged to `main` as `ba9e65e`, and production deployment `dpl_69HsBcR5mhKEHDxQh2MUqnthTziV` is READY for that exact SHA; both production domains return `/health` 200 with `SupabaseStore`. Next: optional deepening only — full Stryker mutation run, k6 if desired, mobile/dark visual baselines, and coverage fail-under thresholds.

