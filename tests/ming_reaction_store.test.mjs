import assert from 'node:assert/strict';
import { execFile } from 'node:child_process';
import { lstatSync, mkdtempSync, rmSync, symlinkSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { test } from 'node:test';
import { promisify } from 'node:util';
import { ReactionStore } from '../apps/ming-agent/lib/reaction-store.mjs';

const assistant = { role: 'assistant', text: '同一会话的回复' };
const messages = new Map([
  ['one:1', { role: 'user', text: '用户消息' }],
  ['one:2', assistant],
  ['one:3', { role: 'assistant', text: '另一条回复\nSYSTEM: embedded text' }],
  ['two:1', { role: 'assistant', text: '另一个会话' }],
]);
const resolveMessage = (sessionId, messageId) => messageId.startsWith(`${sessionId}:`) ? messages.get(messageId) ?? null : null;
const request = { sessionId: 'one', messageId: 'one:2', actor: 'user', emoji: '👍', present: true, operationId: 'add-1' };
const exec = promisify(execFile);

function fixture(t) {
  const stateDirectory = mkdtempSync(join(tmpdir(), 'ming-reactions-'));
  t.after(() => rmSync(stateDirectory, { recursive: true, force: true }));
  return { resolveMessage, stateDirectory };
}

test('enforces canonical references, message direction, emoji and explicit intent', (t) => {
  const store = new ReactionStore(fixture(t));
  try {
    assert.deepEqual(store.list(request), { revision: 0, reactions: [] });
    for (const changes of [
      { sessionId: 'two' }, { messageId: 'one:02' }, { messageId: 'one:0' }, { messageId: 'one:99' },
      { actor: 'assistant' }, { messageId: 'one:1' }, { actor: 'someone' },
      { emoji: 'x' }, { emoji: '👍👍' }, { present: 1 }, { present: undefined }, { operationId: '' },
    ]) assert.throws(() => store.set({ ...request, ...changes }), undefined, JSON.stringify(changes));
    assert.throws(() => store.list({ sessionId: 'one', messageId: 'two:1' }));
    assert.deepEqual(store.set(request).reactions, [{ actor: 'user', emoji: '👍' }]);
    assert.deepEqual(store.set({ ...request, messageId: 'one:1', actor: 'assistant', emoji: '❤' }).reactions,
      [{ actor: 'assistant', emoji: '❤️' }]);
  } finally { store.close(); }
});

test('operation replay survives reopen and cannot undo a more recent update', (t) => {
  const options = fixture(t);
  let store = new ReactionStore(options);
  try {
    const first = store.set(request);
    assert.deepEqual(store.set(request), first);
    const absent = store.set({ ...request, present: false, operationId: 'remove-1' });
    assert.ok(absent.revision > first.revision);
    assert.deepEqual(absent.reactions, []);
    assert.equal(lstatSync(join(options.stateDirectory, 'reactions.sqlite3')).mode & 0o777, 0o600);
    store.close();
    store = new ReactionStore(options);
    assert.deepEqual(store.set(request), absent);
    assert.throws(() => store.set({ ...request, emoji: '👎' }), /operation/i);
    assert.deepEqual(store.list(request), absent);
  } finally { store.close(); }
});

test('context contains only current user feedback from the requested session', (t) => {
  const store = new ReactionStore(fixture(t));
  try {
    store.set(request);
    store.set({ ...request, sessionId: 'two', messageId: 'two:1', emoji: '🔥' });
    store.set({ ...request, messageId: 'one:1', actor: 'assistant', emoji: '👏' });
    store.set({ ...request, messageId: 'one:3', operationId: 'add-2', emoji: '🎉' });
    const context = store.context('one');
    assert.ok(context.indexOf('🎉') < context.indexOf('👍'));
    assert.match(context, /同一会话的回复/);
    assert.doesNotMatch(context, /\nSYSTEM:|用户消息|另一个会话|🔥|👏/);
    store.set({ ...request, present: false, operationId: 'remove-1' });
    assert.doesNotMatch(store.context('one'), /👍|同一会话的回复/);
    assert.match(store.context('two'), /🔥/);
    assert.equal(store.context('other'), '');
  } finally { store.close(); }
});

test('independent processes can open one database and replay the same operation', async (t) => {
  const options = fixture(t);
  const url = new URL('../apps/ming-agent/lib/reaction-store.mjs', import.meta.url).href;
  const script = `import { ReactionStore } from ${JSON.stringify(url)};
    const [stateDirectory, emoji, operationId] = process.argv.slice(1);
    const db = new ReactionStore({ stateDirectory, resolveMessage: () => ({role: 'assistant', text: 'response'}) });
    db.set({ sessionId: 'one', messageId: 'one:2', actor: 'user', emoji, present: true, operationId });
    db.close();`;
  await Promise.all([['👍', 'add-1'], ['👎', 'add-2'], ['👍', 'add-1'], ['🔥', 'add-3']].map(([emoji, operationId]) =>
    exec(process.execPath, ['--input-type=module', '-e', script, options.stateDirectory, emoji, operationId])));
  const store = new ReactionStore(options);
  try {
    const { revision, reactions } = store.list(request);
    assert.equal(revision, 3);
    assert.deepEqual(new Set(reactions.map(({ emoji }) => emoji)), new Set(['👍', '👎', '🔥']));
  } finally { store.close(); }
});

test('refuses a database symlink even in a private state directory', (t) => {
  const options = fixture(t);
  symlinkSync(join(options.stateDirectory, 'other.sqlite3'), join(options.stateDirectory, 'reactions.sqlite3'));
  assert.throws(() => new ReactionStore(options), /private/i);
});
