import { createSuppressionStore, createSyncQueueStore, parseLetterboxdCsv, parseLetterboxdZip } from './state.js';
import { createReadLane } from './read-requests.js';

const catalogueReads = createReadLane();
const deckReads = createReadLane();
let accountVersion = 0;

const suppression = createSuppressionStore(() => Date.now());
const syncQueue = createSyncQueueStore();

function esc(str) {
  return String(str ?? '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#x27;');
}

function buildPosterVariants(url) {
  const base = String(url || '').trim();
  if (!base) {
    return { display: '', backdrop: '', srcset: '' };
  }

  const sizePattern = /\/image-(\d+)\//i;
  if (!sizePattern.test(base)) {
    return { display: base, backdrop: base, srcset: '' };
  }

  const withSize = (n) => base.replace(sizePattern, `/image-${n}/`);
  const display = withSize(600);
  const backdrop = withSize(1200);
  const srcset = `${withSize(300)} 300w, ${display} 600w, ${withSize(1200)} 1200w`;
  return { display, backdrop, srcset };
}

// ==================== STATE ====================

const state = {
  username: null,
  encryptedSession: null,
  displayUsername: null,
  hasSynced: false,
  syncStatusKnown: null,
  browseOnlyMode: false,
  deck: [],
  currentIndex: 0,
  isSyncing: false,
  lists: [],
  selectedListId: null,
  selectedListTitle: 'Choose a List',
  listSearchQuery: '',
};

const EXT_LOG_PREFIX = '[swiperboxd-web/ext]';
const EXT_MAX_PRESENT_SIGNALS = 20;
const EXT_MIN_VERSION = '0.2.0';

const extensionBridge = {
  presentSignals: [],
  authAttempts: 0,
  swipeAttempts: 0,
  crossSyncAttempts: 0,
  lastAuthRequestId: null,
  lastAuthError: null,
  lastAuthStartedAt: null,
  lastAuthCompletedAt: null,
};

const CROSS_SYNC_COOLDOWN_MS = 6 * 60 * 60 * 1000;
const crossSyncAttemptedUsers = new Set();

function extLog(message, meta) {
  const ts = new Date().toISOString();
  if (meta !== undefined) console.info(EXT_LOG_PREFIX, ts, message, meta);
  else console.info(EXT_LOG_PREFIX, ts, message);
}

function normalizeExtensionBridgeError(rawError, fallback = 'Extension bridge failed') {
  const original = String(rawError || '').trim();
  const lower = original.toLowerCase();

  if (lower.includes('unknown error occurred when fetching the script')) {
    return {
      code: 'script_fetch_failed',
      message:
        'Chrome could not load one of the extension scripts. Reload the extension on chrome://extensions, then refresh this page and try Connect again.',
      original,
    };
  }

  if (lower.includes('receiving end does not exist')) {
    return {
      code: 'receiving_end_missing',
      message:
        'The extension background worker is not reachable. Open the extension popup once (or reload the extension), then retry.',
      original,
    };
  }

  if (lower.includes('message port closed before a response was received')) {
    return {
      code: 'message_port_closed',
      message:
        'The extension worker stopped before replying. Reopen the extension popup and try again.',
      original,
    };
  }

  return {
    code: 'bridge_error',
    message: original || fallback,
    original,
  };
}

function isOlderVersion(value, minimum) {
  const a = String(value || '').split('.').map((n) => parseInt(n, 10) || 0);
  const b = String(minimum || '').split('.').map((n) => parseInt(n, 10) || 0);
  for (let i = 0; i < Math.max(a.length, b.length); i++) {
    const x = a[i] || 0;
    const y = b[i] || 0;
    if (x < y) return true;
    if (x > y) return false;
  }
  return false;
}

function noteExtensionPresence(payload = {}) {
  extensionBridge.presentSignals.push({
    seenAt: Date.now(),
    payload,
  });
  if (extensionBridge.presentSignals.length > EXT_MAX_PRESENT_SIGNALS) {
    extensionBridge.presentSignals.splice(0, extensionBridge.presentSignals.length - EXT_MAX_PRESENT_SIGNALS);
  }
  const extPill = document.getElementById('setup-ext-pill');
  if (extPill) extPill.classList.remove('hidden');
  const versionBanner = document.getElementById('ext-version-banner');
  if (versionBanner) {
    if (payload.version && isOlderVersion(payload.version, EXT_MIN_VERSION)) {
      versionBanner.textContent = `Extension ${payload.version} is outdated. Download ${EXT_MIN_VERSION} from /install and reload it.`;
      versionBanner.classList.remove('hidden');
    } else {
      versionBanner.classList.add('hidden');
    }
  }
  drainWriteBackQueue().catch(() => {});
}

async function drainWriteBackQueue() {
  if (!extensionBridge.presentSignals.length) return;
  const items = syncQueue.peek();
  if (!items.length) return;
  extLog('draining pending write-back queue', { count: items.length });
  for (const item of items) {
    try {
      const res = await requestExtensionSwipe(item.action, item.slug, 3000);
      if (res.lbSynced) {
        syncQueue.remove(item.action, item.slug);
      } else {
        break;
      }
    } catch {
      break;
    }
  }
}

function extensionDiagnostics() {
  return {
    origin: window.location.origin,
    href: window.location.href,
    userAgent: navigator.userAgent,
    presentSignalCount: extensionBridge.presentSignals.length,
    lastPresenceAt: extensionBridge.presentSignals.length
      ? new Date(extensionBridge.presentSignals[extensionBridge.presentSignals.length - 1].seenAt).toISOString()
      : null,
    lastAuthRequestId: extensionBridge.lastAuthRequestId,
    lastAuthError: extensionBridge.lastAuthError,
    lastAuthStartedAt: extensionBridge.lastAuthStartedAt ? new Date(extensionBridge.lastAuthStartedAt).toISOString() : null,
    lastAuthCompletedAt: extensionBridge.lastAuthCompletedAt ? new Date(extensionBridge.lastAuthCompletedAt).toISOString() : null,
  };
}

