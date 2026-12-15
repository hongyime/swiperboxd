// bg-sync.js — Sync orchestration: full, cross, list and metadata runs.
/* exported ensureConfig, fetchSupabaseUserHistory, runCrossSync, runListScrape, runMetadataScrape, runSync */
async function ensureConfig() {
  let cfg = await getConfig();
  if (!cfg.username || !cfg.sessionToken) {
    log("No credentials — auto-registering via Letterboxd cookie…");
    const reg = await registerExtension({ apiBase: cfg.apiBase });
    cfg = await getConfig();
    log(`Registered as ${reg.username}`);
  }
  return cfg;
}

async function runSync(opts = {}) {
  if (syncState.running) return { ok: false, error: "already running" };
  syncState.running = true; // Set lock synchronously to prevent race conditions

  const stored = await chrome.storage.local.get([
    "syncHistory",
    "syncWatchlist",
    "syncDiary",
    "discoverLists",
    "fillLists",
    "discoverPages",
    "fillMaxLists",
    "fillListPages",
  ]);
  const settings = {
    syncWatchlist: opts.syncWatchlist ?? (stored.syncWatchlist ?? true),
    syncDiary: opts.syncDiary ?? (stored.syncDiary ?? true),
    discoverLists: opts.discoverLists ?? (stored.discoverLists ?? true),
    fillLists: opts.fillLists ?? (stored.fillLists ?? true),
    discoverPages: opts.discoverPages ?? stored.discoverPages ?? DEFAULT_DISCOVER_PAGES,
    fillMaxLists: opts.fillMaxLists ?? stored.fillMaxLists ?? DEFAULT_FILL_MAX_LISTS,
    fillListPages: opts.fillListPages ?? stored.fillListPages ?? DEFAULT_FILL_LIST_PAGES,
  };
  const resumeFromCheckpoint = !!opts.resumeFromCheckpoint;
  let checkpoint = null;
  if (resumeFromCheckpoint) {
    const checkpointData = await chrome.storage.local.get(SYNC_CHECKPOINT_KEY);
    checkpoint = checkpointData[SYNC_CHECKPOINT_KEY] || null;
    if (checkpoint?.mode === "full" && checkpoint?.settings) {
      Object.assign(settings, checkpoint.settings);
    }
  }

  resetState("starting", "sync starting");
  if (checkpoint?.phase && checkpoint?.nextPage) {
    const p = Math.max(1, Number(checkpoint.nextPage) || 1);
    log(`Resuming interrupted sync from ${checkpoint.phase} page ${p}`);
  }
  broadcast();

  // Persist a "running" marker so we can detect if the SW is killed mid-sync
  await chrome.storage.local.set({ [SYNC_RUNNING_KEY]: true });

  const summary = { watchlist: 0, diary: 0, discovered: 0, filled: 0, stopped: false };

  try {
    const cfg = await ensureConfig();

    if ((settings.syncWatchlist || settings.syncDiary) && !syncState.stopRequested) {
      const history = await scrapeUserHistory(cfg, {
        ...settings,
        resumePhase: checkpoint?.phase || null,
        resumePage: checkpoint?.nextPage || 1,
        resumeTotalPages: checkpoint?.totalPages || null,
      });
      summary.watchlist = history.watchlist;
      summary.diary = history.diary;
      if (history.stopped) summary.stopped = true;
    }

    if (settings.discoverLists && !syncState.stopRequested) {
      const d = await discoverPublicLists(cfg, { maxPages: settings.discoverPages });
      summary.discovered = d.discovered;
    }

    if (settings.fillLists && !syncState.stopRequested) {
      const f = await fillUnderscrapedLists(cfg, {
        maxLists: settings.fillMaxLists,
        maxListPages: settings.fillListPages,
      });
      summary.filled = f.filled;
    }

    if (summary.stopped || syncState.stopRequested) {
      syncState.phase = "idle";
      syncState.percent = 0;
      await reportStatus(cfg, "idle", { message: "stopped by user" });
    } else {
      syncState.phase = "complete";
      syncState.percent = 100;
      await chrome.storage.local.set({ lastSync: Date.now() });
      await reportStatus(cfg, "complete", { slugs_found: summary.watchlist + summary.diary });
      await clearSyncCheckpoint();
    }
    log(
      `Sync done — watchlist=${summary.watchlist} diary=${summary.diary} ` +
      `discovered=${summary.discovered} filled=${summary.filled}`,
    );
    return { ok: true, ...summary };
  } catch (e) {
    syncState.phase = "error";
    syncState.percent = -1;
    log(`FATAL: ${e.message}`);
    return { ok: false, error: e.message };
  } finally {
    syncState.running = false;
    broadcast();
    chrome.storage.local.set({ [SYNC_RUNNING_KEY]: false }).catch(() => {});
  }
}

