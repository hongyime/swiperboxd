// bg-writeback.js — Write-back: replay swipe actions to Letterboxd + verify.
/* exported collectFilmIdCandidates, collectPosterIdentifierCandidates, escapeRegExp, extractDiaryActionPathFromHtml, extractFilmIdFromHtml, extractRealCsrfFromHtml, extractWatchlistActionPathFromHtml, isSignedInFilmHtml, patchLetterboxdWatchlistV0, postLetterboxdDiaryV0, postLetterboxdForm, shortResponse, summarizeAttempt, verifyDiaryContainsSlug, verifyWatchlistContainsSlug, writeToLetterboxd */
function escapeRegExp(value) {
  return String(value).replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

function extractFilmIdFromHtml(movieSlug, html) {
  // Prefer the poster block for this exact slug, then fall back to first film-id.
  const specific = new RegExp(  // nosemgrep: javascript.lang.security.audit.detect-non-literal-regexp.detect-non-literal-regexp
    `data-item-slug="${escapeRegExp(movieSlug)}"[^>]*data-film-id="(\\d+)"`,
    "i",
  );
  const exact = html.match(specific);
  if (exact && exact[1]) return exact[1];

  const generic = html.match(/data-film-id="(\d+)"/i);
  return generic && generic[1] ? generic[1] : "";
}

function collectFilmIdCandidates(movieSlug, html) {
  const candidates = [];
  const seen = new Set();

  const add = (raw) => {
    const value = String(raw || "").trim();
    if (!value || !/^\d+$/.test(value) || seen.has(value)) return;
    // Reject obvious non-filmId values (too small, likely list/session IDs)
    const numVal = parseInt(value, 10);
    if (numVal < 1000) return; // Film IDs are typically 5+ digits
    seen.add(value);
    candidates.push(value);
  };

  add(extractFilmIdFromHtml(movieSlug, html));

  const byViewingableUid = html.match(/viewingableUid[^\d]{0,20}film:(\d+)/i);
  if (byViewingableUid && byViewingableUid[1]) add(byViewingableUid[1]);

  const byFilmUrl = new RegExp(  // nosemgrep: javascript.lang.security.audit.detect-non-literal-regexp.detect-non-literal-regexp
    `href="/film/${escapeRegExp(movieSlug)}/[^\"]*"[^>]*data-film-id="(\\d+)"`,
    "i",
  );
  const slugScoped = html.match(byFilmUrl);
  if (slugScoped && slugScoped[1]) add(slugScoped[1]);

  // Do NOT add lbIdentifier as fallback — it's not a filmId (likely session or list ID)
  return candidates;
}

function collectPosterIdentifierCandidates(movieSlug, html, lbIdentifier = "") {
  const lids = [];
  const uids = [];
  const seenLids = new Set();
  const seenUids = new Set();

  const addLid = (raw) => {
    const value = String(raw || "").trim();
    if (!value || seenLids.has(value)) return;
    seenLids.add(value);
    lids.push(value);
  };
  const addUid = (raw) => {
    const value = String(raw || "").trim();
    if (!value || seenUids.has(value)) return;
    seenUids.add(value);
    uids.push(value);
  };

  const slugScoped = new RegExp(  // nosemgrep: javascript.lang.security.audit.detect-non-literal-regexp.detect-non-literal-regexp
    `data-item-slug="${escapeRegExp(movieSlug)}"[^>]*data-postered-identifier='([^']+)'`,
    "i",
  );
  const m = html.match(slugScoped);
  if (m && m[1]) {
    try {
      const decoded = decodeEntities(m[1]);
      const obj = JSON.parse(decoded);
      addLid(obj.lid);
      addUid(obj.uid);
    } catch (_) {
      // Ignore parse issues and rely on regex fallbacks below.
    }
  }

  const byUid = new RegExp(  // nosemgrep: javascript.lang.security.audit.detect-non-literal-regexp.detect-non-literal-regexp
    `data-item-slug="${escapeRegExp(movieSlug)}"[^>]*uid&quot;:&quot;(film:\\d+)`,
    "i",
  );
  const uidM = html.match(byUid);
  if (uidM && uidM[1]) addUid(uidM[1]);

  if (lbIdentifier) addLid(lbIdentifier);
  return { lids, uids };
}

function extractRealCsrfFromHtml(html) {
  // Modern Letterboxd pages expose runtime CSRF in inline script.
  const scriptMatches = [...html.matchAll(/supermodelCSRF\s*=\s*'([^']*)'/g)];
  for (let i = scriptMatches.length - 1; i >= 0; i--) {
    const token = String(scriptMatches[i][1] || "").trim();
    if (token && token.toLowerCase() !== "placeholder") return token;
  }

  const meta = html.match(/<meta[^>]+name="csrf-token"[^>]+content="([^"]+)"/i);
  if (meta && meta[1] && meta[1].toLowerCase() !== "placeholder") return meta[1];

  const hidden = html.match(/name="__csrf"\s+value="([^"]+)"/i);
  if (hidden && hidden[1] && hidden[1].toLowerCase() !== "placeholder") return hidden[1];

  return "";
}