window.addEventListener('message', (event) => {
  if (event.source !== window || event.origin !== window.location.origin) return;
  const d = event.data;
  if (d?.type === 'SWIPERBOXD_EXT_PRESENT') {
    noteExtensionPresence(d);
    extLog('received extension presence signal', {
      source: d.source || 'unknown',
      emittedAt: d.emittedAt || null,
      href: d.href || null,
    });
  }
});

function requestExtensionSwipe(action, movieSlug, timeoutMs = 20000) {
  return new Promise((resolve) => {
    const requestId = `swipe-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`;
    extensionBridge.swipeAttempts += 1;
    extLog('starting swipe bridge request', {
      requestId,
      action,
      movieSlug,
      timeoutMs,
      attempt: extensionBridge.swipeAttempts,
      diagnostics: extensionDiagnostics(),
    });

    const timer = setTimeout(() => {
      window.removeEventListener('message', handler);
      extLog('swipe bridge timed out', {
        requestId,
        action,
        movieSlug,
        diagnostics: extensionDiagnostics(),
      });
      resolve({
        lbSynced: false,
        error: 'extension timed out — is it installed and signed in to Letterboxd?',
        requestId,
      });
    }, timeoutMs);

    function handler(event) {
      if (event.source !== window) return;
      const d = event.data;
      if (d?.type === 'SWIPERBOXD_EXT_PRESENT') noteExtensionPresence(d);
      if (d?.type === 'SWIPERBOXD_SWIPE_RESULT' && d.movieSlug === movieSlug && d.action === action) {
        if (d.requestId && d.requestId !== requestId) {
          extLog('ignoring swipe result for different request id', {
            expected: requestId,
            actual: d.requestId,
            action,
            movieSlug,
          });
          return;
        }
        clearTimeout(timer);
        window.removeEventListener('message', handler);
        const mapped = d?.lbSynced
          ? null
          : normalizeExtensionBridgeError(d?.error, 'Letterboxd write failed');
        extLog('received swipe bridge response', {
          requestId,
          action,
          movieSlug,
          lbSynced: d.lbSynced,
          error: d.error || null,
          mappedError: mapped,
        });
        resolve({
          lbSynced: d.lbSynced,
          error: mapped?.message || d.error,
          errorCode: mapped?.code || null,
          originalError: mapped?.original || d.error || null,
          requestId: d.requestId || requestId,
        });
      }
    }

    window.addEventListener('message', handler);
    window.postMessage({
      type: 'SWIPERBOXD_SWIPE',
      action,
      movieSlug,
      requestId,
      sentAt: Date.now(),
    }, window.location.origin);
  });
}

function crossSyncStorageKey(username) {
  return `swiperboxd.cross-sync.${String(username || '').toLowerCase()}`;
}

function shouldRunCrossSync(username) {
  if (!username) return false;
  try {
    const key = crossSyncStorageKey(username);
    const last = Number(localStorage.getItem(key) || '0');
    if (!Number.isFinite(last) || last <= 0) return true;
    return (Date.now() - last) >= CROSS_SYNC_COOLDOWN_MS;
  } catch {
    return true;
  }
}

function markCrossSyncSuccess(username) {
  if (!username) return;
  try {
    localStorage.setItem(crossSyncStorageKey(username), String(Date.now()));
  } catch {
    // ignore storage errors; cross-sync can still run again later
  }
}

function setCrossSyncBadge(variant = 'idle', text = 'Sync pending') {
  const badge = $('#cross-sync-badge');
  if (!badge) return;
  // Hidden by product decision — keep state updates internal without showing UI pill.
  badge.style.display = 'none';
  badge.classList.remove('sync-badge-idle', 'sync-badge-running', 'sync-badge-success', 'sync-badge-error');
  badge.classList.add(`sync-badge-${variant}`);
  badge.textContent = text;
}

function requestExtensionCrossSync(timeoutMs = 180000, maxPushPerKind = 300, historyMaxPages = null) {
  return new Promise((resolve) => {
    const requestId = `cross-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`;
    extensionBridge.crossSyncAttempts += 1;
    extLog('starting cross-sync bridge request', {
      requestId,
      timeoutMs,
      maxPushPerKind,
      historyMaxPages,
      attempt: extensionBridge.crossSyncAttempts,
      diagnostics: extensionDiagnostics(),
    });

    const timer = setTimeout(() => {
      window.removeEventListener('message', handler);
      extLog('cross-sync bridge timed out', {
        requestId,
        diagnostics: extensionDiagnostics(),
      });
      resolve({
        ok: false,
        error: 'cross-sync timed out — open extension popup and run Start Sync once, then retry.',
        requestId,
        summary: null,
      });
    }, timeoutMs);

    function handler(event) {
      if (event.source !== window) return;
      const d = event.data;
      if (d?.type === 'SWIPERBOXD_EXT_PRESENT') noteExtensionPresence(d);
      if (d?.type === 'SWIPERBOXD_CROSS_SYNC_RESULT') {
        if (d.requestId && d.requestId !== requestId) {
          extLog('ignoring cross-sync result for different request id', {
            expected: requestId,
            actual: d.requestId,
          });
          return;
        }
        clearTimeout(timer);
        window.removeEventListener('message', handler);
        const mapped = d.ok
          ? null
          : normalizeExtensionBridgeError(d.error, 'cross-sync failed');
        extLog('received cross-sync bridge response', {
          requestId,
          ok: d.ok === true,
          error: d.error || null,
          mappedError: mapped,
        });
        resolve({
          ok: d.ok === true,
          error: mapped?.message || d.error || null,
          errorCode: mapped?.code || null,
          originalError: mapped?.original || d.error || null,
          summary: d.summary || null,
          requestId: d.requestId || requestId,
        });
      }
    }

    window.addEventListener('message', handler);
    window.postMessage({
      type: 'SWIPERBOXD_CROSS_SYNC',
      requestId,
      maxPushPerKind,
      historyMaxPages,
      force: true,
      sentAt: Date.now(),
    }, window.location.origin);
  });
}

