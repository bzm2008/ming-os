import test from 'node:test';
import assert from 'node:assert/strict';
import { createCipheriv } from 'node:crypto';
import { EventEmitter } from 'node:events';
import { DatabaseSync } from 'node:sqlite';
import { setImmediate as flush } from 'node:timers/promises';
import { createQqBot, qqCredentials } from '../apps/ming-agent/lib/qq-bot.mjs';
import { createQqBinding, initializeQqBindings } from '../apps/ming-agent/lib/qq-binding.mjs';

const appId = '1234567890';
const appSecret = 'isolated-qq-app-secret';
const accessToken = 'isolated-qq-access-token';

function encrypt(key, text = appSecret) {
  const iv = Buffer.alloc(12, 7);
  const cipher = createCipheriv('aes-256-gcm', Buffer.from(key, 'base64'), iv);
  const encrypted = Buffer.concat([cipher.update(text), cipher.final()]);
  return Buffer.concat([iv, encrypted, cipher.getAuthTag()]).toString('base64');
}

class Socket extends EventTarget {
  constructor() { super(); this.readyState = 1; this.sent = []; }
  send(data) { this.sent.push(JSON.parse(data)); }
  receive(value) { this.dispatchEvent(new MessageEvent('message', {data: JSON.stringify(value)})); }
  close() { this.readyState = 3; this.dispatchEvent(new Event('close')); }
}
function fixture() {
  const sockets = [];
  const calls = [];
  let bindKey;
  let poll = {status: 2};
  let tokenAccess = true;
  let gatewayUrl = 'wss://api.sgroup.qq.com/websocket';
  let replyRejected = false;
  const api = createQqBot({
    socket: url => { const connection = new Socket(); connection.url = url; sockets.push(connection); return connection; },
    fetch: async (url, init) => {
      const payload = init.body && JSON.parse(init.body);
      calls.push({url: url.href, payload, auth: init.headers.get('authorization'), signal: init.signal});
      assert.equal(init.redirect, 'error');
      if (url.pathname === '/lite/create_bind_task') {
        bindKey = payload.key;
        assert.equal(Buffer.from(bindKey, 'base64').length, 32);
        return Response.json({retcode: 0, data: {task_id: 'qq-task'}});
      }
      if (url.pathname === '/lite/poll_bind_result') {
        assert.deepEqual(payload, {task_id: 'qq-task'});
        return Response.json({retcode: 0, data: {bot_appid: Number(appId), bot_encrypt_secret: encrypt(bindKey), ...poll}});
      }
      if (url.pathname === '/app/getAppAccessToken') {
        assert.deepEqual(payload, {appId, clientSecret: appSecret});
        return tokenAccess ? Response.json({access_token: accessToken, expires_in: 7200}) : Response.json({}, {status: 401});
      }
      assert.equal(init.headers.get('authorization'), 'QQBot ' + accessToken);
      if (url.pathname === '/gateway') return Response.json({url: gatewayUrl});
      if (url.pathname === '/v2/users/owner-openid/messages') {
        if (replyRejected) throw new Error('connection ended');
        return Response.json({id: 'reply'});
      }
      throw new Error('Unexpected Tencent API request');
    },
  });
  return {api, calls, sockets, poll: value => { poll = value; }, gateway: value => { gatewayUrl = value; },
    rejectReply: () => { replyRejected = true; }, rejectToken: () => {tokenAccess = false;}};
}
function hello(socket) {
  socket.receive({op: 10, d: {heartbeat_interval: 40_000}});
  socket.receive({op: 0, t: 'READY', s: 1, d: {session_id: 'sdk-session'}});
}
function text(socket, id, author, content, type = 'C2C_MESSAGE_CREATE', sequence = 2) {
  socket.receive({op: 0, t: type, s: sequence, d: {id, author: {user_openid: author}, content}});
}

