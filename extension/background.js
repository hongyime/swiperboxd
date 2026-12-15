// Swiperboxd Sync — MV3 service worker entry.
/* exported  */
// Implementation split into bg-*.js chunks loaded in order (T11);
// this file registers messaging/alarm lifecycle listeners only.
// One call per chunk: the node vm test stub implements single-arg importScripts.
importScripts("bg-config.js");
importScripts("bg-scrape.js");
importScripts("bg-api.js");
importScripts("bg-lists.js");
importScripts("bg-writeback.js");
importScripts("bg-sync.js");

// ── Messaging + alarms ──────────────────────────────────────────────────────

chrome.runtime.onMessage.addListener((msg, _sender, sendResponse) => {
  (async () => {
    if (!msg || !msg.type) return sendResponse({ ok: false });
    switch (msg.type) {
      case "PING":
        // Keep-alive heartbeat from webapp
        sendResponse({ ok: true });
        return;
      case "GET_STATE":
        sendResponse({ ok: true, state: syncState });
        return;
      case "GET_WEBAPP_AUTH": {
        log("[auth-bridge] GET_WEBAPP_AUTH received");
        const cfg = await getConfig();
        if (cfg.username && cfg.sessionToken) {
          log(`[auth-bridge] returning auth for ${cfg.username}`);
          sendResponse({ ok: true, username: cfg.username, sessionToken: cfg.sessionToken, apiBase: cfg.apiBase || DEFAULT_API_BASE });
        } else {
          log("[auth-bridge] no stored credentials (popup Connect required)");
          sendResponse({ ok: false, error: "not connected — open extension popup and click Connect" });
        }
        return;
      }
      case "START_SYNC":
        sendResponse(await runSync({
          syncWatchlist: msg.syncWatchlist,
          syncDiary: msg.syncDiary,
          discoverLists: msg.discoverLists,
          fillLists: msg.fillLists,
        }));
        return;
      case "STOP_SYNC":
        syncState.stopRequested = true;
        sendResponse({ ok: true });
        return;
      case "REGISTER":
        try {
          const reg = await registerExtension({ apiBase: msg.apiBase });
          sendResponse({ ok: true, ...reg });
        } catch (e) {
          sendResponse({ ok: false, error: e.message });
        }
        return;
      case "SCRAPE_LIST":
        sendResponse(await runListScrape(msg.listUrl, { fetchMetadata: !!msg.fetchMetadata }));
        return;
      case "SCRAPE_MOVIES":
        sendResponse(await runMetadataScrape(msg.slugs || []));
        return;
      case "DISCOVER_LISTS":
        sendResponse(await runSync({
          syncWatchlist: false,
          syncDiary: false,
          discoverLists: true,
          fillLists: false,
          discoverPages: msg.pages,
        }));
        return;
      case "FILL_LISTS":
        sendResponse(await runSync({
          syncWatchlist: false,
          syncDiary: false,
          discoverLists: false,
          fillLists: true,
          fillMaxLists: msg.maxLists,
          fillListPages: msg.listPages,
        }));
        return;
      case "SET_AUTO_SYNC":
        await setSyncedConfig({ autoSync: !!msg.value });
        await reconcileAutoSyncAlarm();
        sendResponse({ ok: true });
        return;
      case "SWIPERBOXD_AUTH":
        await setSyncedConfig({
          apiBase: msg.apiBase,
          username: msg.username,
          sessionToken: msg.sessionToken,
        });
        sendResponse({ ok: true });
        return;
      case "LB_WRITE":
        try {
          const ok = await writeToLetterboxd(msg.action, msg.movieSlug);
          sendResponse({ ok });
        } catch (e) {
          sendResponse({ ok: false, error: e.message });
        }
        return;
      case "LB_CROSS_SYNC": {
        // Respond immediately so the message port doesn't time out.
        // The sync runs in the background; results are broadcast via syncState.
        sendResponse({ ok: true, started: true });
        runCrossSync({
          maxPushPerKind: msg.maxPushPerKind,
          historyMaxPages: msg.historyMaxPages,
          force: msg.force,
        }).then((result) => {
          log(`[cross-sync] background sync finished: ${JSON.stringify({
            watchlistPulled: result.watchlistPulled || 0,
            diaryPulled: result.diaryPulled || 0,
            watchlistPushed: result.watchlistPushed || 0,
            diaryPushed: result.diaryPushed || 0,
          })}`);
        }).catch((e) => {
          log(`[cross-sync] background sync error: ${e.message}`);
        });
        return;
      }
      case "BACKFILL":
        try {
          const cfgB = await ensureConfig();
          const listFillMaxRounds = 10;
          const limit = 500;
          const maxRounds = 8;
          const seenSlugs = new Set();
          let listFillRounds = 0;
          let listsFilled = 0;
          let rounds = 0;
          let totalProcessed = 0;
          let totalCandidates = 0;

          // Phase 1: ensure list memberships are complete (100% of known film_count).
          while (listFillRounds < listFillMaxRounds && !syncState.stopRequested) {
            listFillRounds += 1;
            const fill = await fillUnderscrapedLists(cfgB, {
              maxLists: 200,
              maxListPages: MAX_PAGES_HARD_CAP,
              minCoverage: 1.0,
            });
            const filledNow = Number(fill.filled || 0);
            listsFilled += filledNow;
            log(`backfill lists round=${listFillRounds}: filled=${filledNow}`);
            if (filledNow <= 0) break;
          }

          // Phase 2: ensure every movie has a full metadata record.
          while (rounds < maxRounds) {
            rounds += 1;
            const urlB = `${cfgB.apiBase || DEFAULT_API_BASE}/api/extension/movies-needing-backfill?limit=${limit}&mode=full`;
            const resB = await fetchWithRetry(urlB, {
              headers: cfgB.sessionToken ? { "X-Session-Token": cfgB.sessionToken } : {},
            });
            if (!resB.ok) throw new Error(`movies-needing-backfill ${resB.status}`);

            const payloadB = await resB.json().catch(() => ({}));
            const backfillSlugs = Array.isArray(payloadB.slugs) ? payloadB.slugs : [];
            totalCandidates += backfillSlugs.length;
            log(`backfill round=${rounds}: fetched ${backfillSlugs.length} candidate slugs`);

            if (!backfillSlugs.length) break;

            const slugsToProcess = backfillSlugs.filter((slug) => {
              if (!slug || seenSlugs.has(slug)) return false;
              seenSlugs.add(slug);
              return true;
            });

            if (!slugsToProcess.length) {
              log("backfill: no new slugs to process; stopping early to avoid looping the same 500 records");
              break;
            }

            const resultB = await runMetadataScrape(slugsToProcess);
            totalProcessed += Number(resultB.processed || 0);

            if (backfillSlugs.length < limit) break;
          }

          sendResponse({
            ok: true,
            listsFilled,
            listFillRounds,
            processed: totalProcessed,
            rounds,
            candidates: totalCandidates,
          });
        } catch (e) {
          sendResponse({ ok: false, error: e.message });
        }
        return;
      default:
        sendResponse({ ok: false, error: "unknown type" });
    }
  })();
  return true;
});