// ==================== DOM REFS ====================

const $ = (sel) => document.querySelector(sel);
const $$ = (sel) => document.querySelectorAll(sel);

const setupScreen     = $('#setup-screen');
const discoveryScreen = $('#discovery-screen');
const cardStack       = $('#card-stack');
const loadingSkeleton = $('#loading-skeleton');
const emptyState      = $('#empty-state');
const profileOptions  = $('#profile-options');
const profileDropdown = $('#profile-dropdown');
const currentProfileSpan = $('#current-profile');
const listSearchInput = $('#list-search-input');

// ==================== INIT ====================

document.addEventListener('DOMContentLoaded', () => {
  initAuth();
  initDiscovery();
  checkSavedSession();
});

// ==================== AUTH ====================

function initAuth() {
  $('#public-login-form')?.addEventListener('submit', (e) => {
    e.preventDefault();
    const input = $('#public-username-input');
    if (input) connectPublicUser(input.value);
  });
  $('#import-csv-link-setup')?.addEventListener('click', () => {
    $('#csv-file-input')?.click();
  });
  $('#import-csv-btn-menu')?.addEventListener('click', () => {
    $('#csv-file-input')?.click();
  });
  $('#csv-file-input')?.addEventListener('change', (e) => {
    const file = e.target.files?.[0];
    if (file) handleCsvUpload(file);
    e.target.value = '';
  });

  const dropzone = $('#import-dropzone');
  if (dropzone) {
    const openPicker = () => $('#csv-file-input')?.click();
    dropzone.addEventListener('click', openPicker);
    dropzone.addEventListener('keydown', (e) => {
      if (e.key === 'Enter' || e.key === ' ') {
        e.preventDefault();
        openPicker();
      }
    });
    for (const type of ['dragenter', 'dragover']) {
      dropzone.addEventListener(type, (e) => {
        e.preventDefault();
        dropzone.classList.add('dragover');
      });
    }
    for (const type of ['dragleave', 'dragend']) {
      dropzone.addEventListener(type, () => dropzone.classList.remove('dragover'));
    }
    dropzone.addEventListener('drop', (e) => {
      e.preventDefault();
      dropzone.classList.remove('dragover');
      const file = e.dataTransfer?.files?.[0];
      if (file) handleCsvUpload(file);
    });
  }
  $('#setup-connect-btn')?.addEventListener('click', connectViaExtension);
  $('#logout-btn')?.addEventListener('click', () => {
    accountVersion++;
    catalogueReads.cancel();
    deckReads.cancel();
    state.username = null;
    state.encryptedSession = null;
    try {
      localStorage.removeItem('swiperboxd.username');
      localStorage.removeItem('swiperboxd.token');
    } catch {}
    state.hasSynced = false;
    state.syncStatusKnown = false;
    state.deck = [];
    discoveryScreen.classList.remove('active');
    setupScreen.classList.add('active');
  });
}

function requestExtensionAuth(timeoutMs = 10000) {
  return new Promise((resolve) => {
    const requestId = `auth-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`;
    extensionBridge.authAttempts += 1;
    extensionBridge.lastAuthRequestId = requestId;
    extensionBridge.lastAuthStartedAt = Date.now();
    extensionBridge.lastAuthCompletedAt = null;
    extensionBridge.lastAuthError = null;

    extLog('starting auth bridge request', {
      requestId,
      timeoutMs,
      attempt: extensionBridge.authAttempts,
      diagnostics: extensionDiagnostics(),
    });

    const timer = setTimeout(() => {
      window.removeEventListener('message', handler);
      extensionBridge.lastAuthCompletedAt = Date.now();
      const diag = extensionDiagnostics();
      const noPresenceSignal = diag.presentSignalCount === 0;
      const error = noPresenceSignal
        ? `Extension bridge timed out on ${window.location.origin}. The extension content script did not respond on this page. Check extension Site access for this URL, reload the page, then click Connect again.`
        : 'Extension responded earlier but auth did not return in time — open extension popup, click Connect, then retry.';
      extensionBridge.lastAuthError = error;
      extLog('auth bridge timed out', { requestId, diagnostics: diag });
      resolve({ ok: false, error, requestId, diagnostics: diag });
    }, timeoutMs);

    function handler(event) {
      if (event.source !== window) return;
      const d = event.data;
      if (d?.type === 'SWIPERBOXD_EXT_PRESENT') noteExtensionPresence(d);
      if (d?.type === 'SWIPERBOXD_AUTH_RESULT') {
        if (d.requestId && d.requestId !== requestId) {
          extLog('ignoring auth result for different request id', {
            expected: requestId,
            actual: d.requestId,
          });
          return;
        }
        clearTimeout(timer);
        window.removeEventListener('message', handler);
        extensionBridge.lastAuthCompletedAt = Date.now();
        const mapped = d.ok
          ? null
          : normalizeExtensionBridgeError(d.error, 'unknown auth bridge error');
        extensionBridge.lastAuthError = d.ok ? null : mapped?.message;
        extLog('received auth bridge response', {
          requestId,
          ok: d.ok,
          username: d.username || null,
          error: d.error || null,
          mappedError: mapped,
        });
        if (d.ok) {
          resolve(d.requestId ? d : { ...d, requestId });
        } else {
          resolve({
            ...d,
            requestId: d.requestId || requestId,
            error: mapped?.message || 'unknown auth bridge error',
            errorCode: mapped?.code || 'bridge_error',
            originalError: mapped?.original || d.error || null,
          });
        }
      }
    }

    window.addEventListener('message', handler);
    window.postMessage({
      type: 'SWIPERBOXD_GET_AUTH',
      requestId,
      sentAt: Date.now(),
    }, window.location.origin);
  });
}

