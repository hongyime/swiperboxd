# Swiperboxd

**Swipe through Letterboxd lists to find films you haven't seen yet.**

Swiperboxd turns Letterboxd community and official lists into a card deck. Each card
is one film you have not already watched or added to your watchlist; swipe right to
add it to your watchlist, up to log it as watched, left to skip it. Your choices are
saved to Swiperboxd and, with the Chrome extension, written back to Letterboxd.

Live at <https://swiperboxd.vercel.app> (also <https://swiperboxd.hong-yi.me>).
Built with FastAPI on Vercel, Supabase (Postgres) for storage, a vanilla-JS web app
and a Chrome (Manifest V3) extension.

---

## Table of Contents

- [Overview](#overview)
- [Prerequisites](#prerequisites)
- [Environment Configuration](#environment-configuration)
- [Installation & Setup](#installation--setup)
- [Usage](#usage)
- [Testing](#testing)
- [Deployment](#deployment)
- [Chrome Extension](#chrome-extension)
- [Project Structure](#project-structure)
- [Troubleshooting](#troubleshooting)

---

## Overview

### Who it is for

Letterboxd users with long watchlists and lots of lists to get through, who want a
fast way to decide what to watch next without re-seeing films they have already
logged.

### How it works

1. **Connect.** Enter your Letterboxd username. The app creates a public session and
   reads your public diary and watchlist from Letterboxd RSS in the background, so
   the deck is usable immediately. No password or cookie is needed for this mode.
2. **Optionally import or sync more.** Drop your Letterboxd export (`.zip` or `.csv`)
   onto the setup screen, or install the Chrome extension: it reads your full history
   using your own logged-in Letterboxd tab and keeps both sides in sync every six hours.
3. **Pick a list and swipe.** Choose any list from the catalog. Films already in your
   diary, watchlist or skipped set are filtered out before the deck is built.
   - **Right / →** add to watchlist · **Up / ↑** log as watched ·
     **Left / ←** skip (hidden from future decks) · **Space** flip for details
4. **Write-back.** Swipes are saved to Swiperboxd. If the extension is connected it
   replays them to Letterboxd from your browser, so your Letterboxd account stays the
   source of truth. Watchlist adds also teach the app which genres you prefer.

Scheduled Vercel cron jobs refresh the list catalog and keep the Supabase project
active; a scheduled GitHub Actions scrape worker (`.github/workflows/scrape.yml`)
drains `scrape_jobs`, `.github/workflows/sync-users.yml` refreshes users hourly,
and the extension can do per-user scraping from your browser.

**Tech Stack:**
- Backend: FastAPI (Python 3.11+)
- Frontend: Vanilla JavaScript (ES modules)
- Database: Supabase (PostgreSQL)
- Deployment: Vercel Serverless
- Extension: Chrome Manifest V3

---

## Prerequisites

### Required

- **Python:** 3.11 or higher
- **pip:** Latest version
- **Letterboxd Account:** A public Letterboxd profile (the extension also needs a signed-in Letterboxd tab)

### Optional (for development)

- **Node.js:** 18+ (for frontend tests only)
- **Supabase Account:** For production database (falls back to in-memory store without it)
- **Chrome Browser:** For extension development/testing

---

## Environment Configuration

Copy `.env.template` to `.env` and configure the following variables:

### Required Variables

| Variable | Description | How to Generate |
|----------|-------------|-----------------|
| _(derived)_ | Session tokens are signed with a key derived from `SUPABASE_SERVICE_ROLE_KEY` — no separate key to generate | Set `SUPABASE_SERVICE_ROLE_KEY` below |

### Production Variables

| Variable | Required | Description |
|----------|----------|-------------|
| `SUPABASE_URL` | Yes | Your Supabase project URL (e.g., `https://xxx.supabase.co`) |
| `SUPABASE_SERVICE_ROLE_KEY` | Yes | Supabase service role key (bypasses RLS for server-side writes) |
| `CRON_SECRET` | Yes | Shared secret for cron endpoints. Vercel provides this automatically for Vercel Cron and sends it as `Authorization: Bearer <secret>`. |
| `VERCEL_CRON_SECRET` | No | Local/dev fallback for the cron secret when `CRON_SECRET` is not set. |

### Optional Variables

| Variable | Default | Description |
|----------|---------|-------------|
| `SCRAPER_BACKEND` | `http` | Set to `mock` for development/testing (uses mock data) |
| `APP_ENV` | `development` | Set to `production` for strict hosts/HSTS and fail-fast without Supabase (migrations stay available behind `CRON_SECRET`) |
| `TARGET_PLATFORM_BASE_URL` | `https://letterboxd.com` | Override Letterboxd base URL (for testing) |
| `TARGET_PLATFORM_TIMEOUT_SECONDS` | `20.0` | HTTP timeout for scraping requests |

### Example `.env` File

```bash
# Production (Supabase; session signing key derives from the service role key)
SUPABASE_URL=https://your-project.supabase.co
SUPABASE_SERVICE_ROLE_KEY=your-service-role-key
CRON_SECRET=your-random-secret-string
VERCEL_CRON_SECRET=your-random-secret-string  # optional local fallback

# Optional
SCRAPER_BACKEND=http
APP_ENV=development
```

**Important Notes:**
- Without `SUPABASE_URL`, the app uses an in-memory store (data is wiped on restart)
- The backend **must** use `SUPABASE_SERVICE_ROLE_KEY` for all Supabase access
- Do **not** ship write access through public/anon DB keys; keep browser clients on backend APIs with session auth
- Session signing derives from `SUPABASE_SERVICE_ROLE_KEY`; rotating it invalidates existing sessions (users re-login once)

### Supabase Database Setup

Before running the app, initialize your Supabase database schema by applying the
files in `db/migrations/` in numeric order (`000` through `011`):

1. Go to your Supabase project dashboard
2. Navigate to **SQL Editor**
3. Open each file in `db/migrations/` in order and click **Run**

What the migrations do:
- `000_init_schema.sql` creates the 8 tables, indexes and RLS policies. It drops
  and recreates policies, so it is safe to re-run.
- `001_keepalive_rpc.sql` and `008_harden_keepalive.sql` add and lock down the
  keepalive RPC.
- `002_revoke_exec_sql.sql` revokes `exec_sql` from `public`, `anon` and
  `authenticated`; only `service_role` can execute it.
- `003`–`007` add the deck sample, throttle, memberships, ingest progress and
  discovery sample RPCs.
- `009_scrape_pipeline.sql` adds `scrape_jobs`, `scrape_runs`, `metadata_status`
  and `claim_scrape_jobs`.
- `010_writeback_events.sql` adds `writeback_events`.
- `011_user_sync_cursor.sql` adds `users.last_synced_at`.

**Note:** The RLS policies block direct browser access to tables. All data operations
must go through the backend API endpoints using the `service_role` key. Do not call
`exec_sql` from the dashboard or browser; it is reserved for server-side migrations.

---

## Installation & Setup

### 1. Clone the Repository

```bash
git clone <repository-url>
cd <repository-name>
```

### 2. Create Virtual Environment

```bash
python -m venv .venv
```

### 3. Activate Virtual Environment

**Linux/macOS:**
```bash
source .venv/bin/activate
```

**Windows (PowerShell):**
```powershell
.venv\Scripts\Activate.ps1
```

**Windows (CMD):**
```cmd
.venv\Scripts\activate.bat
```

### 4. Install Dependencies

```bash
pip install -e ".[dev]"
```

This installs:
- Core dependencies: FastAPI, uvicorn, httpx, beautifulsoup4, supabase, cryptography, etc.
- Development dependencies: pytest, pytest-cov, playwright, hypothesis, ruff, mypy

### 5. Configure Environment

```bash
cp .env.template .env
# Edit .env with your configuration
```

### 6. Verify Database Setup (Optional)

If you've run the migrations in the Supabase Dashboard (step above), verify the setup:

```sql
-- Check tables exist
SELECT table_name FROM information_schema.tables WHERE table_schema = 'public';

-- Check RLS is enabled
SELECT tablename, rowsecurity FROM pg_tables WHERE schemaname = 'public';

-- Check exec_sql is service-role only
SELECT proname, proacl FROM pg_proc WHERE proname = 'exec_sql';
```

You should see 8 tables, RLS enabled on all of them, and no `anon` or
`authenticated` EXECUTE grant on `exec_sql`.

**Alternative:** The `/db/migrate` endpoint works in production but requires the
cron bearer secret (never a user session token):
```bash
curl -X POST http://localhost:8000/db/migrate \
  -H "Authorization: Bearer <CRON_SECRET>"
```

### 7. Start the Development Server

```bash
uvicorn src.api.app:app --host 0.0.0.0 --port 8000 --reload
```

The application will be available at `http://localhost:8000`

---

## Usage

### Web Application

1. **Open the App:**
   ```
   http://localhost:8000
   ```

2. **Connect:**
   - Enter your Letterboxd username and click connect (public mode: reads your
     public diary and watchlist; nothing to paste).
   - Optional: import your Letterboxd export (`.zip`/`.csv`) from the setup screen
     or the header menu, or use the Chrome extension for full two-way sync.

3. **Browse Lists:**
   - Click the list dropdown to see available Letterboxd lists
   - Search for specific lists using the search bar
   - Select a list to load movies

4. **Swipe Movies:**
   - **Swipe Right / →:** Add to watchlist
   - **Swipe Left / ←:** Skip (excluded from future decks)
   - **Swipe Up / ↑:** Log as watched
   - **Space:** Flip card to see details

### API Endpoints

**Health Check:**
```bash
curl http://localhost:8000/health
```

**List Catalog:**
```bash
curl http://localhost:8000/lists/catalog
```

**Get List Details:**
```bash
curl http://localhost:8000/lists/official-best-picture
```

**Get Deck for List:**
```bash
curl "http://localhost:8000/lists/official-best-picture/deck?user_id=your-username"
```

**Submit Swipe Action:**
```bash
curl -X POST http://localhost:8000/actions/swipe \
  -H "Content-Type: application/json" \
  -H "X-Session-Token: your-encrypted-token" \
  -d '{"user_id": "your-username", "movie_slug": "the-shawshank-redemption", "action": "watchlist"}'
```

### Using Mock Data (Development)

Set `SCRAPER_BACKEND=mock` in `.env` to use mock data instead of scraping Letterboxd:

```bash
SCRAPER_BACKEND=mock
```

This is useful for:
- Development without hitting Letterboxd's servers
- Testing without a Letterboxd account
- Running tests in CI/CD pipelines

---

## Testing

### Run All Tests

```bash
# Python tests
pytest tests/ -q

# JavaScript tests (requires Node.js)
npm run test:web

# Run both
npm test
```

### Run Specific Test File

```bash
pytest tests/test_api.py -q
```

### Run Tests with Coverage

```bash
pytest tests/ --cov=src --cov-report=html
```

### Test Layers and Gates

| Layer | Command | Gate in CI (Build) |
|---|---|---|
| Python unit, API, contract, E2E | `pytest tests -q` | must pass; coverage `--cov-fail-under=78` |
| JS unit + properties | `npm run test:web` | must pass; line/branch/function coverage floors |
| Python mutation (security, backoff) | `npm run test:mutation:py` | zero surviving mutants |
| JS mutation (web state, extension helpers) | `npm run test:mutation` | Stryker `break` threshold (local; ~5 min) |
| Visual + accessibility (desktop, mobile, dark) | `npm run test:a11y` | Build (after Chromium install); regenerate with `SWIPER_UPDATE_BASELINES=1` |
| Load (local only) | `npm run test:load -- --host http://localhost:8000` | none; never point at production |
| Real Postgres migrations | `pytest tests/test_migrations_postgres.py` | runs when Docker is available |

### Test Configuration

- **Supabase Integration Tests:** Automatically skipped when `SUPABASE_URL` is not set
- **Mock Scraper:** Tests use `SCRAPER_BACKEND=mock` by default
- **In-Memory Store:** Tests use `InMemoryStore` to avoid database dependencies

---

## Deployment

### Vercel Deployment

1. **Install Vercel CLI:**
   ```bash
   npm install -g vercel
   ```

2. **Set Environment Variables:**
   - Go to your Vercel project dashboard
   - Navigate to Settings → Environment Variables
   - Add all production variables (see [Environment Configuration](#environment-configuration))
   - Set `APP_ENV=production`

3. **Configure Cron Jobs:**
   - Vercel automatically reads `vercel.json` for cron configuration
   - Vercel automatically provides `CRON_SECRET` to cron invocations and sends it as `Authorization: Bearer <secret>`; no extra header is needed. Set `VERCEL_CRON_SECRET` only as a local/dev fallback.
   - Cron jobs will run at:
     - **02:00 UTC:** Refresh list catalog
     - **04:00 UTC:** Sync all users' watchlist/diary
     - **03:30 UTC:** Backfill missing metadata

4. **Deploy:**
   ```bash
   vercel --prod
   ```

### Database Migrations (Production)

**Important:** `POST /db/migrate` runs in production behind `Authorization: Bearer <CRON_SECRET>` (a user session token is rejected). Note: it executes migrations through the `exec_sql` RPC, which must exist in the project (created by migration `000`); projects bootstrapped via the Management API may need that one function created via the SQL Editor first.

Run migrations locally against the production Supabase URL **before** deploying schema changes:

```bash
# Set production Supabase credentials in .env
SUPABASE_URL=https://your-prod-project.supabase.co
SUPABASE_SERVICE_ROLE_KEY=your-prod-service-role-key

# Run migrations locally
python -c "from src.api.database import run_migrations; run_migrations()"
```

---

## Chrome Extension

### Installation (ZIP)

1. **Open the install page** at `/install` on a running Swiperboxd instance (for
   local development, <http://localhost:8000/install>).
2. **Download** `swiperboxd-sync.zip` and unzip it to a folder you will keep.
3. **Load in Chrome:**
   - Open `chrome://extensions`
   - Enable **Developer mode** (top-right toggle)
   - Click **Load unpacked**
   - Select the unzipped folder containing `manifest.json`

4. **Pin to Toolbar:**
   - Click the puzzle icon in Chrome toolbar
   - Pin "Swiperboxd Sync" for easy access

### Configuration

The extension can auto-configure or be manually configured:

**Auto-Configuration:**
1. Sign in to your Swiperboxd web app
2. The extension automatically detects your credentials via `postMessage`

**Manual Configuration:**
1. Click the extension icon
2. Enter:
   - API Base URL (e.g., `https://your-app.vercel.app`)
   - Your Letterboxd username
   - Your session token (from the web app)
3. Click **Save credentials**

### Usage

1. **Sign in to Letterboxd** in the same browser profile
2. **Open the extension popup**
3. **Click "Start sync"** to begin syncing:
   - Watchlist (all pages)
   - Diary (all pages)
   - List catalog (popular lists)
   - Movie metadata (missing films)

**Features:**
- Live progress tracking per page
- Stop/resume sync at any time
- Auto-sync every 6 hours (optional)
- Backfill missing Letterboxd Film IDs

### Extension Architecture

- **Service Worker:** Scrapes Letterboxd using your browser's session cookie
- **Content Script:** Forwards credentials from web app to extension
- **Batch Upload:** Pushes data to API in batches of 50 items
- **Retry Logic:** Exponential backoff on failures

---

## Production Readiness Checklist

This section covers what's been implemented for production stability:

### ✅ Error Handling & Recovery

- **Automatic Retries:** All API calls with exponential backoff (up to 3 attempts)
- **Watchlist Write Verification:** Verifies film was actually added after POST (multi-endpoint fallback)
- **Cross-Sync Retries:** Automatic retry on fetch failures with 2 attempts
- **Graceful Degradation:** App continues working even if one component fails
- **Detailed Logging:** All operations logged with request IDs for debugging

### ✅ Security

- **CORS Protection:** Configured for allowed origins only
- **Trusted Host Validation:** Rejects requests from unauthorized hosts
- **Security Headers:** Sets content type, frame, XSS protection headers
- **Input Validation:** All API inputs validated via Pydantic models
- **Session Encryption:** Fernet-based encryption for session tokens
- **HTTPS:** Terminated by Vercel; CORS allow-lists the production origins

### ✅ Monitoring & Diagnostics

- **Request Logging:** All API requests logged with status codes and response times
- **Error Context:** Error responses include path and error code for debugging
- **Performance Metrics:** Tracks sync phase, progress, and completion status
- **Extension Diagnostics:** Logs browser context, user agent, presence signals

### ✅ API Reliability

- **CORS Middleware:** Enables browser clients to communicate with API
- **Connection Pooling:** Reuses HTTP connections for better performance
- **Timeout Protection:** All Letterboxd fetches have 20s timeout
- **Rate Limiting Ready:** Framework supports adding rate limits per endpoint
- **Status Codes:** Proper HTTP status codes for all responses

### How to Deploy

1. **Set Environment Variables** in Vercel dashboard

   ```bash
   UPSTASH_REDIS_REST_URL=<your-upstash-url>
   UPSTASH_REDIS_REST_TOKEN=<your-upstash-token>
   SUPABASE_URL=<your-url>
   SUPABASE_SERVICE_ROLE_KEY=<your-key>
   CRON_SECRET=<random-secret>
   APP_ENV=production
   ```

2. **Verify Production Settings**

   - Check that CORS only allows production origins (HTTPS is terminated by Vercel)
   - Verify Supabase connection string

3. **Deploy**

   ```bash
   vercel deploy --prod
   ```

4. **Monitor**

   - Check Vercel logs for errors
   - Monitor API response times (target: <2s p95)
   - Track sync completion rates (target: >95%)
   - Watch for unhandled exceptions

### Known Limitations & Fixes

**Watchlist Write Verification:** The extension verifies that a film was actually added to Letterboxd after posting. This is necessary because Letterboxd sometimes accepts requests but doesn't recognize the form parameters. If verification fails after 3 endpoint attempts, the write is rejected and logged for debugging.

**Cross-Sync Timeouts:** If the extension doesn't get a response within 3 minutes, the cross-sync times out. This is by design to prevent long-running background tasks from consuming resources. The extension can be re-triggered from the popup.

**Missing Letterboxd Film IDs:** Some films may not have their Letterboxd Film ID available initially. The `backfill` cron job fills these in over time.

**httpx 0.29:** `requirements.txt` pins `httpx==0.28.1` because `supabase==2.34.1` requires `httpx<0.29`. Upgrade `supabase` first; do not force-resolve httpx.

---

## Project Structure

```
.
├── .github/workflows/           # Build, CodeQL, Semgrep, Bandit, TruffleHog, scrape, sync-users
├── api/
│   └── index.py                 # Vercel entry point
├── db/
│   └── migrations/              # SQL migrations 000-011
├── extension/
│   ├── background.js            # MV3 service worker (scraping logic)
│   ├── common.js                # Shared extension helpers
│   ├── content.js               # Content script (credential forwarding)
│   ├── letterboxd-content.js    # Letterboxd page bridge
│   ├── popup.html/js            # Extension UI
│   ├── manifest.json            # MV3 manifest
│   └── icons/                   # Extension icons
├── scripts/
│   ├── check_requirements_pins.py  # Verify hash-pinned CI requirements
│   ├── periodic_sync.py         # Local sync script (alternative to cron)
│   ├── scrape_worker.py         # Drain the scrape_jobs queue
│   ├── seed_supabase.py         # Seed database with initial data
│   └── smoke_test_app.py        # End-to-end smoke tests
├── src/
│   ├── api/
│   │   ├── app.py               # FastAPI app, middleware and router wiring
│   │   ├── routers/             # auth, lists and extension routes
│   │   ├── workers/sync.py      # Background sync worker
│   │   ├── cron.py              # Cron job handlers
│   │   ├── store.py             # Store protocol + implementations
│   │   ├── database.py          # Supabase client + migrations
│   │   ├── security.py          # Fernet encryption helpers
│   │   └── providers/
│   │       └── letterboxd.py    # Scraper implementations
│   ├── shared/                  # Shared notes/helpers
│   └── web/
│       ├── index.html           # Single-page app shell
│       ├── install.html         # Extension ZIP install page
│       ├── app.js               # Frontend logic (vanilla JS)
│       ├── state.js             # Suppression store + ingest polling
│       └── styles.css           # Styles
├── tests/                       # Python, JS, browser, property and load tests
├── .env.template                # Environment variable template
├── pyproject.toml               # Python project configuration
├── requirements.txt             # Python runtime dependencies (pinned)
├── requirements-ci.txt          # Hash-pinned CI dependencies
├── package.json                 # Node.js scripts
├── vercel.json                  # Vercel deployment config
└── README.md                    # This file
```

---

## Troubleshooting

### Common Issues

#### 1. Session signing key missing

**Problem:** In production with neither `SUPABASE_SERVICE_ROLE_KEY` nor a legacy
`MASTER_ENCRYPTION_KEY` set, session tokens cannot be signed or verified
(`server_misconfigured`). Locally a fixed dev key is used automatically.

**Solution:** Set `SUPABASE_SERVICE_ROLE_KEY` in your environment (it is also
required for the database); that single secret now derives the signing key.

#### 2. "Supabase not configured" / Using InMemoryStore

**Problem:** Supabase credentials are missing or invalid.

**Solution:**

- Verify `SUPABASE_URL` and `SUPABASE_SERVICE_ROLE_KEY` are set in `.env`
- Check that the URL format is correct: `https://xxx.supabase.co`
- Ensure the service role key (not anon key) is used

#### 3. Session Cookie Invalid / Expired

**Problem:** Letterboxd session cookie has expired or is invalid.

**Solution:**

1. Log out of Letterboxd and log back in
2. Get a fresh cookie from DevTools → Application → Cookies
3. Re-authenticate in the app with the new cookie

#### 4. Extension Not Syncing

**Problem:** Extension shows "Not signed in to Letterboxd" or sync fails.

**Solution:**

- Ensure you're signed in to letterboxd.com in the same browser profile
- Check that the extension has permission to access letterboxd.com
- Try manually configuring the extension with your credentials

#### 5. Vercel Deployment: Empty Watchlist/Diary

**Problem:** User history is empty after sync on Vercel.

**Solution:**

- Letterboxd blocks Vercel's AWS IP ranges with 403 errors
- **Use the Chrome extension** for reliable syncing (runs in your browser)
- Server-side sync only works on non-Vercel deployments

#### 6. Rate Limiting Errors

**Problem:** Getting 429 errors when refreshing lists or swiping.

**Solution:**

- **Swipe actions:** Wait 500ms between swipes
- **Manual refresh:** Wait 5 minutes between refresh requests
- **Ingest:** Wait 1 second between ingest requests

#### 7. Database Migration Fails

**Problem:** `POST /db/migrate` returns 403 or fails.

**Solution:**

- Send `Authorization: Bearer <CRON_SECRET>` (user session tokens are rejected with 403)
- Check Supabase credentials are correct
- If every migration fails with "Could not find the function public.exec_sql", create that one function via the SQL Editor (see Database Migrations above)

### Debug Mode

Enable verbose logging by setting the log level:

```bash
# In your terminal before starting the server
export PYTHONUNBUFFERED=1
uvicorn src.api.app:app --log-level debug
```

### Getting Help

1. Check the [PRD.md](PRD.md) for detailed technical specifications
2. Review the API contract in PRD.md Section 4
3. Check server logs for error messages (all logs use `flush=True`)
4. For extension issues, check the service worker console:
   - `chrome://extensions` → Swiperboxd Sync → "service worker" link

---

## Development Workflow

### Local Development

1. **Start the server with auto-reload:**

   ```bash
   uvicorn src.api.app:app --host 0.0.0.0 --port 8000 --reload
   ```

2. **Re-run tests after changes:**

   ```bash
   pytest tests/ -q
   ```

3. **Use mock scraper for faster iteration:**

   ```bash
   SCRAPER_BACKEND=mock uvicorn src.api.app:app --reload
   ```

### Code Quality

Run `npm test` for the web state tests and Python suite (`tests/`). The API
tests use synthetic data, disable dotenv loading, and block remote socket
connections; they do not require database credentials or a scraper session.
The same suite is the required Build check on every pull request.

The runtime pin and package minimum use `cryptography` 50.0.1, including the fix
for [GHSA-g6cj-pr64-35w5](https://github.com/pyca/cryptography/security/advisories/GHSA-g6cj-pr64-35w5).
Session compatibility tests decrypt synthetic tokens generated with 48.0.1 and
check rejection of wrong keys and tampered tokens. The application continues to
use the same Fernet format and SHA-256 key derivation. Session signing now
derives from `SUPABASE_SERVICE_ROLE_KEY`, so rotating that key logs users out once.

Extension diary/watchlist batches insert missing memberships and ignore rows
already present. Placeholder creation also ignores existing movies atomically,
so it cannot replace real metadata during concurrent syncs. Movie placeholder
requests contain at most 200 rows and return only newly inserted slugs for
enrichment; membership responses omit unused database row bodies. The API's
`result.added` remains the number of accepted nonblank input entries, including
duplicates and existing memberships, for extension compatibility. It is not a
new-row count. Real movie metadata updates continue through `upsert_movie`.
Batch persistence failures return HTTP 503, so the extension reports the failure
instead of treating it as a successful sync with no more history to load.
These changes require no schema migration and do not remove existing records.

**Linting:**

```bash
# Python
python -m compileall src

# Or use npm script
npm run lint
```

**Type Checking:**

```bash
# Install mypy
pip install mypy

# Run type checker
mypy src/
```

### Database Schema Changes

1. Create a new migration file in `db/migrations/` (if migrations directory exists)
2. Test locally against a development Supabase instance
3. Run migrations against production **before** deploying code changes
4. Never run migrations via the API in production

---

## License

Apache-2.0. See [LICENSE](LICENSE) and [NOTICE](NOTICE).

## Contributing

Follow [CONTRIBUTING.md](CONTRIBUTING.md) and the repository PR template.
Shared configuration updates must retain this repository's reviewed Action
versions. The LFS guard checks the current index with a depth-one checkout and
reports scan failures; historical blobs are not needed for that check.

## Support

[Add support contact information here]
