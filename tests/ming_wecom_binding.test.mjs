import assert from 'node:assert/strict';
import {EventEmitter} from 'node:events';
import { DatabaseSync } from 'node:sqlite';
import test from 'node:test';
import { createWecomBinding, initializeWecomBindings } from '../apps/ming-agent/lib/wecom-binding.mjs';
import { createWecomTransport } from '../apps/ming-agent/lib/wecom-transport.mjs';

const credentials = {botId: 'wecom-bot-fixture', secret: 'fixture-only-secret'};

class Controller extends EventEmitter {
  sessions = [];
  runs = [];
  replies = new Map();
  stops = [];
  listSessions() { return this.sessions; }
  createSession(session) { this.sessions.push(session); }
  send(session, text, {dispatchId}) {
    const runId = 'run-' + (this.runs.length + 1);
    this.runs.push({session, text, dispatchId, runId});
    return {runId};
  }
  getRunReply(session, run) { return this.replies.get(run); }
  stop(session, run) { this.stops.push({session, run}); }
  finish(runId, text) {
    this.replies.set(runId, {status: 'completed', text});
    this.emit('event', {kind: 'end'});
  }
}

class MockSocket extends EventEmitter {
  static instances = [];
  sent = [];
  readyState = 0;
  close() { this.readyState = 3; this.emit('close'); }
  open() { this.readyState = 1; this.emit('open'); }
  send(raw) { this.sent.push(JSON.parse(raw)); }
  push(frame) { this.emit('message', Buffer.from(JSON.stringify(frame))); }
}

const nextTurn = () => new Promise(resolve => setImmediate(resolve));

test('WeCom generates and checks the official QR, authenticates and matches private replies to their acknowledgments', async () => {
  const requests = [];
  const requestsFixtures = [
    {data: {scode: 'qr-fixture', auth_url: 'https://work.weixin.qq.com/ai/qc/gen?scode=qr-fixture'}},
    {data: {status: 'success', bot_info: {botid: credentials.botId, secret: credentials.secret}}},
  ];
  const transport = createWecomTransport({platform: 'linux', fetch: async (url, init) => {
    requests.push({url: url.href, redirect: init.redirect});
    return Response.json(requestsFixtures.shift());
  }, createSocket: url => {
    assert.equal(url, 'wss://openws.work.weixin.qq.com');
    const socket = new MockSocket();
    MockSocket.instances.push(socket);
    return socket;
  }});
  const {code, qrUrl} = await transport.start();
  assert.equal(code, 'qr-fixture');
  assert.match(qrUrl, /^data:image\/png;base64,/u);
  assert.deepEqual(await transport.status(code), {status: 'success', credentials});
  assert.deepEqual(requests, [
    {url: 'https://work.weixin.qq.com/ai/qc/generate?source=wecom-cli&plat=3', redirect: 'error'},
    {url: 'https://work.weixin.qq.com/ai/qc/query_result?scode=qr-fixture', redirect: 'error'},
  ]);
  const input = [];
  const closed = [];
  const socket = transport.connect(credentials, {onMessage: value => input.push(value), onClose: value => closed.push(value)});
  const browserSocket = MockSocket.instances.at(-1);
  browserSocket.open();
  assert.equal(socket.ready, false);
  const [subscribe] = browserSocket.sent;
  assert.equal(subscribe.cmd, 'aibot_subscribe');
  assert.equal(subscribe.body.bot_id, credentials.botId);
  assert.equal(subscribe.body.secret, credentials.secret);
  browserSocket.push({headers: subscribe.headers, errcode: 0});
  assert.equal(socket.ready, true);
  const message = {msgid: 'msg-one', aibotid: credentials.botId, chattype: 'single', from: {userid: 'test-owner'},
    msgtype: 'text', text: {content: '一个隔离测试'}};
  browserSocket.push({cmd: 'aibot_msg_callback', body: {...message, chattype: 'group'}});
  browserSocket.push({cmd: 'aibot_msg_callback', body: {...message, aibotid: 'other-bot'}});
  browserSocket.push({cmd: 'aibot_msg_callback', body: message});
  assert.deepEqual(input, [{id: 'msg-one', sender: 'test-owner', text: '一个隔离测试'}]);
  const send = socket.send('test-owner', '隔离回复');
  const outbound = browserSocket.sent.at(-1);
  assert.equal(outbound.cmd, 'aibot_send_msg');
  assert.deepEqual(outbound.body, {chatid: 'test-owner', msgtype: 'markdown', markdown: {content: '隔离回复'}});
  browserSocket.push({headers: outbound.headers, errcode: 0});
  await send;
  browserSocket.push({cmd: 'aibot_event_callback', body: {event: {eventtype: 'disconnected_event'}}});
  assert.equal(socket.ready, false);
  assert.deepEqual(closed, ['replaced']);
});

