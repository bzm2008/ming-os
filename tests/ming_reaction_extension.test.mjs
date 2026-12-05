import assert from 'node:assert/strict';
import { EventEmitter } from 'node:events';
import { test } from 'node:test';
import reactions from '../apps/ming-agent/.pi/extensions/ming-reactions.ts';

const sessionId = 'a1000000-0000-0000-0000-000000000001';
const runId = 'a1000000-0000-0000-0000-000000000002';
const model = { model: { provider: 'ming-sca' } };

function setup(t, worker) {
  const args = [...process.argv];
  const old = { sessionId: process.env.MING_AGENT_DESKTOP_SESSION, runId: process.env.MING_AGENT_DESKTOP_RUN };
  process.argv[2] = worker ? '--desktop-worker' : '--print';
  process.env.MING_AGENT_DESKTOP_SESSION = sessionId;
  process.env.MING_AGENT_DESKTOP_RUN = runId;
  t.after(() => {
    process.argv.splice(0, process.argv.length, ...args);
    for (const [key, value] of [['SESSION', old.sessionId], ['RUN', old.runId]]) {
      if (value === undefined) delete process.env[`MING_AGENT_DESKTOP_${key}`];
      else process.env[`MING_AGENT_DESKTOP_${key}`] = value;
    }
  });
  const events = new EventEmitter();
  const sent = [];
  events.on('ming:reaction', payload => sent.push(payload));
  const tools = [];
  reactions({ events, registerTool: tool => tools.push(tool) });
  return { events, tools, sent };
}

test('only the root desktop invocation registers the tool', (t) => {
  assert.deepEqual(setup(t, false).tools, []);
});

test('requires a trusted, exact current message ID and the internal model', async (t) => {
  const { events, tools: [tool], sent } = setup(t, true);
  const messageId = `${sessionId}:3`;
  const args = { messageId, emoji: '👍' };
  assert.equal(tool.name, 'react_to_message');
  await assert.rejects(tool.execute('call', args, undefined, undefined, model));
  events.emit('ming:reaction-source', { messageId });
  await assert.rejects(tool.execute('call', { ...args, messageId: `${sessionId}:2` }, undefined, undefined, model));
  await assert.rejects(tool.execute('call', { ...args, emoji: 'not emoji' }, undefined, undefined, model));
  await assert.rejects(tool.execute('call', args, undefined, undefined, { model: { provider: 'external' } }));
  await assert.rejects(tool.execute('call', args, AbortSignal.abort(), undefined, model));
  assert.deepEqual(sent, []);
  await tool.execute('call', args, undefined, undefined, model);
  assert.deepEqual(sent, [{ ...args, present: true }]);
  events.emit('ming:reaction-source', { messageId: null });
  await assert.rejects(tool.execute('call', args, undefined, undefined, model));
});
