// Swiperboxd Sync — popup controller

const el = (id) => document.getElementById(id);
const DEFAULT_API_BASE = "https://swiperboxd.vercel.app";
const SYNC_LOG_KEY = "swiperboxd-sync-log";

/**
 * Robust wrapper for chrome.runtime.sendMessage that handles 
 * context invalidation and disconnect errors gracefully.
 */
function safeSendMessage(message) {
  return new Promise((resolve) => {
    if (typeof chrome === "undefined" || !chrome.runtime || !chrome.runtime.sendMessage) {
      resolve({ ok: false, error: "Extension context invalidated. Please reopen this popup." });
      return;
    }
    try {
      chrome.runtime.sendMessage(message, (response) => {
        if (chrome.runtime.lastError) {
          resolve({ ok: false, error: chrome.runtime.lastError.message });
        } else {
          resolve(response);
        }
      });
    } catch (e) {
      resolve({ ok: false, error: e.message });
    }
  });
}

// Keep the service worker alive while this popup is open
let _port = null;
try {
  if (typeof chrome !== "undefined" && chrome.runtime && chrome.runtime.connect) {
    _port = chrome.runtime.connect({ name: "popup" });
  }
} catch (e) {
  console.warn("[popup] runtime.connect failed:", e.message);
}

async function getStorage() {
  const keys = [
    "apiBase", "username", "sessionToken", "autoSync", "lastSync",
    "syncHistory", "syncWatchlist", "syncDiary", "discoverLists", "fillLists",
    "discoverPages", "fillMaxLists", "fillListPages",
  ];
  try {
    const [local, synced] = await Promise.all([
      chrome.storage.local.get(keys),
      chrome.storage.sync.get(keys).catch(() => ({})),
    ]);
    return { ...synced, ...local };
  } catch (e) {
    console.warn("[popup] storage.get failed:", e.message);
    return {};
  }
}
async function setStorage(obj) {
  try {
    await chrome.storage.local.set(obj);
    await chrome.storage.sync.set(obj).catch(() => {});
  } catch (e) {
    console.warn("[popup] storage.set failed:", e.message);
  }
}

function logLine(target, msg) {
  const log = el(target);
  if (!log) return;
  const time = new Date().toLocaleTimeString();
  const line = `[${time}] ${msg}`;
  log.textContent = line + "\n" + log.textContent;
  // Persist popup-originated log lines too
  if (target === "log") {
    chrome.storage.local.get(SYNC_LOG_KEY).then((data) => {
      const entries = Array.isArray(data[SYNC_LOG_KEY]) ? data[SYNC_LOG_KEY] : [];
      entries.push(line);
      if (entries.length > 300) entries.splice(0, entries.length - 300);
      chrome.storage.local.set({ [SYNC_LOG_KEY]: entries });
    }).catch(() => {});
  }
}

async function loadLogHistory() {
  try {
    const data = await chrome.storage.local.get(SYNC_LOG_KEY);
    const entries = Array.isArray(data[SYNC_LOG_KEY]) ? data[SYNC_LOG_KEY] : [];
    if (entries.length) {
      // Show newest first (entries are oldest-first in storage)
      const logEl = el("log");
      if (logEl) logEl.textContent = [...entries].reverse().join("\n");
    }
  } catch (e) {
    console.warn("[popup] loadLogHistory failed:", e);
  }
}

async function checkLetterboxdSession() {
  try {
    const cookie = await chrome.cookies.get({ url: "https://letterboxd.com", name: "letterboxd.user.CURRENT" });
    if (cookie && cookie.value) {
      el("lb-dot").className = "dot ok";
      el("lb-status").textContent = "Signed in";
      return cookie.value;
    }
  } catch { /* ignore */ }
  el("lb-dot").className = "dot err";
  el("lb-status").textContent = "Not signed in";
  return null;
}

function renderApiStatus(cfg) {
  if (cfg.username && cfg.sessionToken) {
    el("api-dot").className = "dot ok";
    el("api-status").textContent = cfg.username;
    if (el("connect-btn")) el("connect-btn").style.display = "none";
  } else {
    el("api-dot").className = "dot warn";
    el("api-status").textContent = "Not connected";
    if (el("connect-btn")) el("connect-btn").style.display = "block";
  }
}

