// bg-lists.js — Public-list discovery/scraping and movie metadata sync.
/* exported discoverPublicLists, fillUnderscrapedLists, parseListSummariesFromHtml, parseListUrl, parseMemberCount, scrapeListType, scrapeMoviesMetadata, scrapeOneListForFill, scrapePublicList, scrapeUserHistory, splitEntries */
function parseMemberCount(text) {
  // "382K" → 382000, "1.2M" → 1200000
  if (!text) return 0;
  const s = text.trim().replace(/,/g, "");
  const m = s.match(/^([\d.]+)\s*([KMB])?$/i);
  if (!m) {
    const n = parseInt(s, 10);
    return Number.isFinite(n) ? n : 0;
  }
  const val = parseFloat(m[1]) || 0;
  const unit = (m[2] || "").toUpperCase();
  return Math.round(val * ({ K: 1e3, M: 1e6, B: 1e9 }[unit] || 1));
}


function splitEntries(html) {
  // Split into chunks starting at each "list-summary" article. Returns chunk bodies
  // so subsequent regexes don't cross list boundaries.
  const chunks = [];
  const re = /<article[^>]*class="[^"]*list-summary[^"]*"[^>]*>/g;
  let prev = -1;
  let m;
  while ((m = re.exec(html)) !== null) {
    if (prev !== -1) chunks.push(html.slice(prev, m.index));
    prev = m.index;
  }
  if (prev !== -1) chunks.push(html.slice(prev));
  return chunks;
}

function parseListSummariesFromHtml(html) {
  // Mirrors discover_site_lists() in src/api/providers/letterboxd.py using
  // regex-only extraction so the code runs inside an MV3 service worker
  // (no DOM APIs guaranteed).
  const out = [];
  for (const chunk of splitEntries(html)) {
    try {
      const titleMatch = chunk.match(/<h2[^>]*class="[^"]*name[^"]*"[^>]*>\s*<a[^>]+href="([^"]+)"[^>]*>([\s\S]*?)<\/a>/)
        || chunk.match(/<h2[^>]*>\s*<a[^>]+href="([^"]+)"[^>]*>([\s\S]*?)<\/a>/);
      if (!titleMatch) continue;
      const href = titleMatch[1];
      const parts = href.replace(/^\/+|\/+$/g, "").split("/");
      if (parts.length < 3 || parts[1] !== "list") continue;

      const ownerSlug = parts[0];
      const listSlug = parts[2];
      const listId = `${ownerSlug}-${listSlug}`;
      const listUrl = `${LB_BASE}/${ownerSlug}/list/${listSlug}/`;
      const title = stripTags(titleMatch[2]);

      const ownerMatch = chunk.match(/<strong[^>]+class="[^"]*displayname[^"]*"[^>]*>([\s\S]*?)<\/strong>/)
        || chunk.match(/<a[^>]+class="[^"]*owner[^"]*"[^>]*>([\s\S]*?)<\/a>/);
      const ownerName = ownerMatch ? stripTags(ownerMatch[1]) : ownerSlug;

      const descMatch = chunk.match(/<div[^>]+class="[^"]*notes[^"]*"[^>]*>[\s\S]*?<p[^>]*>([\s\S]*?)<\/p>/)
        || chunk.match(/<div[^>]+class="[^"]*body-text[^"]*"[^>]*>[\s\S]*?<p[^>]*>([\s\S]*?)<\/p>/);
      const description = descMatch ? stripTags(descMatch[1]) : "";

      let filmCount = 0;
      const countMatch = chunk.match(/<span[^>]+class="[^"]*value[^"]*"[^>]*>([\s\S]*?)<\/span>/);
      if (countMatch) {
        const text = stripTags(countMatch[1]).replace(/,/g, "");
        const nums = text.match(/\d+/);
        if (nums) filmCount = parseInt(nums[0], 10) || 0;
      }

      let likeCount = 0;
      const likeMatch = chunk.match(/<a[^>]+href="[^"]*\/likes\/"[^>]*>[\s\S]*?<span[^>]+class="[^"]*label[^"]*"[^>]*>([\s\S]*?)<\/span>/);
      if (likeMatch) likeCount = parseMemberCount(stripTags(likeMatch[1]));

      let commentCount = 0;
      const commentMatch = chunk.match(/<a[^>]+href="[^"]*#comments"[^>]*>[\s\S]*?<span[^>]+class="[^"]*label[^"]*"[^>]*>([\s\S]*?)<\/span>/);
      if (commentMatch) commentCount = parseMemberCount(stripTags(commentMatch[1]));

      out.push({
        list_id: listId,
        slug: listSlug,
        url: listUrl,
        title,
        owner_name: ownerName,
        owner_slug: ownerSlug,
        description,
        film_count: filmCount,
        like_count: likeCount,
        comment_count: commentCount,
        is_official: ["letterboxd", "official"].includes(ownerSlug.toLowerCase()),
        tags: [],
      });
    } catch (e) {
      console.warn("[swiperboxd-ext] list parse error:", e);
    }
  }
  return out;
}

