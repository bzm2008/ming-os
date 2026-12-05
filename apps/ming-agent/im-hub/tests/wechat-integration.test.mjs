import test from 'node:test';
import assert from 'node:assert/strict';
import { chmod, mkdir, mkdtemp, rm } from 'node:fs/promises';
import { createServer } from 'node:http';
import { once } from 'node:events';
import { join } from 'node:path';
import { setTimeout as delay } from 'node:timers/promises';
import { createWorkspace, ticket } from './workspace-fixture.mjs';

test('微信扫码绑定触发真实 Pi，并经 Worker 同步到同账户的 Web 和 Android 协议', async t => {
  const mf = await createWorkspace(t);
  const owner = 'wechat-test-account';
  const relayTicket = await ticket(owner, 'im:relay');
  const webTicket = await ticket(owner);
  const otherTicket = await ticket('other-wechat-account');
  const state = await mkdtemp('/tmp/ming-wechat-pi-');
  const previousState = process.env.MING_AGENT_STATE_DIR;
  const previousRuntime = process.env.XDG_RUNTIME_DIR;
  const socketPath = join(state, 'ming-ai', 'sca.sock');
  const modelCalls = [];
  const modelErrors = [];
  const server = createServer(async (request, response) => {
    try {
      assert.equal(request.url, '/v1/chat/completions');
      const chunks = [];
      for await (const chunk of request) chunks.push(chunk);
      const payload = JSON.parse(Buffer.concat(chunks));
      const last = payload.messages.filter(({role}) => role === 'user').at(-1);
      const text = typeof last.content === 'string' ? last.content : last.content.map(item => item.text).join('');
      modelCalls.push(text);
      const completion = (delta, finish_reason = null) => 'data: ' + JSON.stringify({id: 'wechat-isolated',
        object: 'chat.completion.chunk', model: payload.model, choices: [{index: 0, delta, finish_reason}]}) + '\n\n';
      response.writeHead(200, {'content-type': 'text/event-stream'});
      response.end(completion({role: 'assistant', content: '收到，'}) + completion({content: '我会做一个记账本。'}) +
        completion({}, 'stop') + 'data: [DONE]\n\n');
    } catch (error) {
      modelErrors.push(error);
      response.destroy();
    }
  });
  let controller, relay, runtime;
  try {
    await mkdir(join(state, 'ming-ai'), {mode: 0o700});
    server.listen(socketPath);
    await once(server, 'listening');
    await chmod(socketPath, 0o600);
    process.env.MING_AGENT_STATE_DIR = state;
    process.env.XDG_RUNTIME_DIR = state;
    const [{DesktopController}, {DesktopImRelay}, {createConnectorRuntime}] = await Promise.all([
      import('../../lib/desktop-controller.mjs'), import('../../lib/im-relay.mjs'), import('../../lib/connector-runtime.mjs'),
    ]);
    controller = new DesktopController();
    const session = async () => ({hubUrl: 'https://im.test', token: relayTicket, userId: owner, expiresIn: 300});
    relay = new DesktopImRelay(controller, {ticket: session, fetch: (...args) => mf.dispatchFetch(...args)});
    const sent = [];
    const secrets = new Map();
    runtime = createConnectorRuntime({imSession: session,
      wechat: {controller, owner: () => relay.verifiedOwner(), registerSession: (...args) => relay.registerLocalSession(...args)},
      storeSecret: async (_kind, reference, input) => secrets.set(reference, JSON.parse(input)),
      resolveSecret: async (_kind, reference) => secrets.get(reference),
      clearSecret: async (_kind, reference) => secrets.delete(reference),
      fetch: async (url, request) => {
        switch (url.pathname) {
          case '/ilink/bot/get_bot_qrcode':
            return Response.json({qrcode: 'isolated-qr', qrcode_img_content: 'https://ilinkai.weixin.qq.com/test'});
          case '/ilink/bot/get_qrcode_status':
            return Response.json({status: 'confirmed', bot_token: 'test-bot-token', ilink_bot_id: 'bot@im.bot',
              ilink_user_id: 'owner@im.wechat'});
          case '/ilink/bot/getupdates':
            return Response.json({ret: 0, get_updates_buf: 'after-first', msgs: [{message_type: 1,
              message_id: '7654321', from_user_id: 'owner@im.wechat', to_user_id: 'bot@im.bot',
              context_token: 'test-context', item_list: [{type: 1, text_item: {text: '请帮我做一个记账本'}}]}]});
          case '/ilink/bot/sendmessage':
            sent.push(JSON.parse(request.body).msg);
            return Response.json({ret: 0});
          default: assert.fail('Unexpected Tencent test endpoint');
        }
      },
    });
    await relay.tick();
    const binding = await runtime.dispatch('im.binding.start', {platform: 'wechat'});
    assert.equal((await runtime.dispatch('im.binding.status', {id: binding.id})).status, 'connected');
    await runtime.drainWechat();
    for (let index = 0; index < 100 && !sent.length; index++) await delay(25);
    assert.deepEqual(modelErrors, []);
    assert.deepEqual(modelCalls, ['请帮我做一个记账本']);
    assert.equal(sent[0]?.item_list[0].text_item.text, '收到，我会做一个记账本。');
    assert.equal(sent[0]?.context_token, 'test-context');
    await relay.tick();
    const api = (path, token) => mf.dispatchFetch('https://im.test' + path, {headers: {Authorization: 'Bearer ' + token}});
    const {sessions} = await (await api('/api/sessions', webTicket)).json();
    assert.deepEqual(sessions.map(session => session.id), ['main', sessions.find(session => session.id !== 'main').id]);
    const active = sessions.find(session => session.id !== 'main');
    const history = await (await api('/api/history?session=' + active.id, webTicket)).json();
    const events = history.messages.map(message => message.body.event);
    assert.deepEqual(events.map(event => event.kind), ['user', 'text', 'text', 'end']);
    assert.equal(events[0].text, '请帮我做一个记账本');
    assert.equal(events.filter(event => event.kind === 'text').map(event => event.text).join(''), sent[0].item_list[0].text_item.text);
    assert.deepEqual((await (await api('/api/sessions', otherTicket)).json()).sessions.map(session => session.id), ['main']);
    await runtime.drainWechat();
    assert.equal(sent.length, 1);
  } finally {
    await runtime?.close();
    await relay?.close();
    await controller?.close();
    server.closeAllConnections();
    await new Promise(resolve => server.close(resolve));
    if (previousState === undefined) delete process.env.MING_AGENT_STATE_DIR;
    else process.env.MING_AGENT_STATE_DIR = previousState;
    if (previousRuntime === undefined) delete process.env.XDG_RUNTIME_DIR;
    else process.env.XDG_RUNTIME_DIR = previousRuntime;
    await rm(state, {recursive: true, force: true});
  }
});