test('Tencent QR binding decrypts authenticated credentials and rejects an untrusted gateway', async () => {
  const {api, calls, sockets, poll, gateway, rejectToken} = fixture();
  const binding = await api.start();
  assert.equal(binding.taskId, 'qq-task');
  assert.match(binding.qrUrl, /^data:image\/png;base64,/u);
  assert.equal(calls[0].url, 'https://q.qq.com/lite/create_bind_task');
  assert.equal(calls[1], undefined);
  assert.equal(qqCredentials({appId, appSecret}).appId, appId);
  assert.throws(() => qqCredentials({appId, appSecret: 'a\nb'}));
  assert.deepEqual(await api.poll(binding), {status: 2, credentials: {appId, appSecret}});
  poll({status: 2, bot_encrypt_secret: Buffer.alloc(40).toString('base64')});
  await assert.rejects(api.poll(binding), {code: 'upstream_error'});
  gateway('wss://qq.com.example.invalid/socket');
  await assert.rejects(api.open({appId, appSecret}, {}));
  assert.equal(sockets.length, 0);
  rejectToken();
  await assert.rejects(api.open({appId, appSecret}, {}), {code: 'authorization_expired'});
});

test('QQ gateway authenticates, filters unrelated events and resumes after reconnect', async () => {
  const {api, sockets} = fixture();
  const messages = [];
  const hooks = {onMessage: item => messages.push(item)};
  const gateway = await api.open({appId, appSecret}, hooks);
  const [socket] = sockets;
  hello(socket);
  assert.deepEqual(socket.sent[0], {op: 2, d: {token: 'QQBot ' + accessToken, intents: 1 << 25, shard: [0, 1]}});
  text(socket, 'ignored', 'stranger', '群消息', 'GROUP_AT_MESSAGE_CREATE');
  text(socket, 'msg1', 'owner-openid', '做一份账本', 'C2C_MESSAGE_CREATE', 3);
  assert.deepEqual(messages, [{id: 'msg1', peer: 'owner-openid', text: '做一份账本'}]);
  const resume = gateway.resume();
  gateway.close();
  const next = await api.open({appId, appSecret}, {...hooks, resume});
  sockets[1].receive({op: 10, d: {heartbeat_interval: 40_000}});
  assert.deepEqual(sockets[1].sent[0], {op: 6, d: {token: 'QQBot ' + accessToken, session_id: 'sdk-session', seq: 3}});
  next.close();
});

function createFixture(t, options = {}) {
  const db = new DatabaseSync(':memory:');
  initializeQqBindings(db);
  const platform = fixture();
  let identity = 'sca-user';
  let tick = Date.now();
  const secrets = new Map();
  const sessions = [];
  const runs = [];
  const registered = [];
  let result;
  const controller = Object.assign(new EventEmitter(), {
    listSessions: () => sessions,
    createSession: session => sessions.push(session),
    send: (sessionId, message, options) => { runs.push({sessionId, message, options}); return {runId: 'run-' + runs.length}; },
    getRunReply: () => result,
    stop: () => {},
  });
  const binding = createQqBinding({
    db, now: () => tick, controller, owner: () => identity, api: options.api ?? platform.api,
    registerSession: (account, id) => registered.push({account, id}),
    resolveSecret: async (kind, key) => { assert.equal(kind, 'qq-bot'); return secrets.get(key); },
    storeSecret: async (kind, key, value) => { assert.equal(kind, 'qq-bot'); secrets.set(key, JSON.parse(value)); },
    clearSecret: async (kind, key) => { assert.equal(kind, 'qq-bot'); secrets.delete(key); },
  });
  t.after(async () => { await binding.close(); db.close(); });
  return {db, ...platform, binding, runs, registered, controller, secrets,
    finish: value => { result = value; controller.emit('event', {kind: 'end'}); },
    clock: amount => { tick += amount; },
    login: value => { identity = value; binding.invalidate(); }};
}

