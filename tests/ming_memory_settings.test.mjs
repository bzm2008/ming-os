import assert from 'node:assert/strict';
import { on, once } from 'node:events';
import { chmod, mkdir, mkdtemp, rm } from 'node:fs/promises';
import { createServer } from 'node:http';
import { join } from 'node:path';
import test from 'node:test';
import { DesktopController } from '../apps/ming-agent/lib/desktop-controller.mjs';
import { attachWorkspace } from '../apps/ming-agent/lib/workspace-runtime.mjs';

test('explicit memory is editable, scoped, budgeted and visible in the actual Pi prompt', {timeout: 30_000}, async () => {
  const state = await mkdtemp('/tmp/ming-memory-');
  const sessionRuntime = await mkdtemp('/tmp/ming-memory-runtime-');
  const previousState = process.env.MING_AGENT_STATE_DIR;
  const previousRuntime = process.env.XDG_RUNTIME_DIR;
  Object.assign(process.env, {MING_AGENT_STATE_DIR: state, XDG_RUNTIME_DIR: sessionRuntime});
  const requests = [];
  const broker = createServer(async (request, response) => {
    const chunks = [];
    for await (const chunk of request) chunks.push(chunk);
    const {messages, model} = JSON.parse(Buffer.concat(chunks));
    requests.push(messages);
    const chunk = (content, finish_reason = null) => 'data: ' + JSON.stringify({id: 'memory-fixture', model,
      object: 'chat.completion.chunk', choices: [{index: 0, delta: {role: 'assistant', content}, finish_reason}]}) + '\n\n';
    response.writeHead(200, {'content-type': 'text/event-stream'});
    response.end(chunk('A source message with a selected phrase.') + chunk('', 'stop') + 'data: [DONE]\n\n');
  });
  let runtime;
  let controller;
  const open = () => {
    controller = new DesktopController();
    runtime = attachWorkspace(controller);
  };
  const invoke = (action, payload) => runtime.memorySettings(action, payload);
  const prompts = () => requests.at(-1).filter(({role}) => role === 'system').map(({content}) => content).join('\n');
  const ask = async (sessionId, statement) => {
    const events = on(controller, 'event', {signal: AbortSignal.timeout(12_000)});
    try {
      const {runId} = controller.send(sessionId, statement);
      let messageId;
      for await (const [event] of events) {
        if (event.sessionId !== sessionId || event.runId !== runId) continue;
        if (event.kind === 'text') messageId ??= event.messageId;
        if (event.kind !== 'end') continue;
        assert.equal(event.status, 'completed');
        assert.ok(messageId);
        return messageId;
      }
      throw new Error('Pi reply did not settle.');
    } finally { await events.return(); }
  };
  try {
    const brokerDir = join(sessionRuntime, 'ming-ai');
    await mkdir(brokerDir, {mode: 0o700});
    const socket = join(brokerDir, 'sca.sock');
    broker.listen(socket);
    await once(broker, 'listening');
    await chmod(socket, 0o600);
    open();
    const main = runtime.workspace.mainId();
    const messageId = await ask(main, 'Customer prompt');
    const side = runtime.workspace.openSide({sessionId: main, messageId}).id;
    const {id} = invoke('memory.save', {sessionId: main, messageId, text: 'selected phrase'});
    assert.throws(() => invoke('memory.save', {sessionId: main, messageId, text: 'forged selection'}));
    assert.throws(() => invoke('memory.save', {sessionId: side, messageId, text: 'selected phrase'}));
    invoke('memory.update', {sessionId: main, id, text: 'MUTABLE-MEMORY 玻璃海'});
    assert.equal(invoke('memory.list', {sessionId: main, query: 'mutable-memory'})[0].sourceMessageId, messageId);
    assert.deepEqual(invoke('memory.list', {sessionId: side}), []);
    assert.throws(() => invoke('memory.update', {sessionId: side, id, text: 'overwrite'}));
    assert.deepEqual(invoke('memory.delete', {sessionId: side, id}), {deleted: false});
    assert.deepEqual(invoke('settings.get', {sessionId: side}), {
      global: {memoryEnabled: true, memoryBudget: 2400}, session: {}, effective: {memoryEnabled: true, memoryBudget: 2400},
    });
    invoke('settings.set', {scope: 'global', patch: {memoryBudget: 220}});
    invoke('settings.set', {scope: 'session', sessionId: side, patch: {memoryEnabled: false}});
    assert.throws(() => invoke('settings.set', {scope: 'session', sessionId: main, patch: {memoryEnabled: null, networkEnabled: true}}));
    await runtime.close();
    open();
    assert.equal(invoke('memory.list', {sessionId: main})[0].text, 'MUTABLE-MEMORY 玻璃海');
    assert.deepEqual(invoke('settings.get', {sessionId: side}).effective, {memoryEnabled: false, memoryBudget: 220});
    await ask(main, 'Prompt after restart');
    assert.match(prompts(), /MUTABLE-MEMORY 玻璃海/);
    assert.ok(!requests.at(-1).some(({role, content}) => role === 'user' && JSON.stringify(content).includes('MUTABLE-MEMORY')));
    invoke('settings.set', {scope: 'session', sessionId: side, patch: {memoryEnabled: null, memoryBudget: null}});
    await ask(side, 'Side still receives selected anchor only');
    assert.match(prompts(), /selected phrase/);
    assert.doesNotMatch(prompts(), /MUTABLE-MEMORY/);
    invoke('memory.save', {sessionId: main, text: '字'.repeat(1000) + 'OVERFLOW-MARKER'});
    await ask(main, 'Apply budget');
    assert.doesNotMatch(prompts(), /OVERFLOW-MARKER/);
    invoke('settings.set', {scope: 'global', patch: {memoryEnabled: false}});
    await ask(main, 'Injection is off');
    assert.doesNotMatch(prompts(), /MUTABLE-MEMORY/);
    assert.equal(invoke('memory.list', {sessionId: main}).length, 2);
    invoke('settings.set', {scope: 'session', sessionId: main, patch: {memoryEnabled: true}});
    assert.deepEqual(invoke('memory.delete', {sessionId: main, id}), {deleted: true});
    await ask(main, 'Removal applies to subsequent inference');
    assert.doesNotMatch(prompts(), /MUTABLE-MEMORY/);
    assert.deepEqual(invoke('memory.list', {sessionId: main, query: 'mutable-memory'}), []);
  } finally {
    await runtime?.close();
    broker.closeAllConnections();
    if (broker.listening) await new Promise(resolve => broker.close(resolve));
    if (previousState === undefined) delete process.env.MING_AGENT_STATE_DIR;
    else process.env.MING_AGENT_STATE_DIR = previousState;
    if (previousRuntime === undefined) delete process.env.XDG_RUNTIME_DIR;
    else process.env.XDG_RUNTIME_DIR = previousRuntime;
    await Promise.all([state, sessionRuntime].map(path => rm(path, {recursive: true, force: true})));
  }
});
