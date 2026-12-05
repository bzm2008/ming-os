import assert from 'node:assert/strict';
import { on, once } from 'node:events';
import { chmod, mkdir, mkdtemp, rm, writeFile } from 'node:fs/promises';
import { createServer } from 'node:http';
import { join } from 'node:path';
import { test } from 'node:test';
import { DesktopController } from '../apps/ming-agent/lib/desktop-controller.mjs';
import { attachWorkspace } from '../apps/ming-agent/lib/workspace-runtime.mjs';

async function run(controller, sessionId, text) {
  const incoming = on(controller, 'event', { signal: AbortSignal.timeout(12_000) });
  const events = [];
  try {
    const { runId } = controller.send(sessionId, text);
    for await (const [event] of incoming) {
      if (event.runId !== runId || event.sessionId !== sessionId) continue;
      events.push(event);
      if (event.kind === 'end') {
        assert.equal(event.status, 'completed', JSON.stringify(events));
        return events;
      }
    }
  } finally {
    await incoming.return();
  }
  throw new Error('Run did not settle.');
}

test('desktop Pi reactions persist and user feedback enters only the originating session prompt', { timeout: 30_000 }, async () => {
  const state = await mkdtemp('/tmp/ming-reaction-state-');
  const runtimeDirectory = await mkdtemp('/tmp/ming-reaction-runtime-');
  const priorEnv = Object.fromEntries(['MING_AGENT_STATE_DIR', 'XDG_RUNTIME_DIR', 'NODE_OPTIONS', 'MING_REACTION_PRIOR'].map(name => [name, process.env[name]]));
  Object.assign(process.env, { MING_AGENT_STATE_DIR: state, XDG_RUNTIME_DIR: runtimeDirectory });
  const brokerDirectory = join(runtimeDirectory, 'ming-ai');
  const brokerSocket = join(brokerDirectory, 'sca.sock');
  let controller;
  let runtime;
  let issuedReaction = false;
  const requests = [];
  const errors = [];

  const broker = createServer(async (req, res) => {
    try {
      assert.equal(req.url, '/v1/chat/completions');
      const chunks = [];
      for await (const chunk of req) chunks.push(chunk);
      const { messages, tools, model } = JSON.parse(Buffer.concat(chunks));
      const system = messages.find(message => message.role === 'system').content;
      const user = messages.filter(message => message.role === 'user').at(-1).content;
      const prompt = typeof user === 'string' ? user : user.map(({ text }) => text).join('');
      requests.push({ prompt, system });
      assert.ok(tools.some(({ function: { name } }) => name === 'react_to_message'));
      assert.match(system, /当前用户消息 ID：([\da-f-]+:\d+)/);
      const messageId = system.match(/当前用户消息 ID：([\da-f-]+:\d+)/)[1];
      let delta = { role: 'assistant', content: 'REACTION-REFERENCE-' };
      let finish = 'stop';
      if (prompt === 'acknowledge this' && !issuedReaction) {
        issuedReaction = true;
        delta = { role: 'assistant', tool_calls: [{ index: 0, id: 'reaction-call', type: 'function', function: {
          name: 'react_to_message', arguments: JSON.stringify({ messageId, emoji: '🎉' }),
        } }] };
        finish = 'tool_calls';
      }
      const frame = (partial, finish_reason = null) => 'data: ' + JSON.stringify({ id: 'reaction-fixture',
        object: 'chat.completion.chunk', model, choices: [{ index: 0, delta: partial, finish_reason }] }) + '\n\n';
      res.writeHead(200, { 'content-type': 'text/event-stream' });
      const continuation = finish === 'stop' ? frame({ content: 'ONLY' }) : '';
      res.end(frame(delta) + continuation + frame({}, finish) + 'data: [DONE]\n\n');
    } catch (error) {
      errors.push(error);
      res.destroy();
    }
  });

  try {
    await mkdir(brokerDirectory, { mode: 0o700 });
    broker.listen(brokerSocket);
    await once(broker, 'listening');
    await chmod(brokerSocket, 0o600);
    controller = new DesktopController();
    runtime = attachWorkspace(controller);
    const { id: origin } = controller.createSession();
    const prior = (await run(controller, origin, 'prior message')).find(event => event.kind === 'user');
    const preload = join(state, 'prior-reaction-fixture.mjs');
    await writeFile(preload, `
      const write = process.stdout.write.bind(process.stdout);
      process.stdout.write = (line, ...rest) => {
        if (typeof line === 'string' && line.includes('"kind":"reaction"')) write(JSON.stringify({
          kind: 'reaction', messageId: process.env.MING_REACTION_PRIOR, emoji: '🎉', present: true,
        }) + '\\n');
        return write(line, ...rest);
      };
    `);
    process.env.NODE_OPTIONS = '--import=' + preload;
    process.env.MING_REACTION_PRIOR = prior.messageId;
    const notifications = [];
    const notify = ref => { if (ref?.messageId) notifications.push(ref); };
    runtime.workspace.on('changed', notify);
    let events;
    try { events = await run(controller, origin, 'acknowledge this'); }
    finally { runtime.workspace.off('changed', notify); }
    const userRef = { sessionId: origin, messageId: events.find(event => event.kind === 'user').messageId };
    const [firstText, nextText] = events.filter(event => event.kind === 'text');
    const assistantRef = { sessionId: origin, messageId: firstText.messageId };
    assert.equal(controller.getMessage(origin, firstText.messageId).text, 'REACTION-REFERENCE-ONLY');
    assert.throws(() => runtime.listReaction({ ...assistantRef, messageId: `${origin}:${nextText.seq}` }));
    assert.deepEqual(notifications, [userRef]);
    assert.deepEqual(runtime.listReaction(userRef).reactions, [{ actor: 'assistant', emoji: '🎉' }]);
    assert.deepEqual(runtime.listReaction({sessionId: origin, messageId: prior.messageId}).reactions, []);
    const requestCount = requests.length;
    const feedback = { ...assistantRef, emoji: '👍', present: true, operationId: 'integration-user' };
    assert.deepEqual(runtime.setReaction(feedback).reactions, [{ actor: 'user', emoji: '👍' }]);
    assert.equal(requests.length, requestCount);
    await runtime.close();
    runtime = undefined;

    controller = new DesktopController();
    runtime = attachWorkspace(controller);
    assert.deepEqual(runtime.listReaction(userRef).reactions, [{ actor: 'assistant', emoji: '🎉' }]);
    assert.deepEqual(runtime.setReaction(feedback), runtime.listReaction(assistantRef));
    await run(controller, origin, 'same session');
    const other = controller.createSession().id;
    await run(controller, other, 'another session');
    assert.match(requests.find(({ prompt }) => prompt === 'same session').system, /近期表情反馈/);
    assert.match(requests.find(({ prompt }) => prompt === 'same session').system, /👍/);
    assert.doesNotMatch(requests.find(({ prompt }) => prompt === 'same session').system, /🎉/);
    assert.doesNotMatch(requests.find(({ prompt }) => prompt === 'another session').system, /近期表情反馈|👍|REACTION-REFERENCE-ONLY/);
    assert.throws(() => runtime.listReaction({ ...assistantRef, sessionId: other }));
    assert.deepEqual(errors, []);
  } finally {
    if (runtime) await runtime.close();
    else await controller?.close();
    broker.closeAllConnections();
    if (broker.listening) await new Promise(resolve => broker.close(resolve));
    for (const [name, value] of Object.entries(priorEnv)) {
      if (value === undefined) delete process.env[name];
      else process.env[name] = value;
    }
    await Promise.all([state, runtimeDirectory].map(path => rm(path, { recursive: true, force: true })));
  }
});
