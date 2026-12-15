// bg-config.js — Config, shared state, storage and credential helpers.
/* exported ALARM_NAME, AUTO_SYNC_PERIOD_MINUTES, BATCH_FLUSH_THRESHOLD, CREDENTIAL_KEYS, DEFAULT_API_BASE, DEFAULT_DISCOVER_PAGES, DEFAULT_FILL_LIST_PAGES, DEFAULT_FILL_MAX_LISTS, LB_BASE, MAX_LOG_ENTRIES, MAX_PAGES_HARD_CAP, METADATA_BATCH_SIZE, MOVIE_DELAY_MS, PAGE_DELAY_MS, SYNC_CHECKPOINT_KEY, SYNC_LOG_KEY, SYNC_RUNNING_KEY, SYNC_STORAGE_KEYS, appendLogToStorage, broadcast, clearSyncCheckpoint, getConfig, getLetterboxdCookie, log, reconcileAutoSyncAlarm, resetState, setSyncedConfig, sleep, syncState, writeSyncCheckpoint */
// Swiperboxd Sync — service worker (MV3)
//
// Responsibilities
//   1. Self-register the user via their Letterboxd cookie (no web-app login
//      required). POST /api/extension/register exchanges the Letterboxd
//      session cookie for a Swiperboxd session token.
//   2. Scrape the authenticated user's watchlist + diary using
//      credentials: "include" so Letterboxd treats the request as
//      coming from the user's own browser.
//   3. Scrape public lists (any /owner/list/<slug>/) — multi-page.
//   4. Scrape individual /film/<slug>/ pages for metadata (JSON-LD primary,
//      HTML selectors fallback).
//   5. Batch-push each scraped unit to the API with retries + exponential
//      backoff. No intermediate files or queues — each batch is an immediate
//      round-trip to Supabase via the backend.
importScripts("common.js");

const DEFAULT_API_BASE = "https://swiperboxd.vercel.app";
const LB_BASE = "https://letterboxd.com";
const BATCH_FLUSH_THRESHOLD = 50;
const METADATA_BATCH_SIZE = 10;
const MAX_PAGES_HARD_CAP = 300;
const PAGE_DELAY_MS = 900;
const MOVIE_DELAY_MS = 200; // Aggressive metadata scraping
const ALARM_NAME = "swiperboxd-periodic-sync";
const AUTO_SYNC_PERIOD_MINUTES = 6 * 60;
const SYNC_LOG_KEY = "swiperboxd-sync-log";
const SYNC_RUNNING_KEY = "swiperboxd-sync-running";
const SYNC_CHECKPOINT_KEY = "swiperboxd-sync-checkpoint";
const MAX_LOG_ENTRIES = 300;
const SYNC_STORAGE_KEYS = [
  "apiBase",
  "username",
  "sessionToken",
  "autoSync",
  "syncWatchlist",
  "syncDiary",
  "discoverLists",
  "fillLists",
  "discoverPages",
  "fillMaxLists",
  "fillListPages",
];
// Credentials stay in storage.local only; chrome.storage.sync is not
// end-to-end encrypted and would leak the session to every signed-in device.
const CREDENTIAL_KEYS = new Set(["apiBase", "username", "sessionToken"]);

// Public-list discovery defaults (overridable via chrome.storage)
const DEFAULT_DISCOVER_PAGES = 3;    // /lists/popular/page/1..N
const DEFAULT_FILL_MAX_LISTS = 25;   // how many under-scraped lists to fill per run
const DEFAULT_FILL_LIST_PAGES = 10;  // cap films-per-list at ~300 films

let syncState = {
  running: false,
  stopRequested: false,
  phase: "idle",
  currentPage: 0,
  totalPages: 0,
  watchlistFound: 0,
  diaryFound: 0,
  listFound: 0,
  listsDiscovered: 0,
  listsFilled: 0,
  moviesProcessed: 0,
  percent: 0,
  lastLog: null,
};

function resetState(phase = "starting", log = "sync starting") {
  syncState = {
    running: true,
    stopRequested: false,
    phase,
    currentPage: 0,
    totalPages: 0,
    watchlistFound: 0,
    diaryFound: 0,
    listFound: 0,
    listsDiscovered: 0,
    listsFilled: 0,
    moviesProcessed: 0,
    percent: 0,
    lastLog: log,
  };
}

function broadcast() {
  chrome.runtime.sendMessage({ type: "SYNC_STATE", state: syncState }).catch(() => {});
}

function log(msg) {
  console.log("[swiperboxd-ext]", msg);
  syncState.lastLog = msg;
  broadcast();
  appendLogToStorage(msg);
}

async function getConfig() {
  const [local, synced] = await Promise.all([
    chrome.storage.local.get(["apiBase", "username", "sessionToken", "autoSync"]),
    chrome.storage.sync.get(["apiBase", "username", "sessionToken", "autoSync"]).catch(() => ({})),
  ]);
  const merged = { ...synced, ...local };
  const safeBase = normalizeApiBase(merged.apiBase || DEFAULT_API_BASE);
  return {
    ...merged,
    apiBase: safeBase || DEFAULT_API_BASE,
  };
}

async function reconcileAutoSyncAlarm() {
  const cfg = await getConfig();
  if (!cfg.autoSync) {
    await chrome.alarms.clear(ALARM_NAME);
    return;
  }
  const existing = await chrome.alarms.get(ALARM_NAME);
  if (existing?.periodInMinutes === AUTO_SYNC_PERIOD_MINUTES) return;
  // Migrate legacy 15-minute alarms once, without postponing an already
  // correct six-hour alarm whenever the browser or extension starts.
  await chrome.alarms.create(ALARM_NAME, {
    delayInMinutes: AUTO_SYNC_PERIOD_MINUTES,
    periodInMinutes: AUTO_SYNC_PERIOD_MINUTES,
  });
}

async function setSyncedConfig(values) {
  const allowed = {};
  const syncable = {};
  for (const key of SYNC_STORAGE_KEYS) {
    if (Object.prototype.hasOwnProperty.call(values, key)) {
      allowed[key] = values[key];
      if (!CREDENTIAL_KEYS.has(key)) syncable[key] = values[key];
    }
  }
  if (!Object.keys(allowed).length) return;
  await chrome.storage.local.set(allowed);
  if (Object.keys(syncable).length) {
    await chrome.storage.sync.set(syncable).catch(() => {});
  }
}

async function writeSyncCheckpoint(checkpoint) {
  await chrome.storage.local.set({ [SYNC_CHECKPOINT_KEY]: checkpoint });
}

async function clearSyncCheckpoint() {
  await chrome.storage.local.remove(SYNC_CHECKPOINT_KEY);
}

async function getLetterboxdCookie() {
  try {
    const c = await chrome.cookies.get({ url: LB_BASE, name: "letterboxd.user.CURRENT" });
    return c && c.value ? c.value : null;
  } catch {
    return null;
  }
}

function sleep(ms) {
  return new Promise((r) => setTimeout(r, ms));
}

// Persist a log line to chrome.storage so it survives popup close/SW restart
function appendLogToStorage(line) {
  const entry = `[${new Date().toLocaleTimeString()}] ${line}`;
  chrome.storage.local.get(SYNC_LOG_KEY).then((data) => {
    const entries = Array.isArray(data[SYNC_LOG_KEY]) ? data[SYNC_LOG_KEY] : [];
    entries.push(entry);
    if (entries.length > MAX_LOG_ENTRIES) entries.splice(0, entries.length - MAX_LOG_ENTRIES);
    chrome.storage.local.set({ [SYNC_LOG_KEY]: entries });
  }).catch(() => {});
}

