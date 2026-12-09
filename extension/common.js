/* exported normalizeApiBase, stripTags, decodeEntities */
// Shared extension helpers used by background + popup.

function normalizeApiBase(raw, fallbackBase = "https://swiperboxd.vercel.app") {
  try {
    // URL() trims surrounding whitespace; only scheme and host are kept below.
    const u = new URL(String(raw || fallbackBase));
    const host = u.hostname.toLowerCase();
    if (!["http:", "https:"].includes(u.protocol)) return null;
    // Prevent direct Supabase endpoints from being configured in the extension.
    if (host.endsWith(".supabase.co") || host === "supabase.co") return null;
    return `${u.protocol}//${u.host}`;
  } catch {
    return null;
  }
}

// Remove HTML tags, then collapse whitespace. One pass is complete: each match
// runs from the leftmost "<" to the next ">", swallowing any "<" in between, so
// nested input like "<<b>script>" cannot reassemble a tag.
function stripTags(s) {
  return String(s || "").replace(/<[^>]*>/g, "").replace(/\s+/g, " ").trim();
}

// Decode the HTML entities Letterboxd emits in attributes. "&amp;" is decoded
// last so "&amp;quot;" stays the literal text "&quot;" (no double decoding).
function decodeEntities(s) {
  return String(s || "")
    .replace(/&quot;/g, '"')
    .replace(/&#0?39;/g, "'")
    .replace(/&lt;/g, "<")
    .replace(/&gt;/g, ">")
    .replace(/&amp;/g, "&");
}