function isSignedInFilmHtml(html) {
  return /class="[^"]*signed-in[^"]*"/i.test(html)
    || /class="[^"]*navitem[^"]*account[^"]*"/i.test(html)
    || /href="\/sign-out\//i.test(html)
    || /analytic_params\['user_type'\]\s*=\s*'Member'/i.test(html);
}

function extractWatchlistActionPathFromHtml(html) {
  const m = html.match(/class="[^"]*js-add-all-films-on-page-to-watchlist[^"]*"[^>]*data-action="([^"]+)"/i)
    || html.match(/data-action="([^"]*watchlist\/add-films[^"]*)"/i);
  return m && m[1] ? m[1] : "/watchlist/add-films/";
}

function extractDiaryActionPathFromHtml(html) {
  const m = html.match(/<form[^>]*class="[^"]*js-diary-entry-form[^"]*"[^>]*action="([^"]+)"/i)
    || html.match(/<form[^>]*action="([^"]+)"[^>]*class="[^"]*js-diary-entry-form[^"]*"/i)
    || html.match(/<form[^>]*action="([^"]*save-diary-entry[^"]*)"/i);
  return m && m[1] ? m[1] : "/s/save-diary-entry";
}

async function postLetterboxdForm(path, params, filmUrl) {
  const body = new URLSearchParams(params).toString();
  log(`[lb-post] ${path} body_len=${body.length} params=${JSON.stringify(Object.keys(params))}`);
  const res = await fetch(`${LB_BASE}${path}`, {
    method: "POST",
    credentials: "include",
    headers: {
      "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
      "X-Requested-With": "XMLHttpRequest",
      "Referer": filmUrl,
    },
    body,
  });
  const text = await res.text().catch(() => "");
  log(`[lb-post] ${path} response status=${res.status} body_sample="${shortResponse(text, 120)}"`);
  return { ok: res.ok, status: res.status, text };
}

async function patchLetterboxdWatchlistV0(lid, csrf, filmUrl) {
  const payload = JSON.stringify({ inWatchlist: true });
  const path = `/api/v0/me/watchlist/${encodeURIComponent(String(lid || "").trim())}`;
  log(`[lb-patch] ${path} body_len=${payload.length} keys=[inWatchlist]`);
  const res = await fetch(`${LB_BASE}${path}`, {
    method: "PATCH",
    credentials: "include",
    headers: {
      "Accept": "*/*",
      "Content-Type": "application/json; charset=UTF-8",
      "X-CSRF-Token": csrf,
      "X-Requested-With": "XMLHttpRequest",
      "Referer": filmUrl,
      "Origin": LB_BASE,
    },
    body: payload,
  });
  const text = await res.text().catch(() => "");
  log(`[lb-patch] ${path} response status=${res.status} body_sample="${shortResponse(text, 120)}"`);
  return { ok: res.ok, status: res.status, text };
}

