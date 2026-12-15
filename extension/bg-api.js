// bg-api.js — Swiperboxd API client and extension registration.
/* exported apiDelete, apiPost, registerExtension, reportStatus */
async function apiPost(cfg, endpoint, body) {
  const safeBase = normalizeApiBase(cfg.apiBase);
  if (!safeBase) throw new Error("Invalid API base — use your backend URL, not a Supabase endpoint.");
  const url = `${safeBase}${endpoint}`;
  const res = await fetchWithRetry(url, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      ...(cfg.sessionToken ? { "X-Session-Token": cfg.sessionToken } : {}),
    },
    body: JSON.stringify(body),
  });
  if (!res.ok) {
    const txt = await res.text().catch(() => "");
    const err = new Error(`${endpoint} → ${res.status}: ${txt.slice(0, 200)}`);
    err.status = res.status;
    throw err;
  }
  return await res.json().catch(() => ({}));
}

async function apiDelete(cfg, endpoint) {
  const safeBase = normalizeApiBase(cfg.apiBase);
  if (!safeBase) throw new Error("Invalid API base — use your backend URL, not a Supabase endpoint.");
  const url = `${safeBase}${endpoint}`;
  const res = await fetchWithRetry(url, {
    method: "DELETE",
    headers: {
      "Content-Type": "application/json",
      ...(cfg.sessionToken ? { "X-Session-Token": cfg.sessionToken } : {}),
    },
  });
  if (!res.ok) {
    const txt = await res.text().catch(() => "");
    const err = new Error(`${endpoint} → ${res.status}: ${txt.slice(0, 200)}`);
    err.status = res.status;
    throw err;
  }
  return await res.json().catch(() => ({}));
}

async function registerExtension({ apiBase } = {}) {
  const cookie = await getLetterboxdCookie();
  if (!cookie) throw new Error("Not signed in to Letterboxd — sign in at letterboxd.com first.");

  // Extract username from Letterboxd directly from the browser to bypass backend Vercel IP blocks
  let lbUsername = null;
  try {
    const lbRes = await fetchWithRetry(`${LB_BASE}/settings/`, { credentials: "include" });
    const lbHtml = await lbRes.text();
    
    const patterns = [
      /data-owner="([a-zA-Z0-9_-]+)"/,
      /data-current-user="([a-zA-Z0-9_-]+)"/,
      /data-username="([a-zA-Z0-9_-]+)"/,
      /<a[^>]+class="[^"]*navitem[^"]*account[^"]*"[^>]+href="\/([a-zA-Z0-9_-]+)\/"/,
      /href="\/([a-zA-Z0-9_-]+)\/settings\/"/
    ];
    
    for (const p of patterns) {
      const match = lbHtml.match(p);
      if (match && match[1]) {
        lbUsername = match[1];
        break;
      }
    }
    
    if (!lbUsername) {
      throw new Error("Could not find signed-in username in Letterboxd HTML.");
    }
  } catch (e) {
    throw new Error(`Failed to verify Letterboxd session locally: ${e.message}`, { cause: e });
  }

  const base = normalizeApiBase(apiBase || DEFAULT_API_BASE);
  if (!base) throw new Error("Invalid API base — Supabase endpoints are not allowed.");
  const res = await fetchWithRetry(`${base}/api/extension/register`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ letterboxd_session_cookie: cookie, username: lbUsername }),
  });
  if (!res.ok) {
    const txt = await res.text().catch(() => "");
    throw new Error(`register ${res.status}: ${txt.slice(0, 300)}`);
  }
  const data = await res.json();
  await chrome.storage.local.set({
    apiBase: data.api_base || base,
    username: data.username,
    sessionToken: data.session_token,
  });
  return { username: data.username, apiBase: data.api_base || base };
}

async function reportStatus(cfg, phase, extras = {}) {
  if (!cfg.username || !cfg.sessionToken) return;
  try {
    await apiPost(cfg, "/api/extension/sync-status", { user_id: cfg.username, phase, ...extras });
  } catch (e) {
    console.warn("[swiperboxd-ext] sync-status push failed:", e);
  }
}

// ── Public list discovery (popular lists) ────────────────────────────────────

