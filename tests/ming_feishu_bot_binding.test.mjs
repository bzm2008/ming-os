import assert from 'node:assert/strict';
import {EventEmitter} from 'node:events';
import {DatabaseSync} from 'node:sqlite';
import test from 'node:test';
import {createFeishuBotBinding, initializeFeishuBotBindings} from '../apps/ming-agent/lib/feishu-bot-binding.mjs';
import {createFeishuBotTransport, normalizeFeishuBotMessage} from '../apps/ming-agent/lib/feishu-bot-transport.mjs';

const credentials = {appId: 'cli_0123456789abcdef', appSecret: 'fixture-secret', openId: 'ou_fixture', domain: 'feishu'};

function message({
  id = 'om_fixture', sender = credentials.openId, app = credentials.appId, chatType = 'p2p', text = '给我一份记账模板',
} = {}) {
  return {app_id: app, tenant_key: 'tenant_fixture', schema: '2.0', event_type: 'im.message.receive_v1',
    sender: {sender_id: {open_id: sender}, sender_type: 'user', tenant_key: 'tenant_fixture'},
    message: {message_id: id, message_type: 'text', chat_type: chatType, content: JSON.stringify({text})}};
}

test('official PersonalAgent enrollment handles pending, tenant domain, and only accepts a scoped open ID', async () => {
  const seen = [];
  const results = [
    Response.json({supported_auth_methods: ['client_secret']}),
    Response.json({device_code: 'device_fixture', verification_uri_complete: 'https://accounts.feishu.cn/verify', interval: 5, expire_in: 600}),
    Response.json({error: 'authorization_pending'}, {status: 400}),
    Response.json({user_info: {tenant_brand: 'lark'}}),
    Response.json({client_id: credentials.appId, client_secret: credentials.appSecret, user_info: {open_id: credentials.openId, tenant_brand: 'lark'}}),
  ];
  const api = createFeishuBotTransport({fetch: async (url, init) => {
    assert.equal(init.redirect, 'error');
    seen.push([String(url), Object.fromEntries(init.body)]);
    return results.shift();
  }});
  const flow = await api.start();
  assert.equal(flow.deviceCode, 'device_fixture');
  assert.equal(flow.interval, 5000);
  assert.match(flow.qrUrl, /^data:image\/png;base64,/u);
  assert.equal((await api.status(flow)).status, 'pending');
  flow.nextPollAt = 0;
  assert.equal((await api.status(flow)).status, 'pending');
  flow.nextPollAt = 0;
  assert.deepEqual(await api.status(flow), {status: 'connected', credentials: {...credentials, domain: 'lark'}});
  assert.deepEqual(seen[0], ['https://accounts.feishu.cn/oauth/v1/app/registration', {action: 'init'}]);
  assert.deepEqual(seen[1][1], {action: 'begin', archetype: 'PersonalAgent', auth_method: 'client_secret', request_user_info: 'open_id'});
  assert.deepEqual(seen.at(-1), ['https://accounts.larksuite.com/oauth/v1/app/registration', {action: 'poll', device_code: 'device_fixture'}]);
  assert.deepEqual(normalizeFeishuBotMessage(message(), credentials), {id: 'om_fixture', sender: credentials.openId, text: '给我一份记账模板'});
  assert.equal(normalizeFeishuBotMessage(message({sender: 'ou_somebody_else'}), credentials), null);
  assert.equal(normalizeFeishuBotMessage(message({app: 'cli_other'}), credentials), null);
  assert.equal(normalizeFeishuBotMessage(message({chatType: 'group'}), credentials), null);
});

test('SDK receives through a long connection and reply stays on the authorized platform and message', async () => {
  let clientOptions, registered;
  const sent = [];
  class EventDispatcher {
    register(handlers) { registered = handlers; return this; }
  }
  class WSClient {
    constructor(options) { clientOptions = options; }
    async start({eventDispatcher}) {
      assert.ok(eventDispatcher instanceof EventDispatcher);
      clientOptions.onReady();
    }
    close({force}) { assert.equal(force, true); }
  }
  const request = [];
  const api = createFeishuBotTransport({loadSdk: async () => ({EventDispatcher, WSClient, Domain: {Lark: 1, Feishu: 0}}),
    fetch: async (url, init) => {
      request.push([String(url), init]);
      return Response.json(request.length === 1 ?
        {code: 0, tenant_access_token: 'fixture-tenant-token', expire: 7200} : {code: 0, data: {message_id: 'om_reply'}});
    }});
  const handle = await api.connect({...credentials, domain: 'lark'}, {onMessage: item => sent.push(item)});
  await handle.start();
  await handle.waitUntilReady();
  assert.equal(handle.ready, true);
  assert.equal(clientOptions.domain, 1);
  await registered['im.message.receive_v1'](message());
  assert.equal(sent.length, 1);
  const reply = await api.reply({...credentials, domain: 'lark'}, {messageId:'om_fixture', text: '记账回复', dispatchId:'stable-reply-id'});
  assert.equal(reply.status, 'sent');
  assert.equal(request[0][0], 'https://open.larksuite.com/open-apis/auth/v3/tenant_access_token/internal');
  assert.equal(request[1][0], 'https://open.larksuite.com/open-apis/im/v1/messages/om_fixture/reply');
  assert.equal(request[1][1].headers.authorization, 'Bearer fixture-tenant-token');
  assert.deepEqual(JSON.parse(request[1][1].body), {msg_type:'text', content:'{"text":"记账回复"}', uuid:'stable-reply-id'});
  handle.close();
  assert.equal(handle.ready, false);
});