async function connectViaExtension() {
  const btn = $('#setup-connect-btn');
  const errDiv = $('#setup-error');
  btn.disabled = true;
  btn.textContent = 'Connecting…';
  errDiv.classList.add('hidden');

  const result = await requestExtensionAuth();
  btn.disabled = false;
  btn.textContent = 'Connect via Extension';

  if (!result.ok) {
    extLog('connectViaExtension failed', {
      requestId: result.requestId || null,
      error: result.error,
      diagnostics: result.diagnostics || extensionDiagnostics(),
    });
    errDiv.textContent = `${result.error} (see DevTools console logs tagged ${EXT_LOG_PREFIX})`;
    errDiv.classList.remove('hidden');
    return;
  }

  extLog('connectViaExtension succeeded', {
    requestId: result.requestId || null,
    username: result.username,
  });

  state.username = result.username;
  state.encryptedSession = result.sessionToken;
  state.displayUsername = result.username;
  try {
    localStorage.setItem('swiperboxd.username', state.username);
    localStorage.setItem('swiperboxd.token', state.encryptedSession);
  } catch {}
  showDiscovery();
  await mergeGuestSession();
}

async function connectPublicUser(rawUsername) {
  const username = String(rawUsername || '').trim().replace(/^@/, '');
  if (!username) return;
  const errDiv = $('#setup-error');
  const btn = $('#public-connect-btn');
  if (errDiv) errDiv.classList.add('hidden');
  if (btn) {
    btn.disabled = true;
    btn.textContent = 'Starting…';
  }

  try {
    const res = await api('/auth/guest-session', { method: 'POST' });
    state.username = res.username;
    state.encryptedSession = res.encrypted_session_cookie;
    state.displayUsername = username;
    try {
      localStorage.setItem('swiperboxd.username', state.username);
      localStorage.setItem('swiperboxd.token', state.encryptedSession);
      localStorage.setItem('swiperboxd.guest', JSON.stringify({
        id: res.username,
        token: res.encrypted_session_cookie,
        source: username,
      }));
    } catch {}
    showDiscovery();
    triggerPublicSync(state.username, state.encryptedSession, username);
  } catch (err) {
    if (errDiv) {
      errDiv.textContent = err.message || 'Could not start session. Please try again.';
      errDiv.classList.remove('hidden');
    }
  } finally {
    if (btn) {
      btn.disabled = false;
      btn.textContent = 'Start Swiping →';
    }
  }
}

async function triggerPublicSync(username, token, sourceUsername) {
  try {
    const res = await api('/ingest/public-sync', {
      method: 'POST',
      sessionToken: token,
      body: { user_id: username, source_username: sourceUsername || null }
    });
    if ((res?.diary_added || 0) > 0 || (res?.watchlist_added || 0) > 0) {
      showToast(`Synced ${res.diary_added || 0} diary & ${res.watchlist_added || 0} watchlist films from Letterboxd`);
      state.hasSynced = true;
      state.syncStatusKnown = true;
    }
  } catch (err) {
    extLog('public sync notice', { error: err?.message });
  }
}

async function mergeGuestSession() {
  let guest;
  try {
    guest = JSON.parse(localStorage.getItem('swiperboxd.guest') || 'null');
  } catch {
    return;
  }
  if (!guest?.id || !guest?.token || !state.encryptedSession) return;
  try {
    const res = await api('/auth/merge-guest', {
      method: 'POST',
      sessionToken: state.encryptedSession,
      body: { guest_id: guest.id, guest_token: guest.token },
    });
    localStorage.removeItem('swiperboxd.guest');
    const merged = Number(res.watchlist || 0) + Number(res.diary || 0);
    if (merged) showToast(`Imported ${merged} guest films into your account`);
    deckReads.cancel();
    await loadDeck();
  } catch (err) {
    extLog('guest merge notice', { error: err?.message });
  }
}

async function handleCsvUpload(file) {
  if (!file) return;
  if (!state.username || !state.encryptedSession) {
    showToast('Please start a session first.');
    return;
  }
  showToast(`Parsing ${file.name}…`);
  try {
    const lowerName = file.name.toLowerCase();
    const imports = [];
    if (lowerName.endsWith('.zip')) {
      const entries = await parseLetterboxdZip(await file.arrayBuffer());
      for (const entry of entries) {
        const name = entry.name.toLowerCase();
        const table = name.includes('watchlist') ? 'watchlist' : name.includes('diary') ? 'diary' : null;
        if (!table) continue;
        const slugs = parseLetterboxdCsv(entry.text);
        if (slugs.length) imports.push({ table, slugs });
      }
      if (!imports.length) {
        showToast('No film slugs found in ZIP. Make sure it is a Letterboxd export.');
        return;
      }
    } else {
      const slugs = parseLetterboxdCsv(await file.text());
      if (!slugs.length) {
        showToast('No film slugs found in CSV. Make sure it is a Letterboxd export.');
        return;
      }
      imports.push({ table: lowerName.includes('watchlist') ? 'watchlist' : 'diary', slugs });
    }

    const chunkSize = 500;
    const counts = { watchlist: 0, diary: 0 };
    for (const { table, slugs } of imports) {
      for (let i = 0; i < slugs.length; i += chunkSize) {
        const chunk = slugs.slice(i, i + chunkSize);
        await api(`/api/extension/batch/${table}`, {
          method: 'POST',
          sessionToken: state.encryptedSession,
          body: {
            user_id: state.username,
            slugs: chunk,
            page: Math.floor(i / chunkSize) + 1,
            total_pages: Math.ceil(slugs.length / chunkSize)
          }
        });
      }
      counts[table] += slugs.length;
    }
    const summary = [
      counts.watchlist ? `${counts.watchlist} watchlist` : null,
      counts.diary ? `${counts.diary} diary` : null,
    ].filter(Boolean).join(' / ');
    showToast(`Imported ${summary} from ${file.name}!`);
    state.hasSynced = true;
    state.syncStatusKnown = true;
    if (state.selectedListId) {
      loadDeck(state.selectedListId, state.selectedListTitle);
    }
  } catch (err) {
    console.error('[csv-upload]', err);
    showToast(`Import error: ${err.message || 'Check file format'}`);
  }
}