test('QQ requires private-chat pairing, scopes messages to the paired sender and deduplicates replies', async t => {
  const {api, binding, calls, sockets, runs, registered, secrets, finish, login} = createFixture(t);
  const started = await binding.start('sca-user');
  assert.equal(started.status, 'pending');
  const pairing = await binding.status('sca-user', started.id);
  assert.equal(pairing.status, 'pairing_required');
  assert.match(pairing.pairingCode, /^\d{8}$/u);
  assert.doesNotMatch(JSON.stringify(pairing), /isolated-qq|codeHash|pairedPeer|resume|session/u);
  assert.equal((await binding.status('sca-user', started.id)).pairingCode, undefined);
  assert.equal(secrets.size, 1);
  assert.equal(binding.find('another-account', started.id), undefined);
  assert.doesNotMatch(JSON.stringify(binding.find('sca-user', started.id)), /codeHash|pairedPeer|resume|session/u);

  await binding.drain();
  const [socket] = sockets;
  hello(socket);
  text(socket, 'group', 'stranger', pairing.pairingCode, 'GROUP_AT_MESSAGE_CREATE');
  text(socket, 'bad', 'stranger', '00000000');
  text(socket, 'too-soon', 'owner-openid', '还没绑定');
  await binding.drain();
  assert.equal(runs.length, 0);
  text(socket, 'pair', 'owner-openid', pairing.pairingCode);
  assert.equal((await binding.status('sca-user', started.id)).status, 'connected');
  assert.equal((await binding.status('sca-user', started.id)).pairingCode, undefined);
  text(socket, 'pair-replay', 'owner-openid', pairing.pairingCode);
  text(socket, 'wrong-user', 'stranger', '忽略');
  text(socket, 'msg1', 'owner-openid', '帮我做账本');
  text(socket, 'msg1', 'owner-openid', '帮我做账本');
  await binding.drain();
  assert.equal(runs.length, 1);
  assert.equal(runs[0].message, '帮我做账本');
  assert.deepEqual(registered, [{account: 'sca-user', id: runs[0].sessionId}]);
  finish({status: 'completed', text: '记账本已经建好。'});
  await flush();
  await binding.drain();
  const reply = calls.filter(call => call.url.endsWith('/v2/users/owner-openid/messages')).at(-1);
  assert.deepEqual(reply.payload, {content: '记账本已经建好。', msg_type: 0, msg_id: 'msg1', msg_seq: 1});
  login('other');
  assert.equal(socket.readyState, 3);
  assert.deepEqual(binding.list('other'), []);
  await assert.rejects(Promise.resolve().then(() => binding.status('other', started.id)), {code: 'not_found'});
  login('sca-user');
  await binding.finish('sca-user', started.id, 'disconnected');
  assert.equal(secrets.size, 0);
});

test('QQ pairing expires and an uncertain reply is never resent', async t => {
  const {binding, calls, sockets, db, clock, finish, rejectReply, secrets} = createFixture(t);
  const started = await binding.start('sca-user');
  const pairing = await binding.status('sca-user', started.id);
  clock(11 * 60_000);
  await binding.drain();
  assert.equal((await binding.status('sca-user', started.id)).status, 'expired');
  assert.equal(secrets.size, 0);
  const restarted = await binding.start('sca-user');
  const next = await binding.status('sca-user', restarted.id);
  assert.notEqual(next.id, pairing.id);
  await binding.drain();
  const [socket] = sockets;
  hello(socket);
  text(socket, 'pair', 'owner-openid', next.pairingCode);
  text(socket, 'msg2', 'owner-openid', '另一个问题');
  await binding.drain();
  rejectReply();
  finish({status: 'completed', text: '已经处理'});
  await flush();
  await binding.drain();
  await binding.drain();
  assert.equal(db.prepare('SELECT status FROM qq_deliveries WHERE binding=?').get(restarted.id).status, 'delivery_unknown');
  assert.equal(calls.filter(call => call.payload?.msg_id === 'msg2').length, 1);
});

test('a late QQ scan response cannot finish setup after switching SCA accounts', async t => {
  let resumeStart;
  const api = {
    start: () => new Promise(resolve => { resumeStart = resolve; }),
    poll: async () => ({status: 1}),
    open: async () => { throw new Error('must not start a gateway'); },
  };
  const {binding, login, db} = createFixture(t, {api});
  const starting = binding.start('sca-user');
  await flush();
  login('different-account');
  resumeStart({taskId: 'qq-task', key: 'isolated-key', qrUrl: 'data:image/png;base64,AA=='});
  await assert.rejects(starting, {code: 'authorization_required'});
  assert.equal(db.prepare('SELECT COUNT(*) AS count FROM qq_bindings').get().count, 0);
});