async function discoverPublicLists(cfg, { maxPages = DEFAULT_DISCOVER_PAGES } = {}) {
  syncState.phase = "discover";
  syncState.currentPage = 0;
  syncState.totalPages = maxPages;
  broadcast();

  let totalPushed = 0;
  for (let page = 1; page <= maxPages; page++) {
    if (syncState.stopRequested) break;
    const path = page === 1 ? "/lists/popular/" : `/lists/popular/page/${page}/`;
    let html;
    try {
      html = await fetchLetterboxdPage(path);
    } catch (e) {
      log(`ERROR discover page ${page}: ${e.message}`);
      break;
    }
    const summaries = parseListSummariesFromHtml(html);
    log(`discover page ${page}/${maxPages}: ${summaries.length} lists`);
    if (!summaries.length) break;
    syncState.currentPage = page;
    try {
      const result = await apiPost(cfg, "/api/extension/batch/list-summaries", {
        lists: summaries,
        source: "popular",
        page,
      });
      totalPushed += result.stored || summaries.length;
      syncState.listsDiscovered = totalPushed;
      syncState.percent = Math.min(99, Math.floor((page / maxPages) * 100));
      broadcast();
    } catch (e) {
      log(`ERROR discover push page ${page}: ${e.message}`);
    }
    if (page < maxPages) await sleep(PAGE_DELAY_MS);
  }
  return { discovered: totalPushed };
}

async function fillUnderscrapedLists(
  cfg,
  { maxLists = DEFAULT_FILL_MAX_LISTS, maxListPages = DEFAULT_FILL_LIST_PAGES, minCoverage = 0.96 } = {},
) {
  syncState.phase = "fill_lists";
  syncState.listsFilled = 0;
  broadcast();

  let lists;
  try {
    const coverage = Math.max(0, Math.min(1, Number(minCoverage) || 0.5));
    const url = `${cfg.apiBase || DEFAULT_API_BASE}/api/extension/lists-needing-scrape?limit=${maxLists}&min_coverage=${coverage}`;
    const res = await fetchWithRetry(url, {
      method: "GET",
      headers: cfg.sessionToken ? { "X-Session-Token": cfg.sessionToken } : {},
    });
    if (res.ok) {
      const data = await res.json();
      lists = data.lists || [];
    } else {
      log(`fill: lookup ${res.status}`);
      return { filled: 0 };
    }
  } catch (e) {
    log(`fill: lookup failed ${e.message}`);
    return { filled: 0 };
  }

  log(`fill_lists: ${lists.length} under-scraped lists to refresh`);
  syncState.totalPages = lists.length;

  let filled = 0;
  for (let i = 0; i < lists.length; i++) {
    if (syncState.stopRequested) break;
    const lst = lists[i];
    if (!lst.url) continue;
    syncState.currentPage = i + 1;
    syncState.percent = Math.min(99, Math.floor(((i + 1) / Math.max(1, lists.length)) * 100));
    broadcast();

    try {
      await scrapeOneListForFill(cfg, lst, maxListPages);
      filled += 1;
      syncState.listsFilled = filled;
      broadcast();
    } catch (e) {
      log(`fill ${lst.list_id} failed: ${e.message}`);
      if (e.message.includes("404")) {
        try {
          await apiDelete(cfg, `/api/extension/lists/${encodeURIComponent(lst.list_id)}`);
          log(`Deleted 404 list from catalog: ${lst.list_id}`);
        } catch (delErr) {
          log(`Failed to delete 404 list ${lst.list_id}: ${delErr.message}`);
        }
      }
    }
    await sleep(PAGE_DELAY_MS);
  }
  return { filled };
}

