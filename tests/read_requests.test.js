import test from 'node:test';
import assert from 'node:assert/strict';
import { createReadLane } from '../src/web/read-requests.js';

function deferred() {
  let resolve;
  const promise = new Promise((r) => { resolve = r; });
  return { promise, resolve };
}

test('same key joins the active read', async () => {
  const lane = createReadLane();
  let calls = 0;
  const read = async () => { calls += 1; return 'ok'; };
  const first = lane.run('catalog', read);
  const joined = lane.run('catalog', read);
  assert.equal(joined, first);
  assert.equal(await first, 'ok');
  assert.equal(calls, 1);
});

test('a new key cancels the previous read and current() guards responses', async () => {
  const lane = createReadLane();
  const gate = deferred();
  let firstCurrent = null;
  const first = lane.run('a', async ({ signal, current }) => {
    firstCurrent = current;
    await gate.promise;
    return { aborted: signal.aborted, current: current() };
  });
  const second = lane.run('b', async () => 'b-result');
  assert.equal(await second, 'b-result');
  gate.resolve();
  assert.deepEqual(await first, { aborted: true, current: false });
  assert.equal(firstCurrent(), false);
});

test('active read clears itself after success', async () => {
  const lane = createReadLane();
  await lane.run('x', async () => 1);
  const result = await lane.run('x', async () => 2);
  assert.equal(result, 2);
});

test('cancel aborts without rejecting outside the read', async () => {
  const lane = createReadLane();
  let aborted = false;
  const promise = lane.run('x', async ({ signal }) => {
    await new Promise((resolve) => setTimeout(resolve, 5));
    aborted = signal.aborted;
    return aborted;
  });
  lane.cancel();
  assert.equal(await promise, true);
  assert.equal(aborted, true);
});