function checkSavedSession() {
  const version = accountVersion;
  try {
    const savedUser = localStorage.getItem('swiperboxd.username');
    const savedToken = localStorage.getItem('swiperboxd.token');
    if (savedUser && savedToken && version === accountVersion && !state.username) {
      state.username = savedUser;
      state.encryptedSession = savedToken;
      try {
        const guest = JSON.parse(localStorage.getItem('swiperboxd.guest') || 'null');
        if (guest?.id === savedUser) state.displayUsername = guest.source || null;
      } catch {}
      showDiscovery();
      return;
    }
  } catch {}

  // Try silent auto-connect on load — succeeds if extension is installed and connected
  requestExtensionAuth(2000).then((result) => {
    extLog('silent auth attempt completed', {
      ok: result.ok,
      requestId: result.requestId || null,
      error: result.error || null,
    });
    if (result.ok && version === accountVersion && !state.username) {
      state.username = result.username;
      state.encryptedSession = result.sessionToken;
      state.displayUsername = result.username;
      try {
        localStorage.setItem('swiperboxd.username', state.username);
        localStorage.setItem('swiperboxd.token', state.encryptedSession);
      } catch {}
      showDiscovery();
      mergeGuestSession();
    }
  });
}

async function maybeRunInitialCrossSync() {
  const username = state.username;
  const version = accountVersion;
  if (!username || username === '_guest_' || !state.syncStatusKnown) return;
  if (crossSyncAttemptedUsers.has(username)) return;
  
  // Only honor the cooldown if the backend actually confirms we have data.
  // Otherwise, the user is stuck if a previous attempt failed mid-way and set the local storage flag.
  if (shouldRunCrossSync(username) === false && state.hasSynced) {
    setCrossSyncBadge('success', 'Synced');
    return;
  }

  crossSyncAttemptedUsers.add(username);
  setCrossSyncBadge('running', 'Syncing…');
  showToast('Syncing Letterboxd ↔ Supabase (this may take a minute)…');

  let lastError = null;
  for (let attempt = 1; attempt <= 2; attempt++) {
    // Increase timeout to 5 minutes (300,000ms) for large histories
    if (version !== accountVersion) return;
    const result = await requestExtensionCrossSync(300000, 300, 15);
    if (version !== accountVersion) return;
    if (result.ok) {
      markCrossSyncSuccess(username);
      const summary = result.summary || {};
      const pulled = Number(summary.watchlistPulled || 0) + Number(summary.diaryPulled || 0);
      const pushed = Number(summary.watchlistPushed || 0) + Number(summary.diaryPushed || 0);
      setCrossSyncBadge('success', `Synced • +${pulled}/${pushed}`);
      showToast(`Cross-sync complete • pulled ${pulled}, pushed ${pushed}`);
      // Re-read status as well: a first sync can now enable saving.
      deckReads.cancel();
      catalogueReads.cancel();
      await loadLists();
      return;
    }
    lastError = result.error;
    extLog(`initial cross-sync attempt ${attempt}/2 failed`, {
      username,
      requestId: result.requestId || null,
      error: result.error || null,
    });
    if (attempt < 2) {
      showToast('Sync failed, retrying…');
      await new Promise(r => setTimeout(r, 2000 * attempt));
    }
  }

  setCrossSyncBadge('error', 'Sync failed');
  extLog('initial cross-sync FAILED after retries', {
    username,
    error: lastError,
  });
  showToast(lastError || 'Cross-sync failed — check extension popup');
}

function applyWriteAccess() {
  const hint = $('#browse-mode-hint');
  const watchlistBtn = $('#btn-watchlist');
  const logBtn = $('#btn-log');
  const syncReason = 'Sync your Letterboxd data via the extension first to enable saving';
  const writeEnabled = state.hasSynced && state.syncStatusKnown;

  watchlistBtn.disabled = !writeEnabled;
  logBtn.disabled = !writeEnabled;
  if (!writeEnabled) {
    watchlistBtn.title = syncReason;
    logBtn.title = syncReason;
    if (hint) {
      hint.textContent = state.syncStatusKnown
        ? 'Sync extension to enable saving'
        : state.syncStatusKnown === null ? 'Checking sync status…' : 'Could not check sync status. ';
      if (state.syncStatusKnown === false) {
        const retry = document.createElement('button');
        retry.id = 'status-retry-btn';
        retry.className = 'btn-secondary';
        retry.style.pointerEvents = 'auto';
        retry.textContent = 'Retry';
        retry.addEventListener('click', () => loadLists());
        hint.appendChild(retry);
      }
      hint.classList.remove('hidden');
    }
  } else {
    watchlistBtn.title = 'Watchlist  [→]';
    logBtn.title = 'Watched  [↑]';
    if (hint) hint.classList.add('hidden');
  }
}

function showDiscovery() {
  accountVersion++;
  catalogueReads.cancel();
  deckReads.cancel();
  Object.assign(state, { hasSynced: false, syncStatusKnown: null, deck: [],
    currentIndex: 0, lists: [], selectedListId: null,
    selectedListTitle: 'Choose a List', listSearchQuery: '' });
  if (listSearchInput) listSearchInput.value = '';
  cardStack.classList.add('hidden');
  applyWriteAccess();
  setupScreen.classList.remove('active');
  discoveryScreen.classList.add('active');
  setCrossSyncBadge('idle', 'Sync pending');
  loadLists();
}

// ==================== DISCOVERY ====================