async function scrapeOneListForFill(cfg, listRow, maxPages) {
  const info = parseListUrl(listRow.url);
  if (!info) return;
  let page = 1;
  let totalPages = null;
  let pushedAny = false;
  const seen = new Set();

  while (page <= Math.min(maxPages, MAX_PAGES_HARD_CAP)) {
    if (syncState.stopRequested) break;
    let html;
    try {
      html = await fetchLetterboxdPage(page === 1 ? `${info.basePath}/` : `${info.basePath}/page/${page}/`);
    } catch (e) {
      log(`fill ${info.listId} page ${page}: ${e.message}`);
      if (page === 1 && e.message.includes("404")) throw e;
      break;
    }
    if (totalPages === null) totalPages = detectTotalPages(html) || 1;
    const slugs = extractSlugsFromHtml(html).filter((s) => !seen.has(s));
    if (!slugs.length) break;
    slugs.forEach((s) => seen.add(s));

    try {
      await apiPost(cfg, "/api/extension/batch/list-movies", {
        list_id: info.listId,
        list_url: info.url,
        title: listRow.title,
        owner_slug: listRow.owner_slug || info.ownerSlug,
        film_count: listRow.film_count,
        slugs,
        page,
        total_pages: totalPages,
        replace_memberships: page === 1,
      });
      pushedAny = true;
    } catch (e) {
      log(`fill ${info.listId} push page ${page}: ${e.message}`);
      break;
    }
    if (page >= totalPages) break;
    page += 1;
    await sleep(PAGE_DELAY_MS);
  }
  if (pushedAny) log(`fill ${info.listId}: ${seen.size} films`);
}

// ── Sync routines ────────────────────────────────────────────────────────────

async function scrapeListType({
  cfg,
  pathFn,
  batchEndpoint,
  phaseName,
  onFound,
  onSlugsCollected,
  maxPages = MAX_PAGES_HARD_CAP,
  startPage = 1,
  resumeTotalPages = null,
  syncSettings = {},
}) {
  let page = Math.max(1, Number(startPage) || 1);
  let totalPages = null;
  let totalFound = 0;
  let buffer = [];

  while (page <= Math.min(maxPages, MAX_PAGES_HARD_CAP)) {
    if (syncState.stopRequested) {
      log(`Stop requested at ${phaseName} page ${page}`);
      break;
    }
    const path = pathFn(page);
    log(`${phaseName}: fetching page ${page}${totalPages ? `/${totalPages}` : ""} …`);
    let html;
    try {
      html = await fetchLetterboxdPage(path);
    } catch (e) {
      log(`ERROR: ${phaseName} page ${page} fetch failed: ${e.message}`);
      await reportStatus(cfg, "error", { message: e.message });
      throw e;
    }
    if (totalPages === null) {
      totalPages = Math.min(maxPages, detectTotalPages(html) || 1);
      if (Number.isFinite(Number(resumeTotalPages)) && Number(resumeTotalPages) > totalPages) {
        totalPages = Number(resumeTotalPages);
      }
      syncState.totalPages = totalPages;
      log(`${phaseName}: ${totalPages} page(s) total`);
    }
    syncState.currentPage = page;
    const slugs = extractSlugsFromHtml(html);
    log(`${phaseName} page ${page}/${totalPages}: ${slugs.length} slugs found`);

    if (slugs.length === 0) {
      log(`${phaseName}: no slugs on page ${page} — stopping`);
      break;
    }

    buffer.push(...slugs);
    totalFound += slugs.length;
    onFound(totalFound);

    // NEW: Callback to collect slugs for metadata fetching
    if (onSlugsCollected) {
      onSlugsCollected(slugs);
    }

    if (buffer.length >= BATCH_FLUSH_THRESHOLD || page === totalPages) {
      const toPush = buffer.splice(0, buffer.length);
      log(`${phaseName}: pushing ${toPush.length} slugs to API…`);
      try {
        const result = await apiPost(cfg, batchEndpoint, {
          user_id: cfg.username,
          slugs: toPush,
          page,
          total_pages: totalPages,
        });
        
        const added = result?.result?.added ?? 0;
        const missing = result?.result?.missing_metadata || [];
        log(`${phaseName}: pushed ${toPush.length} → added=${added}, missing_metadata=${missing.length}`);

        // OPTIMIZATION: If this is a historical sync and we added 0 new items,
        // it means we've caught up to our previous sync point. Stop here.
        if (added === 0 && page > 1 && maxPages > 1) {
          log(`${phaseName}: caught up to existing history (0 added) — stopping sync`);
          break;
        }

        // ENRICHMENT: Fetch metadata immediately for anything the backend marked as missing
        if (missing.length > 0) {
          log(`${phaseName}: enriching ${missing.length} movies missing metadata…`);
          await scrapeMoviesMetadata(cfg, missing);
          syncState.phase = phaseName;
          broadcast();
        }
      } catch (e) {
        log(`ERROR: ${phaseName} push failed: ${e.message}`);
        await reportStatus(cfg, "error", { message: e.message });
        throw e;
      }
    }

    await reportStatus(cfg, phaseName, {
      current_page: page,
      total_pages: totalPages,
      slugs_found: totalFound,
    });
    await writeSyncCheckpoint({
      mode: syncSettings.syncMode || "full",
      phase: phaseName,
      nextPage: page + 1,
      totalPages,
      settings: syncSettings,
      updatedAt: Date.now(),
    });
    broadcast();

    if (page >= totalPages) {
      log(`${phaseName}: all ${totalPages} page(s) done, ${totalFound} total slugs`);
      break;
    }
    page += 1;
    log(`${phaseName}: waiting before page ${page}…`);
    await sleep(PAGE_DELAY_MS);
  }

  if (buffer.length) {
    const toPush = buffer.splice(0, buffer.length);
    log(`${phaseName}: flushing final ${toPush.length} slugs…`);
    try {
      const result = await apiPost(cfg, batchEndpoint, {
        user_id: cfg.username,
        slugs: toPush,
        page,
        total_pages: totalPages,
      });
      log(`${phaseName}: flushed → added=${result?.result?.added ?? "?"}`);
    } catch (e) {
      log(`ERROR: ${phaseName} final flush failed: ${e.message}`);
      throw e;
    }
  }
  return totalFound;
}