async function fetchSupabaseUserHistory(cfg, userId) {
  if (!userId) throw new Error("missing userId for user-history lookup");
  const url = `${cfg.apiBase || DEFAULT_API_BASE}/api/extension/user-history?user_id=${encodeURIComponent(userId)}&include_watchlist=true&include_diary=true&limit=10000`;
  const res = await fetchWithRetry(url, {
    method: "GET",
    headers: cfg.sessionToken ? { "X-Session-Token": cfg.sessionToken } : {},
  });
  if (!res.ok) {
    const txt = await res.text().catch(() => "");
    throw new Error(`user-history ${res.status}: ${txt.slice(0, 240)}`);
  }
  const payload = await res.json().catch(() => ({}));
  return {
    watchlist_slugs: Array.isArray(payload.watchlist_slugs) ? payload.watchlist_slugs : [],
    diary_slugs: Array.isArray(payload.diary_slugs) ? payload.diary_slugs : [],
  };
}

async function runCrossSync(opts = {}) {
  // Force reset if requested (e.g. from web app initial load) to clear ghost states
  if (syncState.running && opts.force) {
    log("[cross-sync] force flag provided — overriding ghost running state");
    syncState.running = false;
  }
  if (syncState.running) return { ok: false, error: "already running" };
  syncState.running = true; // Set lock synchronously to prevent race conditions

  const rawMaxPush = Number.isFinite(Number(opts.maxPushPerKind))
    ? Number(opts.maxPushPerKind)
    : 300;
  const maxPushPerKind = Math.max(0, Math.min(2000, Math.floor(rawMaxPush)));
  const rawHistoryMaxPages = Number(opts.historyMaxPages);
  const historyMaxPages = Number.isFinite(rawHistoryMaxPages)
    ? Math.max(1, Math.min(20, Math.floor(rawHistoryMaxPages)))
    : MAX_PAGES_HARD_CAP;

  let checkpoint = null;
  if (opts.resumeFromCheckpoint) {
    const checkpointData = await chrome.storage.local.get(SYNC_CHECKPOINT_KEY);
    checkpoint = checkpointData[SYNC_CHECKPOINT_KEY] || null;
    if (checkpoint?.mode !== "cross_sync") {
      checkpoint = null;
    }
  }

  resetState("cross_sync", "cross-sync starting");
  if (checkpoint?.phase && checkpoint?.nextPage) {
    const p = Math.max(1, Number(checkpoint.nextPage) || 1);
    log(`Resuming interrupted cross-sync from ${checkpoint.phase} page ${p}`);
  }
  broadcast();

  await chrome.storage.local.set({ [SYNC_RUNNING_KEY]: true });

  const summary = {
    watchlistPulled: 0,
    diaryPulled: 0,
    watchlistPending: 0,
    diaryPending: 0,
    watchlistPushed: 0,
    diaryPushed: 0,
    watchlistFailed: 0,
    diaryFailed: 0,
    stopped: false,
  };

  try {
    const cfg = await ensureConfig();

    log(`[cross-sync] history pull mode: watchlistMaxPages=${historyMaxPages} diaryMaxPages=${historyMaxPages} pushLimit=${maxPushPerKind}`);
    const history = await scrapeUserHistory(cfg, {
      syncMode: "cross_sync",
      syncWatchlist: true,
      syncDiary: true,
      watchlistMaxPages: historyMaxPages,
      diaryMaxPages: historyMaxPages,
      fetchMetadata: false,
      resumePhase: checkpoint?.phase || null,
      resumePage: checkpoint?.nextPage || 1,
      resumeTotalPages: checkpoint?.totalPages || null,
    });
    summary.watchlistPulled = history.watchlist || 0;
    summary.diaryPulled = history.diary || 0;

    if (syncState.stopRequested || history.stopped) {
      summary.stopped = true;
      syncState.phase = "idle";
      syncState.percent = 0;
      return { ok: true, ...summary };
    }

    const letterboxdWatchlist = new Set(history.watchlist_slugs || []);
    const letterboxdDiary = new Set(history.diary_slugs || []);

    let supabaseHistory;
    try {
      supabaseHistory = await fetchSupabaseUserHistory(cfg, cfg.username);
    } catch (e) {
      log(`[cross-sync] WARNING: failed to fetch supabase history: ${e.message} — retrying once`);
      await sleep(1000);
      supabaseHistory = await fetchSupabaseUserHistory(cfg, cfg.username);
    }
    const watchlistToPush = supabaseHistory.watchlist_slugs
      .filter((slug) => slug && !letterboxdWatchlist.has(slug))
      .slice(0, maxPushPerKind);
    const diaryToPush = supabaseHistory.diary_slugs
      .filter((slug) => slug && !letterboxdDiary.has(slug))
      .slice(0, maxPushPerKind);

    summary.watchlistPending = watchlistToPush.length;
    summary.diaryPending = diaryToPush.length;

    log(
      `[cross-sync] pending pushes watchlist=${summary.watchlistPending} `
      + `diary=${summary.diaryPending} maxPushPerKind=${maxPushPerKind}`
    );

    syncState.phase = "cross_push_watchlist";
    syncState.currentPage = 0;
    syncState.totalPages = watchlistToPush.length;
    syncState.percent = 75;
    broadcast();

    for (let i = 0; i < watchlistToPush.length; i++) {
      if (syncState.stopRequested) {
        summary.stopped = true;
        break;
      }
      const slug = watchlistToPush[i];
      syncState.currentPage = i + 1;
      syncState.percent = 75 + Math.floor(((i + 1) / Math.max(1, watchlistToPush.length)) * 12);
      broadcast();
      try {
        let retries = 0;
        let ok = false;
        while (retries < 2 && !ok) {
          try {
            ok = await writeToLetterboxd("watchlist", slug);
            if (ok) summary.watchlistPushed += 1;
            else summary.watchlistFailed += 1;
          } catch (e) {
            retries++;
            if (retries >= 2) throw e;
            log(`[cross-sync] watchlist retry ${retries}/2 for slug=${slug}: ${e.message}`);
            await sleep(500 * retries);
          }
        }
      } catch (e) {
        summary.watchlistFailed += 1;
        log(`[cross-sync] watchlist push FAILED slug=${slug}: ${e.message}`);
      }
      await sleep(350);
    }

    if (!summary.stopped) {
      syncState.phase = "cross_push_diary";
      syncState.currentPage = 0;
      syncState.totalPages = diaryToPush.length;
      syncState.percent = 87;
      broadcast();

      for (let i = 0; i < diaryToPush.length; i++) {
        if (syncState.stopRequested) {
          summary.stopped = true;
          break;
        }
        const slug = diaryToPush[i];
        syncState.currentPage = i + 1;
        syncState.percent = 87 + Math.floor(((i + 1) / Math.max(1, diaryToPush.length)) * 12);
        broadcast();
        try {
          let retries = 0;
          let ok = false;
          while (retries < 2 && !ok) {
            try {
              ok = await writeToLetterboxd("log", slug);
              if (ok) summary.diaryPushed += 1;
              else summary.diaryFailed += 1;
            } catch (e) {
              retries++;
              if (retries >= 2) throw e;
              log(`[cross-sync] diary retry ${retries}/2 for slug=${slug}: ${e.message}`);
              await sleep(500 * retries);
            }
          }
        } catch (e) {
          summary.diaryFailed += 1;
          log(`[cross-sync] diary push FAILED slug=${slug}: ${e.message}`);
        }
        await sleep(350);
      }
    }

    if (summary.stopped) {
      syncState.phase = "idle";
      syncState.percent = 0;
      await reportStatus(cfg, "idle", { message: "cross-sync stopped by user" });
    } else {
      syncState.phase = "complete";
      syncState.percent = 100;
      await reportStatus(cfg, "complete", {
        slugs_found: summary.watchlistPulled + summary.diaryPulled,
      });
      await chrome.storage.local.set({ lastCrossSync: Date.now() });
    }

    log(
      `[cross-sync] done pulled watchlist=${summary.watchlistPulled} diary=${summary.diaryPulled} `
      + `pushed watchlist=${summary.watchlistPushed}/${summary.watchlistPending} `
      + `diary=${summary.diaryPushed}/${summary.diaryPending}`
    );
    return { ok: true, ...summary };
  } catch (e) {
    syncState.phase = "error";
    syncState.percent = -1;
    log(`[cross-sync] FATAL: ${e.message}`);
    return { ok: false, error: e.message, ...summary };
  } finally {
    syncState.running = false;
    broadcast();
    chrome.storage.local.set({ [SYNC_RUNNING_KEY]: false }).catch(() => {});
  }
}