function initDiscovery() {
  $('#profile-btn')?.addEventListener('click', () => {
    profileDropdown.classList.toggle('hidden');
  });

  document.addEventListener('click', (e) => {
    if (!e.target.closest('#profile-btn') && !e.target.closest('#profile-dropdown')) {
      profileDropdown.classList.add('hidden');
    }
  });

  listSearchInput?.addEventListener('input', (e) => {
    state.listSearchQuery = e.target.value.trim();
    renderLists();
  });

  $('#refresh-btn')?.addEventListener('click', () => loadDeck());

  // Action buttons
  $('#btn-dismiss')?.addEventListener('click', () => executeSwipe('dismiss'));
  $('#btn-watchlist')?.addEventListener('click', () => executeSwipe('watchlist'));
  $('#btn-log')?.addEventListener('click', () => executeSwipe('log'));
  $('#btn-flip')?.addEventListener('click', toggleInfoPill);

  // Info pill: dismiss on click outside
  $('#info-pill-overlay')?.addEventListener('click', (e) => {
    if (!e.target.closest('#info-pill')) hideInfoPill();
  });

  // Keyboard shortcuts
  document.addEventListener('keydown', (e) => {
    if (!discoveryScreen.classList.contains('active')) return;
    if (e.target.closest('input, textarea, select, button, a, [contenteditable]')) return;
    if (e.key === 'Escape') { hideInfoPill(); return; }
    if (state.deck.length === 0 || state.currentIndex >= state.deck.length) return;
    switch (e.key) {
      case 'ArrowLeft':  case 'a': executeSwipe('dismiss');   break;
      case 'ArrowRight': case 'd': executeSwipe('watchlist'); break;
      case 'ArrowUp':    case 'w': executeSwipe('log');       break;
      case ' ': e.preventDefault(); toggleInfoPill(); break;
    }
  });
}

// ==================== LISTS ====================

function loadLists() {
  const username = state.username;
  if (!username) return Promise.resolve();
  const sessionToken = state.encryptedSession;
  return catalogueReads.run(accountVersion, async ({ signal, current }) => {
    const options = { signal, sessionToken };
    try {
      const res = await api('/lists/catalog', options);
      if (!current()) return;
      state.lists = res.results || [];
      if (!state.lists.some(item => item.list_id === state.selectedListId)) {
        const pick = state.lists[0];
        state.selectedListId = pick?.list_id || null;
        state.selectedListTitle = pick?.title || 'Choose a List';
      }
      renderLists();
    } catch (err) {
      if (!current()) return;
      loadingSkeleton.classList.add('hidden');
      setEmptyState('⚠️', 'Error loading lists', err.message || 'Check your connection.', loadLists);
      return;
    }

    if (username !== '_guest_') {
      try {
        const status = await api(`/users/${encodeURIComponent(username)}/sync-status`, options);
        if (!current()) return;
        state.hasSynced = status.has_synced === true;
        state.syncStatusKnown = true;
      } catch {
        if (!current()) return;
        state.syncStatusKnown = false;
        setCrossSyncBadge('error', 'Sync status unavailable');
      }
    } else {
      state.hasSynced = false;
      state.syncStatusKnown = true;
    }
    applyWriteAccess();
    // Unknown status must never be treated as an empty account requiring sync.
    if (state.syncStatusKnown) void maybeRunInitialCrossSync();
    if (state.selectedListId) {
      await loadDeck();
    } else {
      deckReads.cancel();
      state.deck = [];
      cardStack.classList.add('hidden');
      loadingSkeleton.classList.add('hidden');
      setEmptyState('📋', 'No lists available',
        'Use the Chrome extension to sync Letterboxd lists into Swiperboxd.', loadLists);
    }
  });
}

function renderLists() {
  const query = state.listSearchQuery.toLowerCase();
  const matches = state.lists.filter(item =>
    String(item.title || '').toLowerCase().includes(query) ||
    String(item.description || '').toLowerCase().includes(query));
  profileOptions.innerHTML = matches.map(item => `
    <div class="profile-option ${item.list_id === state.selectedListId ? 'active' : ''} ${!item.is_ready ? 'greyed-out' : ''}"
         data-list-id="${esc(item.list_id)}"
         title="${!item.is_ready ? 'Syncing in background...' : ''}">
      <div class="list-option-title">${esc(item.title)}</div>
      <div class="list-option-meta">${esc(item.owner_name)} · ${esc(item.film_count)} films</div>
    </div>
  `).join('') || '<p>No matching lists</p>';

  profileOptions.querySelectorAll('.profile-option').forEach(opt => {
    opt.addEventListener('click', () => {
      if (state.isSyncing) return;
      const selected = state.lists.find(item => item.list_id === opt.dataset.listId);
      if (selected && !selected.is_ready) return; // Prevent clicking unready lists
      state.selectedListId = opt.dataset.listId;
      state.selectedListTitle = selected?.title || 'Choose a List';
      currentProfileSpan.textContent = state.selectedListTitle;
      profileDropdown.classList.add('hidden');
      $$('.profile-option').forEach(p => p.classList.remove('active'));
      opt.classList.add('active');
      loadDeck();
    });
  });

  currentProfileSpan.textContent = state.selectedListTitle;
}

// ==================== DECK ====================

