import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import vm from "node:vm";

// extension/common.js is a classic script (importScripts / <script>), so evaluate
// it as one. It runs in this global scope (not a sandbox) so mutation-testing
// instrumentation can see which mutant is active.
vm.runInThisContext(readFileSync(new URL("../extension/common.js", import.meta.url), "utf8"));
const { normalizeApiBase, stripTags, decodeEntities } = globalThis;

test("normalizeApiBase keeps scheme and host, dropping path and trailing slash", () => {
  assert.equal(normalizeApiBase("https://swiperboxd.vercel.app/"), "https://swiperboxd.vercel.app");
  assert.equal(normalizeApiBase("  https://example.com:8443/api/x  "), "https://example.com:8443");
  assert.equal(normalizeApiBase("http://localhost:8000"), "http://localhost:8000");
});

test("normalizeApiBase falls back to the default or given base when empty", () => {
  assert.equal(normalizeApiBase(""), "https://swiperboxd.vercel.app");
  assert.equal(normalizeApiBase(null), "https://swiperboxd.vercel.app");
  assert.equal(normalizeApiBase(undefined, "https://fallback.test/"), "https://fallback.test");
});

test("normalizeApiBase rejects non-http schemes and invalid URLs", () => {
  assert.equal(normalizeApiBase("javascript:alert(1)"), null);
  assert.equal(normalizeApiBase("ftp://example.com"), null);
  assert.equal(normalizeApiBase("file:///etc/passwd"), null);
  assert.equal(normalizeApiBase("not a url"), null);
});

test("normalizeApiBase rejects direct Supabase hosts in any case", () => {
  assert.equal(normalizeApiBase("https://abc.supabase.co"), null);
  assert.equal(normalizeApiBase("https://ABC.Supabase.CO/rest/v1"), null);
  assert.equal(normalizeApiBase("https://supabase.co"), null);
  assert.equal(normalizeApiBase("https://notsupabase.com"), "https://notsupabase.com");
  assert.equal(normalizeApiBase("https://supabase.co.evil.test"), "https://supabase.co.evil.test");
});

test("stripTags removes tags, including nested remnants", () => {
  assert.equal(stripTags("<b>Best</b> <i>Picture</i>"), "Best Picture");
  const nested = stripTags("<<b>script>alert(1)<</b>/script>");
  assert.equal(nested, "script>alert(1)/script>");
  assert.ok(!nested.includes("<"));
  assert.equal(stripTags("<scr<b>ipt>x"), "ipt>x");
  assert.equal(stripTags("a<br/>b"), "ab");
  assert.equal(stripTags("<>x"), "x");
});

test("stripTags collapses whitespace and handles empty input", () => {
  assert.equal(stripTags("  one \n\t two   "), "one two");
  assert.equal(stripTags(""), "");
  assert.equal(stripTags(null), "");
  assert.equal(stripTags(undefined), "");
});

test("decodeEntities decodes each supported entity", () => {
  assert.equal(decodeEntities("&quot;a&quot;"), '"a"');
  assert.equal(decodeEntities("it&#39;s it&#039;s"), "it's it's");
  assert.equal(decodeEntities("&lt;tag&gt;"), "<tag>");
  assert.equal(decodeEntities("Tom &amp; Jerry"), "Tom & Jerry");
  assert.equal(decodeEntities('{&quot;lid&quot;:&quot;x&quot;}'), '{"lid":"x"}');
});

test("decodeEntities never double-decodes", () => {
  assert.equal(decodeEntities("&amp;quot;"), "&quot;");
  assert.equal(decodeEntities("&amp;#039;"), "&#039;");
  assert.equal(decodeEntities("&amp;lt;"), "&lt;");
  assert.equal(decodeEntities("&amp;amp;"), "&amp;");
});

test("decodeEntities handles empty input", () => {
  assert.equal(decodeEntities(""), "");
  assert.equal(decodeEntities(null), "");
});