async function scrapeUserHistory(cfg, settings = {}) {
  const resumePhase = settings.resumePhase || null;
  const doWatchlist = settings.syncWatchlist !== false && resumePhase !== "diary" && resumePhase !== "metadata";
  const doDiary = settings.syncDiary !== false && resumePhase !== "metadata";
  const watchlistMaxPages = Math.max(1, Math.min(MAX_PAGES_HARD_CAP, Number(settings.watchlistMaxPages || MAX_PAGES_HARD_CAP)));
  const diaryMaxPages = Math.max(1, Math.min(MAX_PAGES_HARD_CAP, Number(settings.diaryMaxPages || MAX_PAGES_HARD_CAP)));
  const fetchMetadata = settings.fetchMetadata !== false;
  const resumePage = Math.max(1, Number(settings.resumePage || 1));
  const resumeTotalPages = Number.isFinite(Number(settings.resumeTotalPages))
    ? Number(settings.resumeTotalPages)
    : null;
  let wl = 0, diary = 0;
  const allSlugs = new Set();
  const watchlistSlugs = new Set();
  const diarySlugs = new Set();

  if (doWatchlist) {
    syncState.phase = "watchlist";
    syncState.currentPage = 0;
    syncState.totalPages = 0;
    broadcast();
    const watchlistStartPage = resumePhase === "watchlist" ? resumePage : 1;
    wl = await scrapeListType({
      cfg,
      pathFn: (p) => p === 1
        ? `/${encodeURIComponent(cfg.username)}/watchlist/`
        : `/${encodeURIComponent(cfg.username)}/watchlist/page/${p}/`,
      batchEndpoint: "/api/extension/batch/watchlist",
      phaseName: "watchlist",
      onFound: (n) => {
        syncState.watchlistFound = n;
        syncState.percent = Math.min(33, Math.floor((syncState.currentPage / Math.max(1, syncState.totalPages)) * 30));
        broadcast();
      },
      onSlugsCollected: (slugs) => {
        slugs.forEach((s) => {
          allSlugs.add(s);
          watchlistSlugs.add(s);
        });
      },
      maxPages: watchlistMaxPages,
      startPage: watchlistStartPage,
      resumeTotalPages: resumePhase === "watchlist" ? resumeTotalPages : null,
      syncSettings: settings,
    });
    if (syncState.stopRequested) {
      return {
        watchlist: wl,
        diary: 0,
        stopped: true,
        watchlist_slugs: Array.from(watchlistSlugs),
        diary_slugs: Array.from(diarySlugs),
      };
    }
  }

  if (doDiary) {
    syncState.phase = "diary";
    syncState.currentPage = 0;
    syncState.totalPages = 0;
    broadcast();
    const diaryStartPage = resumePhase === "diary" ? resumePage : 1;
    diary = await scrapeListType({
      cfg,
      pathFn: (p) => p === 1
        ? `/${encodeURIComponent(cfg.username)}/diary/`
        : `/${encodeURIComponent(cfg.username)}/diary/page/${p}/`,
      batchEndpoint: "/api/extension/batch/diary",
      phaseName: "diary",
      onFound: (n) => {
        syncState.diaryFound = n;
        syncState.percent = 33 + Math.min(33, Math.floor((syncState.currentPage / Math.max(1, syncState.totalPages)) * 30));
        broadcast();
      },
      onSlugsCollected: (slugs) => {
        slugs.forEach((s) => {
          allSlugs.add(s);
          diarySlugs.add(s);
        });
      },
      maxPages: diaryMaxPages,
      startPage: diaryStartPage,
      resumeTotalPages: resumePhase === "diary" ? resumeTotalPages : null,
      syncSettings: settings,
    });
    if (syncState.stopRequested) {
      return {
        watchlist: wl,
        diary,
        stopped: true,
        watchlist_slugs: Array.from(watchlistSlugs),
        diary_slugs: Array.from(diarySlugs),
      };
    }
  }

  // NEW: Fetch metadata for all collected slugs
  const slugsArray = Array.from(allSlugs);
  let metadataFetched = 0;
  if (fetchMetadata && slugsArray.length > 0) {
    syncState.phase = "metadata";
    syncState.percent = 66;
    broadcast();
    log(`Fetching metadata for ${slugsArray.length} movies...`);
    
    try {
      const result = await scrapeMoviesMetadata(cfg, slugsArray);
      metadataFetched = result.processed;
      log(`Metadata fetch complete: ${result.processed} movies processed`);
    } catch (e) {
      log(`ERROR: Metadata fetch failed: ${e.message}`);
      // Non-fatal: slugs are already stored, metadata can be retried
    }
  }

  syncState.percent = 100;
  broadcast();
  return {
    watchlist: wl,
    diary,
    stopped: false,
    metadata_fetched: metadataFetched,
    watchlist_slugs: Array.from(watchlistSlugs),
    diary_slugs: Array.from(diarySlugs),
  };
}