function renderProgress(state) {
  if (!state) return;
  el("phase").textContent = state.phase || "idle";
  if (state.currentPage && state.totalPages) {
    el("page").textContent = `${state.currentPage} / ${state.totalPages}`;
    el("list-page").textContent = `${state.currentPage} / ${state.totalPages}`;
  } else if (state.currentPage) {
    el("page").textContent = `${state.currentPage}`;
    el("list-page").textContent = `${state.currentPage}`;
  }
  if (typeof state.watchlistFound === "number") el("wl-count").textContent = state.watchlistFound;
  if (typeof state.diaryFound === "number") el("diary-count").textContent = state.diaryFound;
  if (typeof state.listFound === "number") el("list-count").textContent = state.listFound;
  if (typeof state.listsDiscovered === "number") el("lists-discovered").textContent = state.listsDiscovered;
  if (typeof state.listsFilled === "number") el("lists-filled").textContent = state.listsFilled;
  if (typeof state.percent === "number") {
    const p = `${Math.max(0, Math.min(100, state.percent))}%`;
    el("progress-fill").style.width = p;
    el("list-progress-fill").style.width = p;
  }
  el("start-btn").disabled = !!state.running;
  el("stop-btn").disabled = !state.running;
  el("backfill-btn").disabled = !!state.running;
  el("scrape-list-btn").disabled = !!state.running;
  if (state.lastLog) {
    const target = (state.phase === "list" || state.phase === "movies") ? "list-log" : "log";
    logLine(target, state.lastLog);
  }
}

async function refreshStatus() {
  const cfg = await getStorage();
  el("api-base").value = cfg.apiBase || DEFAULT_API_BASE;
  el("auto-sync").checked = !!cfg.autoSync;
  el("opt-watchlist").checked = cfg.syncWatchlist !== false;
  el("opt-diary").checked = cfg.syncDiary !== false;
  el("opt-discover").checked = cfg.discoverLists !== false;
  el("opt-fill").checked = cfg.fillLists !== false;
  el("discover-pages").value = cfg.discoverPages ?? "";
  el("fill-max-lists").value = cfg.fillMaxLists ?? "";
  el("fill-list-pages").value = cfg.fillListPages ?? "";
  renderApiStatus(cfg);
  await checkLetterboxdSession();
  // Load full log history from storage first (survives popup close/SW restart)
  await loadLogHistory();
  // Then overlay current live state
  const resp = await safeSendMessage({ type: "GET_STATE" });
  if (resp && resp.state) renderProgress(resp.state);
}

el("connect-btn").addEventListener("click", async () => {
  const lbCookie = await checkLetterboxdSession();
  if (!lbCookie) {
    logLine("log", "ERROR: sign in to letterboxd.com first, then reopen this popup");
    return;
  }
  logLine("log", "Registering with Swiperboxd…");
  el("connect-btn").disabled = true;
  const apiBase = normalizeApiBase(el("api-base").value.trim() || DEFAULT_API_BASE);
  if (!apiBase) {
    logLine("log", "ERROR: invalid API base (Supabase URLs are not allowed)");
    return;
  }
  const resp = await safeSendMessage({ type: "REGISTER", apiBase });
  el("connect-btn").disabled = false;
  if (resp && resp.ok) {
    logLine("log", `Connected as ${resp.username}`);
    await refreshStatus();
  } else {
    logLine("log", `ERROR: ${resp?.error || "register failed"}`);
  }
});

el("test-btn").addEventListener("click", async () => {
  logLine("log", "Testing connection…");
  const lbCookie = await checkLetterboxdSession();
  logLine("log", lbCookie ? "Letterboxd: signed in" : "Letterboxd: NOT signed in");
  const cfg = await getStorage();
  const apiBase = normalizeApiBase(el("api-base").value.trim() || DEFAULT_API_BASE);
  if (!apiBase) {
    logLine("log", "ERROR: invalid API base");
    return;
  }
  try {
    const res = await fetch(`${apiBase}/health`, { credentials: "omit" });
    logLine("log", `Swiperboxd API: HTTP ${res.status}`);
  } catch (e) {
    logLine("log", `Swiperboxd API: unreachable (${e.message})`);
  }
  const stateResp = await safeSendMessage({ type: "GET_STATE" });
  logLine("log", `Background worker: ${stateResp?.state ? "responding" : "no state"}`);
  logLine("log", cfg.username ? `Connected as ${cfg.username}` : "Not connected to Swiperboxd");
});

el("retry-btn").addEventListener("click", async () => {
  const lbCookie = await checkLetterboxdSession();
  if (!lbCookie) { logLine("log", "ERROR: not signed in to Letterboxd"); return; }
  await persistSyncOptions();
  const cfg = await getStorage();
  logLine("log", "Retrying sync…");
  const resp = await safeSendMessage({
    type: "START_SYNC",
    syncWatchlist: cfg.syncWatchlist !== false,
    syncDiary: cfg.syncDiary !== false,
  });
  if (!resp?.ok) logLine("log", `ERROR: ${resp?.error || "could not start"}`);
});

el("diagnostics-btn").addEventListener("click", async () => {
  const cfg = await getStorage();
  const stateResp = await safeSendMessage({ type: "GET_STATE" });
  const logData = await chrome.storage.local.get(SYNC_LOG_KEY);
  const diagnostics = {
    generatedAt: new Date().toISOString(),
    extensionVersion: chrome.runtime.getManifest().version,
    userAgent: navigator.userAgent,
    apiBase: cfg.apiBase || DEFAULT_API_BASE,
    username: cfg.username || null,
    hasSessionToken: Boolean(cfg.sessionToken),
    autoSync: Boolean(cfg.autoSync),
    workerState: stateResp?.state || null,
    recentLog: (Array.isArray(logData[SYNC_LOG_KEY]) ? logData[SYNC_LOG_KEY] : []).slice(-100),
  };
  const blob = new Blob([JSON.stringify(diagnostics, null, 2)], { type: "application/json" });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = `swiperboxd-diagnostics-${Date.now()}.json`;
  a.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
  logLine("log", "Diagnostics exported (session token redacted)");
});