chrome.alarms.onAlarm.addListener(async (alarm) => {
  if (alarm.name !== ALARM_NAME) return;
  const cfg = await getConfig();
  if (!cfg.autoSync || alarm.periodInMinutes !== AUTO_SYNC_PERIOD_MINUTES) {
    await reconcileAutoSyncAlarm();
    return;
  }
  if (syncState.running) return;
  console.log("[swiperboxd-ext] periodic sync fired");
  await runSync();
});

chrome.runtime.onInstalled.addListener(async () => {
  await reconcileAutoSyncAlarm();
});

chrome.runtime.onStartup.addListener(async () => {
  try {
    const [synced, local] = await Promise.all([
      chrome.storage.sync.get(SYNC_STORAGE_KEYS).catch(() => ({})),
      chrome.storage.local.get(SYNC_STORAGE_KEYS),
    ]);
    const merged = { ...synced, ...local };
    if (Object.keys(merged).length) {
      await chrome.storage.local.set(merged);
    }
    // Purge credentials left in sync by older versions.
    await chrome.storage.sync.remove([...CREDENTIAL_KEYS]).catch(() => {});
    await reconcileAutoSyncAlarm();
  } catch (e) {
    console.warn("[swiperboxd-ext] startup sync merge failed:", e);
  }
});

// Keep SW alive while the popup is open (long-lived port connection)
chrome.runtime.onConnect.addListener((port) => {
  if (port.name !== "popup") return;
  console.log("[swiperboxd-ext] popup connected — SW kept alive");
  port.onDisconnect.addListener(() => {
    console.log("[swiperboxd-ext] popup disconnected");
  });
});

// Detect if the SW was killed mid-sync (running flag still set from previous run)
chrome.storage.local.get([SYNC_RUNNING_KEY, SYNC_CHECKPOINT_KEY]).then((data) => {
  if (data[SYNC_RUNNING_KEY]) {
    const msg = "⚠️ Chrome killed the service worker while sync was running — resuming from last checkpoint.";
    console.warn("[swiperboxd-ext]", msg);
    appendLogToStorage(msg);
    
    const checkpoint = data[SYNC_CHECKPOINT_KEY] || {};
    if (checkpoint.mode === "cross_sync") {
      runCrossSync({ resumeFromCheckpoint: true }).catch((e) => {
        appendLogToStorage(`ERROR auto-resume failed: ${e.message}`);
        chrome.storage.local.set({ [SYNC_RUNNING_KEY]: false });
      });
    } else {
      runSync({ resumeFromCheckpoint: true }).catch((e) => {
        appendLogToStorage(`ERROR auto-resume failed: ${e.message}`);
        chrome.storage.local.set({ [SYNC_RUNNING_KEY]: false });
      });
    }
  }
}).catch(() => {});