function parseListUrl(rawUrl) {
  // Accepts:
  //   https://letterboxd.com/<owner>/list/<slug>/
  //   /owner/list/slug/
  //   owner/list/slug
  let path = rawUrl.replace(/^https?:\/\/letterboxd\.com/i, "").replace(/^\/+|\/+$/g, "");
  const parts = path.split("/").filter(Boolean);
  if (parts.length < 3 || parts[1] !== "list") return null;
  const [ownerSlug, , listSlug] = parts;
  return {
    ownerSlug,
    listSlug,
    listId: `${ownerSlug}-${listSlug}`,
    url: `${LB_BASE}/${ownerSlug}/list/${listSlug}/`,
    basePath: `/${ownerSlug}/list/${listSlug}`,
  };
}

async function scrapePublicList(cfg, listUrl) {
  const info = parseListUrl(listUrl);
  if (!info) throw new Error("Invalid list URL — expected https://letterboxd.com/<owner>/list/<slug>/");

  syncState.phase = "list";
  syncState.currentPage = 0;
  syncState.totalPages = 0;
  syncState.listFound = 0;
  broadcast();

  let page = 1;
  let totalPages = null;
  let allSlugs = [];
  let title = null;
  let filmCount = null;

  while (page <= MAX_PAGES_HARD_CAP) {
    if (syncState.stopRequested) { log(`Stop requested at list page ${page}`); break; }
    const path = page === 1 ? `${info.basePath}/` : `${info.basePath}/page/${page}/`;
    let html;
    try {
      html = await fetchLetterboxdPage(path);
    } catch (e) {
      log(`ERROR list page ${page}: ${e.message}`);
      break;
    }
    if (totalPages === null) {
      totalPages = detectTotalPages(html) || 1;
      syncState.totalPages = totalPages;
      const titleMatch = html.match(/<meta\s+property="og:title"\s+content="([^"]+)"/);
      if (titleMatch) title = decodeEntities(titleMatch[1]);
      const countMatch = html.match(/(\d+(?:,\d{3})*)\s+films?/i);
      if (countMatch) filmCount = parseInt(countMatch[1].replace(/,/g, ""), 10);
    }
    syncState.currentPage = page;
    const slugs = extractSlugsFromHtml(html);
    if (slugs.length === 0) break;

    const newSlugs = slugs.filter((s) => !allSlugs.includes(s));
    allSlugs.push(...newSlugs);
    syncState.listFound = allSlugs.length;
    syncState.percent = Math.min(99, Math.floor((page / Math.max(1, totalPages)) * 95));
    log(`list ${info.listId} page ${page}/${totalPages}: ${slugs.length} slugs`);

    try {
      const res = await apiPost(cfg, "/api/extension/batch/list-movies", {
        list_id: info.listId,
        list_url: info.url,
        title,
        owner_slug: info.ownerSlug,
        film_count: filmCount,
        slugs: newSlugs,
        page,
        total_pages: totalPages,
        replace_memberships: false,
      });

      const missing = res?.result?.missing_metadata || res?.missing_metadata || [];
      if (missing.length > 0) {
        log(`list ${info.listId}: enriching ${missing.length} movies missing metadata…`);
        await scrapeMoviesMetadata(cfg, missing);
        // Reset phase back to list after enrichment chunk
        syncState.phase = "list";
        broadcast();
      }
    } catch (e) {
      log(`ERROR list batch push: ${e.message}`);
      throw e;
    }

    broadcast();
    if (page >= totalPages) break;
    page += 1;
    await sleep(PAGE_DELAY_MS);
  }

  return { listId: info.listId, url: info.url, found: allSlugs.length, slugs: allSlugs };
}

