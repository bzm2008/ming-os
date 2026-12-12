import assert from 'node:assert/strict';
import { test } from 'node:test';
import { watchSystemAccount } from '../../lib/system-account.mjs';

test('system account monitor distinguishes sign-in, switch, logout and an unavailable keyring', async () => {
  const transitions = [];
  let state;
  const monitor = watchSystemAccount(async () => {
    if (!state) throw new Error('keyring locked');
    return state;
  }, (...change) => transitions.push(change));
  assert.equal(await monitor.check(), undefined);
  state = {loggedIn: false};
  assert.equal(await monitor.check(), false);
  assert.deepEqual(transitions, []);
  state = {loggedIn: true, revision: 'first'};
  assert.equal(await monitor.check(), true);
  state = null;
  assert.equal(await monitor.check(), undefined);
  state = {loggedIn: true, revision: 'first'};
  assert.equal(await monitor.check(), true);
  state = {loggedIn: true, revision: 'second'};
  await monitor.check();
  state = {loggedIn: false};
  await monitor.check();
  assert.deepEqual(transitions, [[true, false], [true, true], [false, true]]);
});

test('concurrent account checks share one local query and emit one transition', async () => {
  let calls = 0;
  let resolve;
  const transitions = [];
  const monitor = watchSystemAccount(() => {
    calls++;
    return new Promise(done => { resolve = done; });
  }, (...change) => transitions.push(change));
  const first = monitor.check();
  const other = monitor.check();
  assert.equal(calls, 1);
  resolve({loggedIn: true, revision: 'existing'});
  assert.deepEqual(await Promise.all([first, other]), [true, true]);
  assert.deepEqual(transitions, []);
});
