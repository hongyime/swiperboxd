# Decisions

- 2026-11-14: Use the existing membership batch APIs in the filter pipeline and one `genre_preferences` upsert per swipe; collapse duplicate genre labels to their accumulated score and retain best-effort logging on a single batch failure.

- 2026-11-12: Persist Supabase ingest progress and errors in `user_throttle` via migration 006; scheduled cron intentionally handles one user/one page and one metadata item, while the extension owns multi-page list scraping to avoid serverless timeouts and partial-list replacement.
- 2026-11-12: Released reliability hardening through PR #189. Merge commit `2a29167` passed Build, Vercel, dependency, Bandit, Semgrep, TruffleHog, and branch-guard checks; production deployment `dpl_CukdFNpPLzTbEk3S2w8XZPfmkeLo` is READY and its allowed production health endpoint returned 200.

- 2026-09-11: Use database conflict handling for immutable extension membership and placeholder inserts, avoiding read-before-write races. Preserve the existing `added` response meaning (accepted nonblank input entries), rather than representing it as a new-row count.
- 2026-09-11: Release b2d4124 passed all five hosted workflows and exact production deployment/public-route verification. Keep the post-release handoff notes for the next source commit to avoid an extra documentation-only Vercel build. The cryptography advisory remains a separate, uncompleted dependency follow-up.
- 2026-09-11: Update the cryptography pin and minimum to 50.0.1 for GHSA-g6cj-pr64-35w5. Keep key derivation and token serialization unchanged. Synthetic token decoding, tamper rejection and wrong-key rejection passed in both directions between 48.0.1 and 50.0.1, preserving a rollback path without inspecting real sessions.
- 2026-09-11: Dependency release 79e92a0 passed all six hosted workflows and production public-route checks; GitHub closed advisory 7 and reported no remaining open dependency alerts. Publish this verified handoff so the next repository rotation can start with a synchronized checkout.


2026-09-12 — portfolio build-check repair: make the named Build check validate this application using existing fixture tests and production build/entrypoint checks. Preserve live data and existing collector behavior. No provider workflows are invoked for testing. Required-check enforcement and bot reactivation remain open because the shared heartbeat still pushes directly to main.

- [ ] Preserve original clean checkouts and work from current remote commits.
- [ ] Make GMapLists run its existing unit suite and production TypeScript/Vite build on every PR.
- [ ] Make Swiperboxd Build run the existing isolated Python and web suites; retain its legacy test workflow for manual use without duplicate automatic runs.
- [ ] Validate locally, publish small PRs, verify hosted checks and production deployments.
- [ ] Keep bot reactivation and required-check enforcement open until heartbeat direct commits are accounted for.

2026-09-12 validation: the replacement Build workflow runs the existing Python/API and browser-state suites instead of skipping when package.json has no build script. Local Python 3.12 checks pass: 72 tests, five optional live-service skips, four web tests, compilation of src/api and compatibility of 51 installed packages. The legacy Swiperboxd Tests workflow is retained for manual diagnostics; automatic runs are consolidated under Build Check. Application code, dependencies, provider calls and collection schedules are unchanged by this repair. Hosted checks and production verification are next.

2026-09-12 merge-protection rotation: preserve the current application tests/build and all records; require Build on every PR/main update; replace main-branch heartbeat commits with an owned activity branch whose Vercel configs disable its deployments; install the shared checked bot policy while keeping automation disabled. Actual Vercel root is the repository root; the schedule retains minute 1. Task sequence: validate maintenance and app checks, publish reviewed PRs, verify hosted checks and production, configure required Build/Vercel identities with administrator enforcement, verify blocked heads and heartbeat behavior, then re-enable only the repaired bot policy. No collector, sync or provider-data workflow is dispatched for testing. All prior data and application source remain unchanged.

2026-09-13: Keep catalogue search local and status reads authenticated and non-mutating; preserve six-hour cross-sync cooldown and 20-second local extension heartbeat, add no polling, and verify cancellation/retry behavior with synthetic Chromium fixtures. Exact HEAD counts avoid capped membership payloads but still require database counting work.

2026-09-14: Keep public web files byte-identical while moving their delivery ahead of the Python catch-all. Preserve production security headers and revalidate unversioned browser assets. Repair the extension's documented six-hour cadence and migrate retained alarms on lifecycle events without triggering a sync. Expose the existing on/off control, keep manual full sync and all stored records. Seven real worker tests failed against the baseline and pass after the correction. Local validation passes 89 Python tests, 11 Node tests, 13 Chromium cases and a real popup dispatch check; a local Vercel build and independent route/alarm review also pass. Hosted release and measured savings remain pending.

2026-09-15: Preserve main Action versions while reconciling config PR #103; retain its existing branch/history. Shallow LFS validation matches the Linux-verified source guard. All application tests use synthetic data; no production provider writes.

2026-09-15: Filter seen slugs before list-deck metadata reads and reuse one saved membership snapshot. Keep the complete eligible shuffle pool and stored data. History lookup failures must remain retryable, with no unfiltered fallback. Use real PostgREST client fixtures over synthetic HTTP; no provider collection or live database writes for validation.

- 2026-09-27: Remove the optional personal security contact and preserve private reporting guidance through a reviewed maintenance pull request.
- 2026-10-29: Establish architecture and flakiness overhaul: add standalone public username onboarding with background public RSS/watchlist fetch and optional Letterboxd CSV/ZIP import; make Chrome extension optional with resilient auto-reconnecting bridge and queued write-back; optimize browser tests into fast Node unit checks and a shared Chromium runner.

## 2026-10-29 — pagination path fix (finding #5)
- Lists + watchlist now use `.../page/N/` paths; Letterboxd ignores `?page=` (always returns page 1).
- Lists gained a no-new-slug break so a redirect back to page 1 cannot burn the 20-page cap. 20-page cap unchanged; `pull_source_slugs` untouched.
- New `tests/test_pagination_paths.py`; suite 132 passed / 5 skipped. Commit e0e4d06.

- 2026-10-29: Landed `swiperboxd-hardening` — 20 fixes + app.py split, 22 commits (`07b4528..1f47c57`), 133 Py / 21 Node green, F1-F4 approve. Key security correction: `REVOKE EXECUTE ... FROM PUBLIC` (per-role revoke leaves the default PUBLIC grant intact); RPC revokes re-grant `service_role` so `run_migrations` still works.
- 2026-12-01: Implemented the approved multi-layer testing strategy locally. Chose testcontainers Postgres over live Supabase because no credentials were supplied; fixed a real SQL bug (reserved `cast` in migration 000). Made public `/lists/{id}/deck` read-only on user lookup, hardened keepalive grants in migration 008, and made cron operation IDs unique for a stable OpenAPI snapshot. Added property, contract, mutation, perf, visual/WCAG and E2E layers; fixed real WCAG contrast violations found by axe. After a Supabase PAT was supplied, inspected the live `swiperboxd` project and applied only missing migrations 003–008 (skipping destructive 000 and absent-target 002); verified RLS/RPC grants and public production smoke. A supplied Vercel token verified the preview build and published-output checks locally. Committed locally; protected main led to PR #218. Hosted failures fixed by adding `npm ci`, moving workflow inputs to env vars, adding Dependabot cooldowns, resolving npm/uv advisories, reducing deck complexity while restoring its route decorator, and suppressing scanner findings only where validated by explicit allowlists or Git object semantics.
