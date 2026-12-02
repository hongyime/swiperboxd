import test from 'node:test';
import assert from 'node:assert/strict';
import fc from 'fast-check';

import {
  createProgressState,
  createSyncQueueStore,
  getIngestPollingState,
  parseLetterboxdCsv,
  parseLetterboxdZip,
  slugifyTitle,
} from '../src/web/state.js';

const slugArb = fc.array(fc.constantFrom(...'abcdefghijklmnopqrstuvwxyz0123456789-'), { minLength: 1, maxLength: 12 })
  .map((chars) => chars.join(''));

test('slugifyTitle output is normalized and idempotent', () => {
  fc.assert(fc.property(fc.string({ maxLength: 80 }), (value) => {
    const once = slugifyTitle(value);
    assert.match(once, /^[a-z0-9-]*$/);
    assert.equal(slugifyTitle(once), once);
  }), { numRuns: 100 });
});

test('parseLetterboxdCsv returns unique slugs in input order', () => {
  fc.assert(fc.property(
    fc.array(slugArb, { maxLength: 10 }),
    (slugs) => {
      const csv = 'Name,Letterboxd URI\n' + slugs
        .map((slug, index) => `"Film ${index}",https://letterboxd.com/film/${slug}/\n`)
        .join('');
      assert.deepEqual(parseLetterboxdCsv(csv), [...new Set(slugs.map((slug) => slug.trim()))]);
    },
  ), { numRuns: 100 });
});

test('createProgressState clamps every integer to 0..100', () => {
  fc.assert(fc.property(fc.integer(), (value) => {
    const result = createProgressState().update(value);
    assert.ok(result >= 0 && result <= 100);
  }), { numRuns: 100 });
});

test('getIngestPollingState maps progress into a known status', () => {
  fc.assert(fc.property(fc.integer(), (value) => {
    const status = getIngestPollingState(value).status;
    assert.ok(['completed', 'failed', 'pending'].includes(status));
  }), { numRuns: 100 });
});

test('sync queue dedupes by action and slug without exceeding the cap', () => {
  fc.assert(fc.property(
    fc.array(fc.tuple(fc.constantFrom('watchlist', 'log'), slugArb), { maxLength: 60 }),
    (items) => {
      const storage = {
        data: {},
        getItem(key) { return this.data[key] || null; },
        setItem(key, value) { this.data[key] = value; },
      };
      const queue = createSyncQueueStore('prop.queue', storage);
      for (const [action, slug] of items) queue.enqueue({ action, slug });
      const expected = new Map(items.map(([action, slug]) => [`${action}:${slug}`, { action, slug }]));
      assert.equal(queue.size(), expected.size);
      assert.ok(queue.size() <= 500);
    },
  ), { numRuns: 100 });
});

test('parseLetterboxdZip returns an array without throwing on arbitrary bytes', async () => {
  await fc.assert(fc.asyncProperty(fc.uint8Array({ maxLength: 128 }), async (bytes) => {
    const result = await parseLetterboxdZip(bytes.buffer);
    assert.ok(Array.isArray(result));
  }), { numRuns: 50 });
});
