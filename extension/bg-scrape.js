// bg-scrape.js — Letterboxd page fetching and HTML parsing.
/* exported detectTotalPages, extractSlugsFromHtml, fetchLetterboxdPage, fetchWithRetry, parseMovieFromHtml */
async function fetchWithRetry(url, opts = {}, maxAttempts = 3) {
  let lastErr;
  for (let attempt = 1; attempt <= maxAttempts; attempt++) {
    try {
      const res = await fetch(url, opts);
      if (res.status === 429 || res.status >= 500) {
        lastErr = new Error(`http ${res.status}`);
      } else {
        return res;
      }
    } catch (e) {
      lastErr = e;
      log(`[fetch-retry] attempt ${attempt}/${maxAttempts} failed: ${e.message} url=${url.slice(0, 80)}`);
    }
    if (attempt < maxAttempts) {
      const backoff = 400 * Math.pow(2, attempt - 1) + Math.random() * 300;
      log(`[fetch-retry] backing off ${Math.round(backoff)}ms before attempt ${attempt + 1}`);
      await sleep(backoff);
    }
  }
  throw lastErr || new Error("fetchWithRetry failed");
}

// ── Letterboxd page fetching ────────────────────────────────────────────────

async function fetchLetterboxdPage(path) {
  const url = path.startsWith("http") ? path : `${LB_BASE}${path}`;
  const controller = new AbortController();
  const timeoutId = setTimeout(() => controller.abort(), 20000); // 20s timeout
  try {
    const res = await fetchWithRetry(url, {
      credentials: "include",
      headers: {
        "Accept": "text/html",
        "User-Agent": navigator.userAgent,
      },
      signal: controller.signal,
    });
    if (!res.ok) throw new Error(`letterboxd ${res.status} on ${path}`);
    return await res.text();
  } finally {
    clearTimeout(timeoutId);
  }
}

function extractSlugsFromHtml(html) {
  // Mirror _extract_film_slugs in src/api/providers/letterboxd.py
  const slugs = [];
  const seen = new Set();
  const add = (s) => { if (s && !seen.has(s)) { seen.add(s); slugs.push(s); } };
  let m;

  // Strategy 1: react-component data-item-slug (2024+ poster grid)
  const re1 = /data-item-slug="([^"]+)"/g;
  while ((m = re1.exec(html)) !== null) add(m[1]);

  // Strategy 2: film-poster data-film-slug (older poster grid)
  const re2 = /data-film-slug="([^"]+)"/g;
  while ((m = re2.exec(html)) !== null) add(m[1]);

  // Strategy 3: diary table — <td class="td-film-details"><a href="/film/<slug>/...">
  const re3 = /class="[^"]*td-film-details[^"]*"[^>]*>[\s\S]*?href="\/film\/([a-z0-9][a-z0-9-]*)(?:\/[^"]*)?"[^>]*>/g;
  while ((m = re3.exec(html)) !== null) add(m[1]);

  // Strategy 4: generic /film/<slug>/ hrefs — only if nothing found yet
  if (slugs.length === 0) {
    const re4 = /href="\/film\/([a-z0-9][a-z0-9-]*)\/?"/g;
    while ((m = re4.exec(html)) !== null) add(m[1]);
  }

  return slugs;
}

function detectTotalPages(html) {
  const matches = [...html.matchAll(/class="paginate-page[^"]*"[^>]*>\s*<[^>]*>(\d+)/g)];
  if (matches.length === 0) return null;
  const nums = matches.map((m) => parseInt(m[1], 10)).filter(Number.isFinite);
  return nums.length ? Math.max(...nums) : null;
}

// ── Movie metadata parsing ──────────────────────────────────────────────────

function parseMovieFromHtml(slug, html) {
  const movie = {
    slug,
    title: "",
    poster_url: "",
    rating: 0,
    popularity: 0,
    genres: [],
    synopsis: "",
    cast: [],
    year: null,
    director: null,
  };

  // JSON-LD primary
  const ldMatches = [...html.matchAll(/<script[^>]+type="application\/ld\+json"[^>]*>([\s\S]*?)<\/script>/g)];
  let ld = null;
  for (const m of ldMatches) {
    const raw = m[1].replace(/\/\*[\s\S]*?\*\//g, "").trim();
    try {
      ld = JSON.parse(raw);
      break;
    } catch { /* try next */ }
  }
  if (ld) {
    movie.title = ld.name || "";
    movie.poster_url = ld.image || "";
    if (ld.aggregateRating) {
      movie.rating = parseFloat(ld.aggregateRating.ratingValue || 0) || 0;
      movie.popularity = parseInt(ld.aggregateRating.ratingCount || 0, 10) || 0;
    }
    if (Array.isArray(ld.genre)) movie.genres = ld.genre.map(String);
    else if (typeof ld.genre === "string") movie.genres = [ld.genre];
    movie.synopsis = ld.description || "";
    const actors = ld.actors || ld.actor || [];
    if (Array.isArray(actors)) {
      movie.cast = actors.slice(0, 5).filter((a) => a && a.name).map((a) => a.name);
    }
    // Director: directors or director field
    const directors = ld.directors || ld.director || [];
    if (Array.isArray(directors) && directors.length) {
      movie.director = directors[0]?.name || null;
    } else if (directors && directors.name) {
      movie.director = directors.name;
    }
    // Year from releasedEvent.startDate
    if (ld.releasedEvent && ld.releasedEvent[0] && ld.releasedEvent[0].startDate) {
      const y = parseInt(String(ld.releasedEvent[0].startDate).slice(0, 4), 10);
      if (Number.isFinite(y)) movie.year = y;
    }
  }

  // HTML fallbacks
  if (!movie.title) {
    const h1 = html.match(/<h1[^>]*class="[^"]*primaryname[^"]*"[^>]*>([\s\S]*?)<\/h1>/)
      || html.match(/<h1[^>]*class="[^"]*headline-1[^"]*"[^>]*>([\s\S]*?)<\/h1>/);
    if (h1) movie.title = stripTags(h1[1]);
  }
  if (!movie.synopsis) {
    const metaDesc = html.match(/<meta[^>]+name="description"[^>]+content="([^"]+)"/i);
    const ogDesc = html.match(/<meta[^>]+property="og:description"[^>]+content="([^"]+)"/i);
    let desc = (ogDesc && ogDesc[1]) || (metaDesc && metaDesc[1]) || "";
    // Remove boilerplate "Directed by..." prefix if present
    movie.synopsis = desc.replace(/^[^.]+\.\s*Synopsis\s*/i, "").trim();
  }
  if (!movie.poster_url) {
    const og = html.match(/<meta[^>]+property="og:image"[^>]+content="([^"]+)"/);
    if (og) movie.poster_url = og[1];
  }
  if (!movie.genres.length) {
    const genreRe = /<a[^>]+href="\/films\/genre\/[^"]+\/"[^>]*>([^<]+)<\/a>/g;
    const genres = [];
    let gm;
    while ((gm = genreRe.exec(html)) !== null) genres.push(gm[1].trim());
    if (genres.length) movie.genres = [...new Set(genres)];
  }
  if (movie.year === null) {
    const ym = html.match(/<a[^>]+href="\/films\/year\/(\d{4})\/"/);
    if (ym) movie.year = parseInt(ym[1], 10);
  }
  return movie;
}

// ── API ──────────────────────────────────────────────────────────────────────