function fixture(t) {
  const db = new DatabaseSync(':memory:');
  db.exec('PRAGMA foreign_keys=ON');
  initializeWecomBindings(db);
  const controller = new Controller();
  const sockets = [];
  const outbound = [];
  const registered = [];
  const secrets = new Map();
  const state = {owner: 'sca-owner', now: 1_800_000_000_000};
  const transport = {
    async start() { return {code: 'upstream-qr', qrUrl: 'data:image/png;base64,fixture'}; },
    async status() { return {status: 'success', credentials}; },
    connect(secret, callbacks) {
      assert.deepEqual(secret, credentials);
      const socket = {
        ready: true,
        async send(sender, text) { outbound.push({sender, text}); },
        close() { this.ready = false; },
        put(value) { callbacks.onMessage(value); },
        replace() { this.close(); callbacks.onClose('replaced'); },
      };
      sockets.push(socket);
      return socket;
    },
  };
  const binding = createWecomBinding({db, transport, controller, now: () => state.now, owner: () => state.owner,
    registerSession: (owner, session) => registered.push({owner, session}),
    resolveSecret: async (kind, key) => JSON.parse(secrets.get(kind + ':' + key)),
    storeSecret: async (kind, key, value) => { secrets.set(kind + ':' + key, value); },
    clearSecret: async (kind, key) => { secrets.delete(kind + ':' + key); },
  });
  t.after(async () => { await binding.close(); db.close(); });
  return {db, binding, controller, sockets, outbound, registered, secrets, state};
}

test('local chat receives every end event while the IM owner is unavailable', async t => {
  const {controller, state, binding} = fixture(t);
  const received = [];
  controller.on('event', event => received.push(event.runId));
  state.owner = undefined;
  controller.emit('event', {kind: 'end', runId: 'first'});
  state.owner = 'sca-owner';
  await binding.drain();
  state.owner = undefined;
  controller.emit('event', {kind: 'end', runId: 'second'});
  assert.deepEqual(received, ['first', 'second']);
});

test('QR pairing binds only the private sender who supplies the code, deduplicates, and relays a Pi reply once', async t => {
  const {db, binding, controller, sockets, outbound, registered, secrets, state} = fixture(t);
  const first = await binding.start(state.owner);
  assert.equal(first.status, 'pending');
  assert.equal(first.qrUrl, 'data:image/png;base64,fixture');
  assert.equal((await binding.start(state.owner)).id, first.id);
  const pair = await binding.status(state.owner, first.id);
  assert.equal(pair.status, 'scanning');
  assert.equal(pair.qrUrl, undefined);
  assert.match(pair.pairingCode, /^\d{8}$/u);
  assert.equal([...secrets.keys()][0], 'wecom-aibot:wc_' + first.id);
  assert.ok(!JSON.stringify(db.prepare('SELECT * FROM wecom_bindings').all()).includes(credentials.secret));
  assert.equal(binding.list('another-owner').length, 0);
  assert.equal(await binding.find('another-owner', first.id), undefined);
  await binding.drain();
  const [socket] = sockets;
  socket.put({id: 'before-pair', sender: 'outsider', text: '尝试发送消息'});
  socket.put({id: 'wrong-code', sender: 'outsider', text: '绑定 00000000'});
  socket.put({id: 'pair', sender: 'test-owner', text: '绑定 ' + pair.pairingCode});
  assert.equal((await binding.status(state.owner, first.id)).status, 'connected');
  assert.equal(binding.list(state.owner)[0].pairingCode, undefined);
  socket.put({id: 'wrong-sender', sender: 'outsider', text: '试图访问其他会话'});
  socket.put({id: 'once', sender: 'test-owner', text: '给我一份记账模板'});
  socket.put({id: 'once', sender: 'test-owner', text: '给我一份记账模板'});
  await binding.drain();
  assert.equal(controller.runs.length, 1);
  assert.equal(controller.sessions[0].title, '企业微信私聊');
  const {session, runId} = controller.runs[0];
  assert.deepEqual(registered, [{owner: state.owner, session}]);
  controller.finish(runId, '记账模板');
  await nextTurn();
  await binding.drain();
  assert.deepEqual(outbound, [{sender: 'test-owner', text: '记账模板'}]);
  await binding.drain();
  assert.equal(outbound.length, 1);
  state.owner = 'new-owner';
  binding.invalidate();
  assert.equal(sockets[0].ready, false);
  socket.put({id: 'stale-socket', sender: 'test-owner', text: '旧登录无需处理'});
  await binding.drain();
  assert.equal(controller.runs.length, 1);
  assert.deepEqual(binding.list(state.owner), []);
});

test('replaced socket never races to take back its bot, and disconnect removes its credentials', async t => {
  const {binding, sockets, secrets, state} = fixture(t);
  const first = await binding.start(state.owner);
  const pair = await binding.status(state.owner, first.id);
  await binding.drain();
  const [socket] = sockets;
  socket.put({id: 'pair', sender: 'test-owner', text: '绑定 ' + pair.pairingCode});
  socket.replace();
  await binding.drain();
  assert.equal(sockets.length, 1);
  assert.match((await binding.status(state.owner, first.id)).message, /另一处/u);
  assert.equal((await binding.finish(state.owner, first.id, 'disconnected')).status, 'disconnected');
  assert.equal(secrets.size, 0);
});

test('expired and cancelled QR flows are owner-scoped and never persist Bot credentials', async t => {
  const {binding, state, secrets} = fixture(t);
  const first = await binding.start(state.owner);
  await assert.rejects(binding.status('other-owner', first.id), error => error.code === 'not_found');
  state.now += 5 * 60_000 + 1;
  assert.equal((await binding.status(state.owner, first.id)).status, 'expired');
  assert.equal(await binding.cancel(state.owner, first.id).then(value => value.status), 'cancelled');
  assert.equal(secrets.size, 0);
});