function loadDeck() {
  if (!state.username || !state.selectedListId || state.isSyncing) return Promise.resolve();
  const username = state.username;
  const listId = state.selectedListId;
  const listTitle = state.selectedListTitle;
  const hasSynced = state.hasSynced && state.syncStatusKnown;
  const sessionToken = state.encryptedSession;
  const key = JSON.stringify([accountVersion, listId, hasSynced]);
  return deckReads.run(key, async ({ signal, current }) => {
    if (!current()) return;
    hideInfoPill();
    cardStack.classList.add('hidden');
    emptyState.classList.add('hidden');
    loadingSkeleton.classList.remove('hidden');
    // Old cards must not remain actionable while the next list is loading.
    state.deck = [];
    state.currentIndex = 0;
    const options = { signal, sessionToken };
    const deckPath = `/lists/${encodeURIComponent(listId)}/deck?user_id=${encodeURIComponent(username)}`;
    const visible = res => (res.results || []).filter(m => !suppression.isSuppressed(m.slug));
    try {
      const res = await api(deckPath, options);
      if (!current()) return;
      let filtered = visible(res);
      let browseOnly = false;
      if (!filtered.length && hasSynced) {
        const includeSeen = await api(`${deckPath}&include_seen=true`, options);
        if (!current()) return;
        filtered = visible(includeSeen);
        browseOnly = filtered.length > 0;
      }
      if (!filtered.length && hasSynced) {
        const discovery = await api(`/discovery/deck?user_id=${encodeURIComponent(username)}&profile=gold-standard`, options);
        if (!current()) return;
        filtered = visible(discovery);
        browseOnly = filtered.length > 0;
      }
      state.deck = filtered;
      state.browseOnlyMode = browseOnly;
      applyWriteAccess();
      loadingSkeleton.classList.add('hidden');
      if (filtered.length) {
        renderDeck();
        if (browseOnly) showToast('Showing browse-only fallback from your catalog');
      } else {
        setEmptyState('🎬', hasSynced ? 'No movies left in this list' : 'No movies to show',
          hasSynced ? `"${listTitle}" has no unseen movies for your account right now. Try another list, or run Start Sync to pull in more data.`
            : 'Open the Chrome extension popup and click Start Sync to load your Letterboxd data into Swiperboxd.');
      }
    } catch (err) {
      if (!current()) return;
      loadingSkeleton.classList.add('hidden');
      setEmptyState('⚠️', 'Failed to load deck', err.message);
    }
  });
}

function setEmptyState(icon, title, body, retry = loadDeck) {
  emptyState.innerHTML = `
    <span class="empty-icon">${icon}</span>
    <h2>${esc(title)}</h2>
    <p>${esc(body)}</p>
    <button id="empty-retry-btn" class="btn-secondary" style="margin-top:0.5rem">Retry</button>
  `;
  emptyState.querySelector('#empty-retry-btn')?.addEventListener('click', retry);
  emptyState.classList.remove('hidden');
}

function renderDeck() {
  cardStack.classList.remove('hidden');
  cardStack.innerHTML = '';
  emptyState.classList.add('hidden');
  if (state.currentIndex < state.deck.length) {
    cardStack.appendChild(createCard(state.deck[state.currentIndex]));
  }
}

// Keep extension alive while the tab is open
setInterval(() => {
  if (state.username && state.username !== '_guest_') {
    window.postMessage({ type: 'SWIPERBOXD_PING', payload: {} }, window.location.origin);
  }
}, 20000);

function createCard(movie) {
  const card = document.createElement('div');
  card.className = 'movie-card';
  card.dataset.slug = movie.slug;
  card.tabIndex = 0;
  card.setAttribute('role', 'button');
  card.setAttribute('aria-label', `Details for ${movie.title || 'movie'}`);
  card.addEventListener('click', toggleInfoPill);
  card.addEventListener('keydown', (e) => {
    if (e.key === 'Enter') {
      e.preventDefault();
      toggleInfoPill();
    }
  });

  const poster = buildPosterVariants(movie.poster_url);
  const posterDisplay = poster.display || movie.poster_url || '';
  const frame = document.createElement('div');
  frame.className = 'card-frame';

  const img = document.createElement('img');
  img.className = 'card-poster';
  img.src = posterDisplay;
  img.alt = movie.title || '';
  if (poster.srcset) {
    img.srcset = poster.srcset;
    img.sizes = '100vw';
  }

  const overlay = document.createElement('div');
  overlay.className = 'card-overlay';

  const title = document.createElement('h2');
  title.className = 'card-title';
  title.textContent = movie.title || '';
  if (movie.year) {
    const year = document.createElement('span');
    year.style.fontWeight = '400';
    year.style.opacity = '0.7';
    year.textContent = ` (${String(movie.year)})`;
    title.appendChild(year);
  }

  const meta = document.createElement('p');
  meta.className = 'card-meta';
  const metaParts = [`★ ${String(movie.rating ?? '')}`];
  if (movie.director) metaParts.push(movie.director);
  meta.textContent = metaParts.join(' · ');

  const hint = document.createElement('span');
  hint.className = 'card-info-hint';
  hint.textContent = 'ℹ Details';

  overlay.appendChild(title);
  overlay.appendChild(meta);
  frame.appendChild(img);
  frame.appendChild(overlay);
  frame.appendChild(hint);
  card.appendChild(frame);

  return card;
}

// ==================== INFO PILL ====================

function toggleInfoPill() {
  const overlay = $('#info-pill-overlay');
  if (overlay.classList.contains('hidden')) showInfoPill();
  else hideInfoPill();
}

function showInfoPill() {
  if (state.deck.length === 0 || state.currentIndex >= state.deck.length) return;
  const movie = state.deck[state.currentIndex];

  $('#pill-title').textContent = movie.title + (movie.year ? ` (${movie.year})` : '');

  const meta = [];
  if (movie.rating) meta.push(`★ ${movie.rating}`);
  if (movie.director) meta.push(movie.director);
  $('#pill-meta').textContent = meta.join(' · ');

  $('#pill-genres').innerHTML = (movie.genres || []).slice(0, 5)
    .map(g => `<span class="genre-tag">${esc(g)}</span>`).join('');

  $('#pill-synopsis').textContent = movie.synopsis || 'No synopsis available.';

  const enrichBtn = $('#pill-enrich');
  if (enrichBtn) {
    if (movie.synopsis) {
      enrichBtn.classList.add('hidden');
      enrichBtn.onclick = null;
    } else {
      enrichBtn.classList.remove('hidden');
      enrichBtn.disabled = false;
      enrichBtn.textContent = 'Fetch synopsis';
      enrichBtn.onclick = () => enrichCurrentMovie(movie.slug);
    }
  }

  $('#pill-cast').textContent = movie.cast?.length
    ? 'Cast: ' + movie.cast.slice(0, 5).join(', ')
    : '';

  $('#info-pill-overlay').classList.remove('hidden');
}