el("save-api-base").addEventListener("click", async () => {
  const apiBase = normalizeApiBase(el("api-base").value.trim() || DEFAULT_API_BASE);
  if (!apiBase) {
    logLine("log", "ERROR: invalid API base (use your backend URL)");
    return;
  }
  await setStorage({ apiBase });
  logLine("log", "API base saved");
});

async function persistSyncOptions() {
  await setStorage({
    syncWatchlist: el("opt-watchlist").checked,
    syncDiary: el("opt-diary").checked,
    discoverLists: el("opt-discover").checked,
    fillLists: el("opt-fill").checked,
  });
}

["opt-watchlist", "opt-diary", "opt-discover", "opt-fill"].forEach((id) => {
  el(id).addEventListener("change", persistSyncOptions);
});

el("save-caps").addEventListener("click", async () => {
  const toInt = (v) => { const n = parseInt(v, 10); return Number.isFinite(n) && n > 0 ? n : null; };
  const caps = {
    discoverPages: toInt(el("discover-pages").value),
    fillMaxLists: toInt(el("fill-max-lists").value),
    fillListPages: toInt(el("fill-list-pages").value),
  };
  await setStorage(caps);
  logLine("log", "Caps saved");
});

el("start-btn").addEventListener("click", async () => {
  const lbCookie = await checkLetterboxdSession();
  if (!lbCookie) { logLine("log", "ERROR: not signed in to Letterboxd"); return; }
  await persistSyncOptions();
  const cfg = await getStorage();
  logLine("log", "Starting full sync…");
  const resp = await safeSendMessage({
    type: "START_SYNC",
    syncWatchlist: cfg.syncWatchlist !== false,
    syncDiary: cfg.syncDiary !== false,
  });
  if (!resp?.ok) logLine("log", `ERROR: ${resp?.error || "could not start"}`);
});

el("backfill-btn").addEventListener("click", async () => {
  logLine("log", "Backfilling missing metadata…");
  el("backfill-btn").disabled = true;
  const resp = await safeSendMessage({ type: "BACKFILL" });
  el("backfill-btn").disabled = false;
  if (resp?.ok) logLine("log", `Backfill done — processed=${resp.processed ?? 0}`);
  else logLine("log", `ERROR: ${resp?.error || "backfill failed"}`);
});

el("stop-btn").addEventListener("click", async () => {
  logLine("log", "Stop requested");
  await safeSendMessage({ type: "STOP_SYNC" });
});

el("auto-sync").addEventListener("change", async () => {
  const on = el("auto-sync").checked;
  await setStorage({ autoSync: on });
  await safeSendMessage({ type: "SET_AUTO_SYNC", value: on });
  logLine("log", `Auto-sync ${on ? "enabled (6h)" : "disabled"}`);
});

el("scrape-list-btn").addEventListener("click", async () => {
  const lbCookie = await checkLetterboxdSession();
  if (!lbCookie) { logLine("list-log", "ERROR: not signed in to Letterboxd"); return; }
  const listUrl = el("list-url").value.trim();
  if (!listUrl) { logLine("list-log", "ERROR: paste a list URL first"); return; }
  const fetchMeta = el("fetch-metadata").checked;
  logLine("list-log", `Scraping ${listUrl}${fetchMeta ? " (+metadata)" : ""}…`);
  const resp = await safeSendMessage({ type: "SCRAPE_LIST", listUrl, fetchMetadata: fetchMeta });
  if (resp?.ok) logLine("list-log", `Done — ${resp.found} films`);
  else logLine("list-log", `ERROR: ${resp?.error || "scrape failed"}`);
});

// Tabs
document.querySelectorAll(".tab").forEach((t) => {
  t.addEventListener("click", () => {
    document.querySelectorAll(".tab").forEach((x) => x.classList.remove("active"));
    document.querySelectorAll(".pane").forEach((x) => x.classList.remove("active"));
    t.classList.add("active");
    el(`pane-${t.dataset.pane}`).classList.add("active");
  });
});

if (typeof chrome !== "undefined" && chrome.runtime && chrome.runtime.onMessage) {
  chrome.runtime.onMessage.addListener((msg) => {
    if (msg && msg.type === "SYNC_STATE") renderProgress(msg.state);
  });
}

el("clear-log-btn")?.addEventListener("click", async () => {
  await setStorage({ [SYNC_LOG_KEY]: [] });
  el("log").textContent = "";
});

refreshStatus().catch(e => console.error("[popup] refreshStatus failed:", e));
