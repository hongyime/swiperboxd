import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import vm from "node:vm";

// extension/common.js is a classic script (importScripts / <script>), so evaluate
// it as one. It runs in this global scope (not a sandbox) so mutation-testing
// instrumentation can see which mutant is active.
vm.runInThisContext(readFileSync(new URL("../extension/common.js", import.meta.url), "utf8"));
const { normalizeApiBase, stripTags, decodeEntities } = globalThis;

function expectAll(fn, cases) {
  for (const [args, expected] of cases) {
    assert.equal(fn(...args), expected, `${fn.name}(${JSON.stringify(args)})`);
  }
}

test("normalizeApiBase keeps only scheme and host", () => {
  expectAll(normalizeApiBase, [
    [["https://swiperboxd.vercel.app/"], "https://swiperboxd.vercel.app"],
    [["  https://example.com:8443/api/x  "], "https://example.com:8443"],
    [["http://localhost:8000"], "http://localhost:8000"],
  ]);
});

test("normalizeApiBase falls back to the default or given base when empty", () => {
  expectAll(normalizeApiBase, [
    [[""], "https://swiperboxd.vercel.app"],
    [[null], "https://swiperboxd.vercel.app"],
    [[undefined, "https://fallback.test/"], "https://fallback.test"],
  ]);
});

test("normalizeApiBase rejects non-http schemes and invalid URLs", () => {
  expectAll(normalizeApiBase, [
    [["javascript:alert(1)"], null],
    [["ftp://example.com"], null],
    [["file:///etc/passwd"], null],
    [["not a url"], null],
  ]);
});

test("normalizeApiBase rejects direct Supabase hosts in any case", () => {
  expectAll(normalizeApiBase, [
    [["https://abc.supabase.co"], null],
    [["https://ABC.Supabase.CO/rest/v1"], null],
    [["https://supabase.co"], null],
    [["https://notsupabase.com"], "https://notsupabase.com"],
    [["https://supabase.co.evil.test"], "https://supabase.co.evil.test"],
  ]);
});

test("stripTags removes tags and cannot reassemble nested ones", () => {
  expectAll(stripTags, [
    [["<b>Best</b> <i>Picture</i>"], "Best Picture"],
    [["<<b>script>alert(1)<</b>/script>"], "script>alert(1)/script>"],
    [["<scr<b>ipt>x"], "ipt>x"],
    [["a<br/>b"], "ab"],
    [["<>x"], "x"],
  ]);
});

test("stripTags collapses whitespace and handles empty input", () => {
  expectAll(stripTags, [
    [["  one \n\t two   "], "one two"],
    [[""], ""],
    [[null], ""],
    [[undefined], ""],
  ]);
});

test("decodeEntities decodes each supported entity", () => {
  expectAll(decodeEntities, [
    [["&quot;a&quot;"], '"a"'],
    [["it&#39;s it&#039;s"], "it's it's"],
    [["&lt;tag&gt;"], "<tag>"],
    [["Tom &amp; Jerry"], "Tom & Jerry"],
    [['{&quot;lid&quot;:&quot;x&quot;}'], '{"lid":"x"}'],
  ]);
});

test("decodeEntities never double-decodes", () => {
  expectAll(decodeEntities, [
    [["&amp;quot;"], "&quot;"],
    [["&amp;#039;"], "&#039;"],
    [["&amp;lt;"], "&lt;"],
    [["&amp;amp;"], "&amp;"],
  ]);
});

test("decodeEntities handles empty input", () => {
  expectAll(decodeEntities, [[[""], ""], [[null], ""]]);
});
