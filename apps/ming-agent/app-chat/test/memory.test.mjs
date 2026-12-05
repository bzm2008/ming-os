import test from 'node:test';
import assert from 'node:assert/strict';
import { mkdtempSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { randomUUID } from 'node:crypto';
import { MemoryMarks } from '../workspace-view.mjs';

const settle = () => new Promise(resolve => setTimeout(resolve, 0));

test('memory sources follow save and delete so a message can be remembered again', async t => {
  const directory = mkdtempSync(join(tmpdir(), 'ming-memory-'));
  const previous = process.env.MING_AGENT_STATE_DIR;
  process.env.MING_AGENT_STATE_DIR = directory;
  const { MemorySettings } = await import('../../lib/memory-settings.mjs');
  const sessionId = randomUUID();
  const messages = new Map([[`${sessionId}:4`, { role: 'assistant', seq: 4, text: '周三下午三点交报告' }]]);
  const memory = new MemorySettings({
    resolveMessage: (session, id) => session === sessionId ? messages.get(id) : undefined,
    hasSession: session => session === sessionId,
  });
  t.after(() => {
    memory.close();
    if (previous === undefined) delete process.env.MING_AGENT_STATE_DIR;
    else process.env.MING_AGENT_STATE_DIR = previous;
    rmSync(directory, { recursive: true, force: true });
  });
  const messageId = `${sessionId}:4`;
  assert.deepEqual(memory.sources({ sessionId }), { messageIds: [] });
  const whole = memory.save({ sessionId, messageId });
  const part = memory.save({ sessionId, messageId, text: '三点交报告' });
  memory.save({ sessionId, text: '手动添加的记忆' });
  assert.deepEqual(memory.sources({ sessionId }), { messageIds: [messageId] });
  memory.delete({ sessionId, id: whole.id });
  assert.deepEqual(memory.sources({ sessionId }), { messageIds: [messageId] });
  memory.delete({ sessionId, id: part.id });
  assert.deepEqual(memory.sources({ sessionId }), { messageIds: [] });
  memory.save({ sessionId, messageId });
  assert.deepEqual(memory.sources({ sessionId }), { messageIds: [messageId] });
  assert.throws(() => memory.sources({ sessionId: randomUUID() }), /未找到此会话/);
});

test('memory marks show the current state and update after a refresh', async () => {
  let saved = new Set(['s:1']);
  let loads = 0;
  const marks = new MemoryMarks(async () => { loads++; return { messageIds: [...saved] }; });
  const first = [];
  const second = [];
  marks.watch('s', 's:1', value => first.push(value));
  marks.watch('s', 's:2', value => second.push(value));
  await settle();
  assert.deepEqual(first, [false, true]);
  assert.deepEqual(second, [false, false]);
  assert.equal(loads, 1);
  saved = new Set();
  marks.refresh('s');
  await settle();
  assert.deepEqual(first, [false, true, false]);
  assert.equal(loads, 2);
  const later = [];
  marks.watch('s', 's:1', value => later.push(value));
  await settle();
  assert.deepEqual(later, [false, false]);
  assert.equal(loads, 2);
});

test('memory marks ignore stale answers, other sessions and removed watchers', async () => {
  const answers = [];
  const marks = new MemoryMarks(sessionId => new Promise(resolve => answers.push({ sessionId, resolve })));
  const shown = [];
  const other = [];
  marks.watch('s', 's:1', value => shown.push(value));
  const stop = marks.watch('t', 't:1', value => other.push(value));
  await settle();
  marks.refresh('s');
  await settle();
  const [stale, , fresh] = answers;
  fresh.resolve({ messageIds: [] });
  await settle();
  stale.resolve({ messageIds: ['s:1'] });
  await settle();
  assert.deepEqual(shown, [false, false]);
  stop();
  answers[1].resolve({ messageIds: ['t:1'] });
  await settle();
  assert.deepEqual(other, [false]);
});

test('memory marks retry after a failed load', async () => {
  let fail = true;
  const marks = new MemoryMarks(async () => {
    if (fail) throw new Error('offline');
    return { messageIds: ['s:1'] };
  });
  const shown = [];
  marks.watch('s', 's:1', value => shown.push(value));
  await settle();
  assert.deepEqual(shown, [false]);
  fail = false;
  marks.refresh();
  await settle();
  assert.deepEqual(shown, [false, true]);
});