function hideInfoPill() {
  $('#info-pill-overlay').classList.add('hidden');
}

async function enrichCurrentMovie(slug) {
  const btn = $('#pill-enrich');
  if (btn) {
    btn.disabled = true;
    btn.textContent = 'Fetching…';
  }
  try {
    const res = await api(`/movies/${encodeURIComponent(slug)}/enrich`, { method: 'POST' });
    if (res?.movie) {
      const index = state.deck.findIndex((movie) => movie.slug === slug);
      if (index >= 0) state.deck[index] = { ...state.deck[index], ...res.movie };
      showInfoPill();
    }
  } catch (err) {
    showToast(err.message || 'Could not fetch details');
  } finally {
    if (btn) {
      btn.disabled = false;
      btn.textContent = 'Fetch synopsis';
    }
  }
}

// ==================== SWIPE ====================

function reportWriteback(action, slug, status, error) {
  if (!state.username || !state.encryptedSession) return;
  api('/actions/writeback', {
    method: 'POST',
    sessionToken: state.encryptedSession,
    body: {
      user_id: state.username,
      movie_slug: slug,
      action,
      status,
      error: error || null,
    },
  }).catch(() => {});
}

async function executeSwipe(action) {
  if (state.isSyncing || state.deck.length === 0 || state.currentIndex >= state.deck.length) return;

  hideInfoPill();
  state.isSyncing = true;

  const topCard = cardStack.querySelector('.movie-card');
  const movie   = state.deck[state.currentIndex];

  topCard.classList.add(
    action === 'watchlist' ? 'swiping-right' :
    action === 'dismiss'   ? 'swiping-left'  : 'swiping-up'
  );

  let advanceCard = true;
  try {
    if (action === 'dismiss') {
      suppression.dismiss(movie.slug);
      await api('/actions/swipe', {
        method: 'POST',
        body: { user_id: state.username, movie_slug: movie.slug, action },
      });
    } else {
      try {
        await api('/actions/swipe', {
          method: 'POST',
          body: { user_id: state.username, movie_slug: movie.slug, action },
        });
      } catch (err) {
        if (err.status === 409) {
          const code = err.code || err.data?.code;
          showToast(
            code === 'already_in_watchlist' ? 'Already in your watchlist' :
            code === 'already_in_diary'     ? 'Already in your diary'     : 'Already saved'
          );
        } else {
          console.error('[swipe] backend write failed:', err.message);
        }
      }

      if (extensionBridge.presentSignals.length) {
        requestExtensionSwipe(action, movie.slug, 3000).then((result) => {
          const synced = Boolean(result?.lbSynced);
          reportWriteback(action, movie.slug, synced ? 'synced' : 'queued', synced ? null : result?.error);
          if (!synced) {
            syncQueue.enqueue({ action, slug: movie.slug });
            showToast('Saved locally — queued for Letterboxd sync');
          }
        }).catch((err) => {
          reportWriteback(action, movie.slug, 'failed', err?.message);
          syncQueue.enqueue({ action, slug: movie.slug });
        });
      } else {
        syncQueue.enqueue({ action, slug: movie.slug });
        reportWriteback(action, movie.slug, 'queued');
        showToast(`Saved to ${action === 'watchlist' ? 'Watchlist' : 'Watched'} (queued for sync)`);
      }
    }
  } catch (err) {
    console.error('[swipe] failed:', err.message);
  }

  try {
    if (advanceCard) {
      state.currentIndex++;
      await delay(400);
      topCard.remove();

      if (state.currentIndex >= state.deck.length) {
        setEmptyState('🎬', "You've seen everything", 'Try another list, or sync more via the Chrome extension.');
      } else {
        renderDeck();
      }
    }
  } finally {
    state.isSyncing = false;
  }
}

// ==================== API ====================

async function api(path, options = {}) {
  const headers = { 'Content-Type': 'application/json' };
  const sessionToken = options.sessionToken ?? state.encryptedSession;
  if (sessionToken) headers['X-Session-Token'] = sessionToken;
  const method = options.method || 'GET';
  const controller = new AbortController();
  const cancel = () => controller.abort();
  if (options.signal?.aborted) cancel();
  else options.signal?.addEventListener('abort', cancel, { once: true });
  // Reads have a manual retry path. Writes retain their existing lifecycle.
  let timedOut = false;
  const timer = method === 'GET' ? setTimeout(() => {
    timedOut = true;
    controller.abort();
  }, 15000) : null;
  try {
    const res = await fetch(path, {
      method, headers, signal: controller.signal,
      ...(options.body ? { body: JSON.stringify(options.body) } : {}),
    });
    if (!res.ok) {
      const data = await res.json().catch(() => ({}));
      const detail = data?.detail;
      const msg = (typeof detail === 'string' ? detail : detail?.reason || detail?.code) || `HTTP ${res.status}`;
      const err = new Error(msg);
      err.status = res.status;
      err.code = typeof detail === 'object' ? detail?.code : (data?.code || null);
      err.data = data;
      throw err;
    }
    return await res.json();
  } catch (err) {
    if (timedOut) throw new Error('Request timed out. Please retry.', { cause: err });
    throw err;
  } finally {
    clearTimeout(timer);
    options.signal?.removeEventListener('abort', cancel);
  }
}

// ==================== UTILS ====================

function showToast(message, durationMs = 2200) {
  let el = document.getElementById('toast');
  if (!el) {
    el = document.createElement('div');
    el.id = 'toast';
    el.className = 'toast hidden';
    document.body.appendChild(el);
  }
  el.textContent = message;
  el.classList.remove('hidden');
  clearTimeout(el._toastTimer);
  el._toastTimer = setTimeout(() => el.classList.add('hidden'), durationMs);
}

function delay(ms) {
  return new Promise(resolve => setTimeout(resolve, ms));
}