async function postLetterboxdDiaryV0(productionId, csrf, filmUrl, diaryDate, rewatch = false) {
  const path = "/api/v0/production-log-entries";
  const payload = JSON.stringify({
    productionId: String(productionId || "").trim(),
    diaryDetails: {
      diaryDate: String(diaryDate || "").trim(),
      rewatch: Boolean(rewatch),
    },
    tags: [],
    like: false,
  });

  log(`[lb-post-json] ${path} body_len=${payload.length} keys=[productionId,diaryDetails,tags,like]`);
  const res = await fetch(`${LB_BASE}${path}`, {
    method: "POST",
    credentials: "include",
    headers: {
      "Accept": "*/*",
      "Content-Type": "application/json; charset=UTF-8",
      "X-CSRF-Token": csrf,
      "X-Requested-With": "XMLHttpRequest",
      "Referer": filmUrl,
      "Origin": LB_BASE,
    },
    body: payload,
  });
  const text = await res.text().catch(() => "");
  log(`[lb-post-json] ${path} response status=${res.status} body_sample="${shortResponse(text, 120)}"`);
  return { ok: res.ok, status: res.status, text };
}

function shortResponse(text, max = 180) {
  return String(text || "").replace(/\s+/g, " ").trim().slice(0, max);
}

function summarizeAttempt(attempts) {
  return attempts
    .map((a) => `${a.name}:${a.status}:${a.verified ? "verified" : "unverified"}`)
    .join(" | ");
}

// Read the first two watchlist pages; a 2xx write alone is not proof the film landed.
async function verifyWatchlistContainsSlug(username, movieSlug, maxPages = 2) {
  if (!username) return { verified: false, reason: "no_username" };
  for (let page = 1; page <= maxPages; page++) {
    const path = page === 1
      ? `/${encodeURIComponent(username)}/watchlist/`
      : `/${encodeURIComponent(username)}/watchlist/page/${page}/`;
    let html;
    try {
      html = await fetchLetterboxdPage(path);
    } catch (e) {
      return { verified: false, reason: `verify_fetch_failed:${e.message}` };
    }
    const slugs = extractSlugsFromHtml(html);
    if (slugs.includes(movieSlug)) return { verified: true, reason: `found_on_page_${page}` };
  }
  return { verified: false, reason: "slug_not_found_in_watchlist" };
}

async function verifyDiaryContainsSlug(username, movieSlug, maxPages = 2) {
  if (!username) return { verified: false, reason: "no_username" };

  for (let probe = 1; probe <= 3; probe++) {
    for (let page = 1; page <= maxPages; page++) {
      const path = page === 1
        ? `/${encodeURIComponent(username)}/films/diary/`
        : `/${encodeURIComponent(username)}/films/diary/page/${page}/`;
      let html;
      try {
        html = await fetchLetterboxdPage(path);
      } catch (e) {
        return { verified: false, reason: `verify_fetch_failed:${e.message}` };
      }

      const slugs = extractSlugsFromHtml(html);
      if (slugs.includes(movieSlug)) {
        return { verified: true, reason: `found_on_page_${page}` };
      }

      const total = detectTotalPages(html) || 1;
      if (page >= total) break;
    }

    if (probe < 3) await sleep(250);
  }

  return { verified: false, reason: "slug_not_found_in_diary" };
}

