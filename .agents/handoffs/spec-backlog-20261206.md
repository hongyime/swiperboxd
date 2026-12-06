# Spec: Clear swiperboxd PR backlog + testing deepening

Date: 2026-12-06 / Author: Claude Code / Status: APPROVED ("full send", Bryan)

## Problem
Ten PRs are open against `main` (`1e6242c`). The four config-sync PRs (#231–#234) are
near-identical daily re-syncs that would undo PR #218 hardening (drop pip/npm Dependabot,
make Bandit/Semgrep non-blocking, strip nosec/nosemgrep annotations, drop mutation/bench
gitignore entries). Six Dependabot PRs are behind `main`; #224 (`@eslint/js` 10) fails
Build because it needs `eslint` 10 (#222) in the same lockfile. The #218 report also left
gaps: no coverage `fail-under`, desktop-only visual baselines, mutation testing advisory
and dry-run only, no load run.

## Goal
- Zero open backlog PRs: each merged or closed with a reason comment.
- `main` green on all required hosted checks, production deployment READY for the final
  SHA, `/health` 200 with `SupabaseStore` on both domains.
- Coverage threshold enforced in CI; mobile + dark visual baselines committed; full
  Stryker and mutmut runs recorded with score; one local load run recorded.

## Non-Goals
- Fixing sourcerepo's sync template (it will keep reopening config PRs; follow-up only).
- Live Supabase writes, migrations, scraping, or a load test against production.
- Raising mutation scores by rewriting app logic; new features.

## Design
1. **Config sync** — close #231–#233 as superseded by #234. Reconcile #234 on its own
   branch (PR #103 precedent): keep `main`'s dependabot, bandit, semgrep, heartbeat
   annotations and `.gitignore`; accept the hardened `summary.yml` random delimiter,
   the `scorecard.yml` private-repo guard, and the FUNDING/greetings deletions. Merge.
2. **Safe bumps** — update-branch and merge #225 (cryptography 50.0.2), #229
   (python-dotenv 1.2.4), #226 (codeql autobuild 4.39.5) once checks pass.
3. **FastAPI #223** — update branch, run full local suite incl. OpenAPI snapshot; if the
   snapshot drifts only in generator metadata, regenerate it in the PR; any behavioural
   drift → fix or close with reason.
4. **ESLint 10** — combine #222 + #224 into one branch (both bumps, regenerated lock),
   fix any `eslint.config.js` / rule fallout, merge, close the superseded one.
5. **Coverage gate** — measure current line coverage, set `fail_under` to floor(current)−1
   in pyproject coverage config and the CI coverage step.
6. **Visual baselines** — extend `tests/visual_a11y.py` with mobile viewport and
   `prefers-color-scheme: dark` captures; axe checks run on each; commit baselines.
7. **Mutation** — run full Stryker (not dry-run) and mutmut; record scores; set Stryker
   `thresholds.break` just under the measured score so it becomes a real gate.
8. **Load** — run Locust headless against a local uvicorn with the in-memory store; record
   p95/failure rate in STATE. k6 stays out (not installed).

Items 5–8 ship as one PR `test/deepening-20261206`. Protected `main` → all via PRs.

## Invariants
- V1: No reduction of #218 security gates (Bandit/Semgrep blocking, pip+npm Dependabot).
- V2: No application data written to live Supabase; no production load.
- V3: Every merged SHA has all required checks green; final prod deploy READY + health 200.
- V4: Local suite stays green: pytest, `npm test`, ruff, mypy, eslint.

## Tasks
- T1: close #231–#233; reconcile #234 — `.github/**`, `.gitignore`
- T2: merge #225, #229, #226 — `pyproject.toml`, `requirements.txt`, `uv.lock`, `codeql.yml`
- T3: FastAPI #223 — `pyproject.toml`, `requirements.txt`, `uv.lock`, OpenAPI snapshot
- T4: ESLint 10 — `package.json`, `package-lock.json`, `eslint.config.js`
- T5: coverage gate — `pyproject.toml`, `.github/workflows/*` coverage step
- T6: visual baselines — `tests/visual_a11y.py`, baseline images
- T7: mutation gate — `stryker.config.*`, mutmut config
- T8: load run + STATE/JOURNAL update — `.agents/STATE.md`, `.agents/JOURNAL.md`

## Verification
| Check | How |
|---|---|
| PR backlog | `gh pr list --state open` shows none of #222–#234 |
| Hosted gates | `gh pr checks` green before every merge |
| Local suite | `pytest`, `npm test`, `ruff`, `mypy`, `npm run lint:js` |
| Coverage gate | CI coverage step fails when threshold raised above actual |
| Visual/a11y | `npm run test:a11y` passes with new baselines |
| Mutation | full `stryker run` score ≥ break threshold |
| Prod | `vercel` deployment READY for final SHA; `/health` 200 both domains |

## Risks
- FastAPI 0.136→0.165 behaviour changes: snapshot + E2E tests catch; close if not clean.
- ESLint 10 drops/changes rules: fix config, not code, where possible.
- Config sync reopens tomorrow: noted as sourcerepo follow-up.
- Full Stryker run may be slow: run in background with timeout; record partial if needed.