class Controller extends EventEmitter {
  sessions = [];
  runs = [];
  replies = new Map();
  listSessions() { return this.sessions; }
  createSession(session) { this.sessions.push(session); }
  send(session, text, {dispatchId}) {
    const runId = 'run-' + (this.runs.length + 1);
    this.runs.push({session, text, dispatchId, runId});
    return {runId};
  }
  getRunReply(session, run) { return this.replies.get(run); }
  stop() {}
  complete(runId, text) {
    this.replies.set(runId, {status: 'completed', text});
    this.emit('event', {kind: 'end'});
  }
}

test('desktop binding pins authorization to the scanned open ID and sends one reply through Pi', async t => {
  const db = new DatabaseSync(':memory:');
  initializeFeishuBotBindings(db);
  const controller = new Controller();
  const peers = [];
  const requests = [];
  const registered = [];
  const secrets = new Map();
  const state = {owner:'sca-owner', now: 1_800_000_000_000};
  const api = {
    async start() { return {qrUrl: 'data:image/png;base64,fixture', interval: 1000, expiresIn: 600_000}; },
    async status() { return {status: 'connected', credentials}; },
    async connect(_secret, handlers) {
      const peer = {ready: true, send: handlers.onMessage, close() { this.ready = false; }};
      peers.push(peer);
      return peer;
    },
    async reply(_secret, value) { requests.push(value); return {status: 'sent'}; },
  };
  const binding = createFeishuBotBinding({db, api, controller, now: () => state.now, owner: () => state.owner,
    registerSession: (owner, session) => registered.push({owner, session}),
    resolveSecret: async (kind, key) => JSON.parse(secrets.get(kind + ':' + key)),
    storeSecret: async (kind, key, value) => secrets.set(kind + ':' + key, value),
    clearSecret: async (kind, key) => secrets.delete(kind + ':' + key),
  });
  t.after(async () => { await binding.close(); db.close(); });
  const pending = await binding.start(state.owner);
  assert.equal(pending.status, 'pending');
  assert.equal((await binding.start(state.owner)).id, pending.id);
  state.now += 1000;
  assert.equal((await binding.status(state.owner, pending.id)).status, 'connected');
  assert.equal(binding.find('other-owner', pending.id), undefined);
  assert.equal([...secrets.keys()][0], 'feishu-bot:fs_' + pending.id);
  assert.ok(!JSON.stringify(db.prepare('SELECT * FROM feishu_bot_bindings').all()).includes(credentials.appSecret));
  await binding.drain();
  const [peer] = peers;
  await peer.send({id: 'om_unauthorized', sender:'ou_outsider', text:'尝试触发会话'});
  await peer.send({id: 'om_real', sender: credentials.openId, text:'生成记账模板'});
  await peer.send({id: 'om_real', sender: credentials.openId, text:'生成记账模板'});
  await binding.drain();
  assert.equal(controller.runs.length, 1);
  assert.equal(controller.sessions[0].title, '飞书私聊');
  const [{session, runId}] = controller.runs;
  assert.deepEqual(registered, [{owner:state.owner, session}]);
  controller.complete(runId, '回复记账模板');
  await binding.drain();
  assert.deepEqual(requests.map(item => [item.messageId, item.text]), [['om_real', '回复记账模板']]);
  state.owner = 'second-owner';
  binding.invalidate();
  assert.equal(peer.ready, false);
  await peer.send({id:'om_after_switch', sender: credentials.openId, text:'旧连接消息'});
  await binding.drain();
  assert.equal(controller.runs.length, 1);
  assert.deepEqual(binding.list(state.owner), []);
  assert.equal((await binding.finish('second-owner', pending.id, 'disconnected').catch(error => error.code)), 'not_found');
  state.owner = 'sca-owner';
  assert.equal((await binding.finish(state.owner, pending.id, 'disconnected')).status, 'disconnected');
  assert.equal(secrets.size, 0);
});