async function writeToLetterboxd(action, movieSlug) {
  // Step 1: fetch the film page to get the CSRF token (browser session included)
  const filmUrl = `${LB_BASE}/film/${movieSlug}/`;
  const filmRes = await fetch(filmUrl, {
    credentials: "include",
    headers: { "Accept": "text/html" },
  });
  if (!filmRes.ok) throw new Error(`film page ${filmRes.status}`);
  const lbIdentifier = filmRes.headers.get("x-letterboxd-identifier") || "";
  const html = await filmRes.text();

  const csrf = extractRealCsrfFromHtml(html);
  if (!csrf) throw new Error("CSRF token not found — sign in to Letterboxd again and retry.");

  const filmIdCandidates = collectFilmIdCandidates(movieSlug, html);
  const posterIdentifiers = collectPosterIdentifierCandidates(movieSlug, html, lbIdentifier);
  const filmId = filmIdCandidates[0] || "";
  const signedIn = isSignedInFilmHtml(html);
  const watchlistPath = extractWatchlistActionPathFromHtml(html);
  const diaryPath = extractDiaryActionPathFromHtml(html);
  log(
    `[lb-write] action=${action} slug=${movieSlug} filmId=${filmId || "(none)"} `
    + `lid=${lbIdentifier || "(none)"} candidates=${filmIdCandidates.join(",") || "(none)"} `
    + `lids=${posterIdentifiers.lids.join(",") || "(none)"} uids=${posterIdentifiers.uids.join(",") || "(none)"} `
    + `signedIn=${signedIn} watchlistPath=${watchlistPath} diaryPath=${diaryPath}`
  );

  const cfg = await getConfig();
  const username = cfg.username || "";

  if (action === "watchlist") {
    const attempts = [];

    async function tryWatchlistApiV0(lid) {
      const res = await patchLetterboxdWatchlistV0(lid, csrf, filmUrl);
      let verification = { verified: false, reason: "request_not_ok" };
      if (res.ok) {
        verification = await verifyWatchlistContainsSlug(username, movieSlug);
      }
      const attempt = {
        name: `api_v0_watchlist#${lid}`,
        status: res.status,
        verified: verification.verified,
        reason: verification.reason,
        body: shortResponse(res.text),
      };
      attempts.push(attempt);
      log(`[lb-write] watchlist attempt=${attempt.name} status=${res.status} verified=${attempt.verified} reason=${attempt.reason} body_snippet="${attempt.body}"`);
      return attempt.verified;
    }

    async function tryWatchlistEndpoint(name, path, params) {
      const usedFilmId = params.filmId || params["filmIds[]"] || "(none)";
      log(`[lb-write] trying ${name} filmId=${usedFilmId} candidates=${filmIdCandidates.join(",")}`);
      const res = await postLetterboxdForm(path, params, filmUrl);
      let verification = { verified: false, reason: "request_not_ok" };
      if (res.ok) {
        // If HTML extraction didn't find valid ID, try parsing response JSON
        if (!filmIdCandidates.length && res.text && res.text.includes('"filmId"')) {
          try {
            const json = JSON.parse(res.text);
            if (json.filmId) {
              log(`[lb-write] extracted filmId=${json.filmId} from response (no candidates found in HTML)`);
            }
          } catch (_) {}
        }
        verification = await verifyWatchlistContainsSlug(username, movieSlug);
      }
      const attempt = {
        name,
        status: res.status,
        verified: verification.verified,
        reason: verification.reason,
        body: shortResponse(res.text),
      };
      attempts.push(attempt);
      log(`[lb-write] watchlist attempt=${name} status=${res.status} verified=${attempt.verified} reason=${attempt.reason} body_snippet="${attempt.body}"`);
      return attempt.verified;
    }

    // Prefer official Letterboxd API v0 endpoint first.
    if (posterIdentifiers.lids.length) {
      for (const lid of posterIdentifiers.lids) {
        const ok = await tryWatchlistApiV0(lid);
        if (ok) {
          log(`[lb-write] watchlist added via /api/v0/me/watchlist/{lid}: ${movieSlug}`);
          return true;
        }
      }
    }

    // Fallback: watchlist-specific form endpoint.
    if (filmIdCandidates.length) {
      for (const candidateId of filmIdCandidates) {
        const ok = await tryWatchlistEndpoint(
          `watchlist_action_markup#${candidateId}`,
          watchlistPath,
          {
            __csrf: csrf,
            "filmIds[]": String(candidateId),
          },
        );
        if (ok) {
          log(`[lb-write] watchlist added via /watchlist/add-films/: ${movieSlug}`);
          return true;
        }
      }
    }

    // Token-based variants on modern Letterboxd builds.
    if (posterIdentifiers.lids.length || posterIdentifiers.uids.length) {
      for (const lid of posterIdentifiers.lids) {
        const ok = await tryWatchlistEndpoint(
          `watchlist_action_lid#${lid}`,
          watchlistPath,
          {
            __csrf: csrf,
            films: String(lid),
            "films[]": String(lid),
          },
        );
        if (ok) {
          log(`[lb-write] watchlist added via lid token: ${movieSlug}`);
          return true;
        }
      }
      for (const uid of posterIdentifiers.uids) {
        const ok = await tryWatchlistEndpoint(
          `watchlist_action_uid#${uid}`,
          watchlistPath,
          {
            __csrf: csrf,
            films: String(uid),
            "films[]": String(uid),
          },
        );
        if (ok) {
          log(`[lb-write] watchlist added via uid token: ${movieSlug}`);
          return true;
        }
      }
    }

    // Keep as last fallback, but no longer trust HTTP 200 without verification.
    if (filmIdCandidates.length) {
      for (const candidateId of filmIdCandidates) {
        const ok = await tryWatchlistEndpoint(
          `add_film_to_list#${candidateId}`,
          "/s/add-film-to-list",
          { __csrf: csrf, filmId: String(candidateId) },
        );
        if (ok) {
          log(`[lb-write] watchlist added via /s/add-film-to-list: ${movieSlug}`);
          return true;
        }
      }
    }

    const details = attempts
      .map((a) => `${a.name} status=${a.status} verified=${a.verified} reason=${a.reason} body="${a.body}"`)
      .join(" || ");
    throw new Error(`watchlist write unverified (${summarizeAttempt(attempts)}); ${details}`);
  }

  if (action === "log") {
    const attempts = [];

    async function tryDiaryApiV0(productionId, today) {
      const res = await postLetterboxdDiaryV0(productionId, csrf, filmUrl, today, false);
      let verification = { verified: false, reason: "request_not_ok" };
      if (res.ok) {
        verification = await verifyDiaryContainsSlug(username, movieSlug, 4);
      }
      const attempt = {
        name: `api_v0_production_log_entries#${productionId}`,
        status: res.status,
        verified: verification.verified,
        reason: verification.reason,
        body: shortResponse(res.text),
      };
      attempts.push(attempt);
      log(`[lb-write] diary attempt=${attempt.name} status=${res.status} verified=${attempt.verified} reason=${attempt.reason}`);
      return attempt.verified;
    }

    async function tryDiaryEndpoint(name, path, params) {
      const res = await postLetterboxdForm(path, params, filmUrl);
      let verification = { verified: false, reason: "request_not_ok" };
      if (res.ok) {
        verification = await verifyDiaryContainsSlug(username, movieSlug);
      }
      const attempt = {
        name,
        status: res.status,
        verified: verification.verified,
        reason: verification.reason,
        body: shortResponse(res.text),
      };
      attempts.push(attempt);
      log(`[lb-write] diary attempt=${name} status=${res.status} verified=${attempt.verified} reason=${attempt.reason}`);
      return attempt.verified;
    }

    // Diary save endpoint — logs the film as watched today
    const today = new Date().toISOString().slice(0, 10); // YYYY-MM-DD

    // Prefer official Letterboxd API v0 endpoint first.
    if (posterIdentifiers.lids.length) {
      for (const productionId of posterIdentifiers.lids) {
        const ok = await tryDiaryApiV0(productionId, today);
        if (ok) {
          log(`[lb-write] diary logged via /api/v0/production-log-entries: ${movieSlug}`);
          return true;
        }
      }
    }

    {
      const ok = await tryDiaryEndpoint(
        "diary_action_markup",
        diaryPath,
        {
          __csrf: csrf,
          viewingId: "",
          viewingableUid: filmId ? `film:${filmId}` : "",
          viewingDateStr: today,
          specifiedDate: "true",
          rewatch: "false",
          rating: "",
          review: "",
          containsSpoilers: "false",
          tags: "",
          liked: "false",
          filmSlug: movieSlug,
          filmId: filmId ? String(filmId) : "",
        },
      );
      if (ok) {
        log(`[lb-write] diary logged via ${diaryPath}: ${movieSlug}`);
        return true;
      }
    }

    // Modern diary form endpoint.
    if (filmId) {
      const ok = await tryDiaryEndpoint(
        "save_diary_entry",
        "/s/save-diary-entry",
        {
          __csrf: csrf,
          viewingId: "",
          viewingableUid: `film:${filmId}`,
          viewingDateStr: today,
          specifiedDate: "true",
          rewatch: "false",
          rating: "",
          review: "",
          containsSpoilers: "false",
          tags: "",
          liked: "false",
        },
      );
      if (ok) {
        log(`[lb-write] diary logged via /s/save-diary-entry: ${movieSlug}`);
        return true;
      }
    }

    const details = attempts
      .map((a) => `${a.name} status=${a.status} verified=${a.verified} reason=${a.reason} body="${a.body}"`)
      .join(" || ");
    throw new Error(`diary write unverified (${summarizeAttempt(attempts)}); ${details}`);
  }

  return false; // dismiss — no Letterboxd write needed
}

// ── Entry points ─────────────────────────────────────────────────────────────