async function scrapeMoviesMetadata(cfg, slugs) {
  syncState.phase = "movies";
  syncState.currentPage = 0;
  syncState.totalPages = slugs.length;
  syncState.moviesProcessed = 0;
  broadcast();

  let processed = 0;
  for (let i = 0; i < slugs.length; i += METADATA_BATCH_SIZE) {
    if (syncState.stopRequested) break;
    const chunk = slugs.slice(i, i + METADATA_BATCH_SIZE);
    const movies = [];
    for (const slug of chunk) {
      if (syncState.stopRequested) break;
      try {
        const controller = new AbortController();
        const timeoutId = setTimeout(() => controller.abort(), 20000);
        let lbFilmId = "";
        try {
          const res = await fetchWithRetry(`${LB_BASE}/film/${slug}/`, {
            credentials: "include",
            headers: { "Accept": "text/html", "User-Agent": navigator.userAgent },
            signal: controller.signal,
          });
          lbFilmId = res.headers.get("x-letterboxd-identifier") || "";
          const html = await res.text();
          const movie = parseMovieFromHtml(slug, html);
          movie.lb_film_id = lbFilmId;
          movies.push(movie);
          log(`+ metadata fetched for ${slug} (${processed + 1}/${slugs.length})`);
        } finally {
          clearTimeout(timeoutId);
        }
      } catch (e) {
        log(`ERROR metadata ${slug}: ${e.message}`);
      }
      processed += 1;
      syncState.currentPage = processed;
      syncState.moviesProcessed = processed;
      syncState.percent = Math.min(99, Math.floor((processed / Math.max(1, slugs.length)) * 100));
      broadcast();
      await sleep(MOVIE_DELAY_MS);
    }
    if (movies.length) {
      try {
        const result = await apiPost(cfg, "/api/extension/batch/movies", { movies });
        log(`metadata batch pushed ${movies.length} → stored=${result.stored}`);
      } catch (e) {
        log(`ERROR metadata batch push: ${e.message}`);
      }
    }
  }
  return { processed };
}

// ── Letterboxd write-back (runs in browser, uses real session cookie) ────────