async function runListScrape(listUrl, opts = {}) {
  if (syncState.running) return { ok: false, error: "already running" };
  syncState = { ...syncState, running: true, stopRequested: false, phase: "list", percent: 0, lastLog: "list scrape starting" };
  broadcast();
  try {
    const cfg = await ensureConfig();
    const result = await scrapePublicList(cfg, listUrl);
    if (opts.fetchMetadata && result.slugs?.length) {
      await scrapeMoviesMetadata(cfg, result.slugs);
    }
    syncState.phase = "complete";
    syncState.percent = 100;
    broadcast();
    return { ok: true, ...result };
  } catch (e) {
    syncState.phase = "error";
    log(`FATAL: ${e.message}`);
    return { ok: false, error: e.message };
  } finally {
    syncState.running = false;
    broadcast();
  }
}

async function runMetadataScrape(slugs) {
  if (syncState.running) return { ok: false, error: "already running" };
  syncState = { ...syncState, running: true, stopRequested: false, phase: "movies", percent: 0, lastLog: `metadata scrape (${slugs.length})` };
  broadcast();
  try {
    const cfg = await ensureConfig();
    const result = await scrapeMoviesMetadata(cfg, slugs);
    syncState.phase = "complete";
    syncState.percent = 100;
    broadcast();
    return { ok: true, ...result };
  } catch (e) {
    syncState.phase = "error";
    log(`FATAL: ${e.message}`);
    return { ok: false, error: e.message };
  } finally {
    syncState.running = false;
    broadcast();
  }
}

