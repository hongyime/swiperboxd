# Swiperboxd Sync (Chrome extension)

Scrapes your Letterboxd watchlist and diary using **your** logged-in browser
session, then pushes the film slugs to the Swiperboxd backend in batches.

Letterboxd blocks Vercel's AWS IP ranges with 403, so server-side scraping
fails in production. This extension sidesteps that by running in your browser.

## Install (ZIP)

1. Open `/install` on a running Swiperboxd instance and download
   `swiperboxd-sync.zip`, then unzip it to a folder you will keep.
2. Open `chrome://extensions`.
3. Enable **Developer mode** (top-right).
4. Click **Load unpacked** → pick the unzipped folder containing `manifest.json`.
5. Pin the Swiperboxd Sync icon to the toolbar.
6. Sign in to Letterboxd in the same browser profile.

## Configure

Open the extension popup and either:

- **Auto**: sign in to your Swiperboxd site in the same browser — the content
  script picks up credentials via `postMessage` automatically, or
- **Manual**: paste your API base URL, username, and session token into the
  popup fields, then click **Save credentials**.

Click **Start sync**. The popup shows live progress per page. **Stop sync**
halts after the in-flight batch flushes.

Tick **Auto-sync every 6 hours** to run periodically in the background.

Version 0.2.0 tightens watchlist verification, adds popup test/retry/diagnostics,
and ships as ZIP-only distribution. The documented six-hour auto-sync interval
is unchanged; automatic updates can be up to six hours old. **Start full sync**
is still available whenever you need fresh data.

For an existing unpacked installation, download a fresh ZIP, replace the contents
of the loaded folder (or point Chrome at the new unzipped folder), and click
**Reload** on `chrome://extensions/`. Deploying the web app does not replace the
files already loaded by Chrome.

## Files

| File | Purpose |
|------|---------|
| `manifest.json` | MV3 config (cookies + storage + alarms, letterboxd + swiperboxd host perms) |
| `popup.html` / `popup.js` | UI + controller |
| `background.js` | Service worker — scrapes Letterboxd, pushes batches |
| `content.js` | Forwards login credentials from the Swiperboxd web app |
| `icons/` | 48/128px PNG icons |
