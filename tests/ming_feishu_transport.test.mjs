import assert from 'node:assert/strict';
import { createServer } from 'node:http';
import { mkdtempSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import test from 'node:test';
import { createConnectorRuntime } from '../apps/ming-agent/lib/connector-runtime.mjs';
import { startFeishuListener, sendFeishuReply } from '../apps/ming-agent/lib/connector-feishu-transport.mjs';
import { parseConnectorSecret } from '../apps/ming-agent/lib/connector-secrets.mjs';

const bot = { id: 'bot1', enabled: true, appId: 'cli_test', tenantKey: 'tenantA' };
const credential = { appId: bot.appId, appSecret: 'fixture-secret', verificationToken: 'fixture-token' };
const messageId = 'om_original';
const source = { botId: bot.id, appId: bot.appId, tenantKey: bot.tenantKey, messageId, conversationKey: 'group:oc_group' };
const uuid = '772cf192-c1fb-4227-bd12-205988d31455';

async function localServer(t, handler) {
  const server = createServer(handler);
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  t.after(() => new Promise(resolve => server.close(resolve)));
  return 'http://127.0.0.1:' + server.address().port;
}

function event() {
  return { schema: '2.0', header: {
    event_id: 'event1', event_type: 'im.message.receive_v1', token: credential.verificationToken,
    app_id: bot.appId, tenant_key: bot.tenantKey,
  }, event: {
    sender: { sender_type: 'user', sender_id: { open_id: 'ou_user' }, tenant_key: bot.tenantKey },
    message: { message_type: 'text', message_id: messageId, chat_id: 'oc_group', chat_type: 'group',
      mentions: [{ key: '@_user_1', id: { open_id: 'ou_bot' } }], content: '{"text":"@_user_1 好"}' },
  } };
}

function serverFetch(origin, requests) {
  return (url, options) => {
    assert.equal(new URL(url).origin, 'https://open.feishu.cn');
    assert.equal(options.redirect, 'error');
    requests.push([new URL(url).pathname, options]);
    return fetch(origin + new URL(url).pathname, options);
  };
}

test('Feishu localhost webhook acknowledges a real persisted event, invokes the hook once, and checks route, type and size', async t => {
  const directory = mkdtempSync(join(tmpdir(), 'ming-feishu-'));
  const runtime = createConnectorRuntime({ path: join(directory, 'connector.sqlite3'), resolveSecret: async () => credential });
  t.after(() => { runtime.close(); rmSync(directory, { recursive: true, force: true }); });
  const selected = await runtime.dispatch('im.bot.save', {
    label: '测试', enabled: true, credentialRef: 'im', appId: bot.appId, tenantKey: bot.tenantKey,
    botOpenId: 'ou_bot', groupAllowlist: ['oc_group'],
  });
  const accepted = [];
  const listener = await startFeishuListener({ runtime, port: 0, onAccepted: value => accepted.push(value) });
  t.after(() => new Promise(resolve => listener.close(resolve)));
  const url = 'http://127.0.0.1:' + listener.address().port + '/feishu/';
  const post = (body, target = selected.id, headers = { 'Content-Type': 'application/json; charset=utf-8' }) =>
    fetch(url + target, { method: 'POST', body: typeof body === 'string' ? body : JSON.stringify(body), headers });
  assert.equal((await fetch(url + selected.id)).status, 405);
  assert.equal((await post({}, selected.id + '?x=1')).status, 404);
  assert.equal((await post('{}', selected.id, { 'Content-Type': 'text/plain' })).status, 415);
  assert.equal((await post('{}', selected.id, { 'Content-Type': 'application/json', 'Content-Encoding': 'gzip' })).status, 415);
  assert.equal((await post('x'.repeat(128 * 1024 + 1))).status, 413);
  assert.equal((await fetch(url + selected.id, {
    method: 'POST', body: Buffer.from([0x7b, 0x22, 0x78, 0x22, 0x3a, 0x22, 0xff, 0x22, 0x7d]),
    headers: { 'Content-Type': 'application/json' },
  })).status, 400);
  assert.equal((await post({}, 'absent')).status, 404);
  assert.equal((await post('{')).status, 400);
  assert.equal((await post({ type: 'url_verification', token: 'wrong', challenge: 'proof' })).status, 403);
  const handshake = await post({ type: 'url_verification', token: 'fixture-token', challenge: 'proof' });
  assert.equal(handshake.status, 200);
  assert.deepEqual(await handshake.json(), { challenge: 'proof' });

  const input = event();
  const response = await post(input);
  assert.equal(response.status, 200);
  assert.deepEqual(await response.json(), {});
  assert.equal((await post(input)).status, 200);
  assert.equal(accepted.length, 1);
  assert.equal(accepted[0].botId, selected.id);
  assert.equal(accepted[0].status, 'accepted');
  assert.equal((await runtime.dispatch('im.inbox.list', { botId: selected.id }))[0].messageId, messageId);
});

test('refuses a public listener bind and shields callback failures from Feishu HTTP acknowledgements', async t => {
  const runtime = { async receiveFeishu() { return { status: 'accepted', id: '1' }; } };
  await assert.rejects(startFeishuListener({ runtime, port: 0, host: '0.0.0.0' }), { code: 'invalid_input' });
  const listener = await startFeishuListener({ runtime, port: 0, onAccepted() { throw new Error('internal fixture'); } });
  t.after(() => new Promise(resolve => listener.close(resolve)));
  const request = await fetch('http://127.0.0.1:' + listener.address().port + '/feishu/bot1', {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}',
  });
  assert.equal(request.status, 200);
  assert.deepEqual(await request.json(), {});
});

test('reply uses official POST and stable uuid without exposing credentials', async t => {
  const requests = [];
  const received = [];
  const origin = await localServer(t, async (request, res) => {
    const chunks = [];
    for await (const part of request) chunks.push(part);
    received.push({ path: request.url, headers: request.headers, body: JSON.parse(Buffer.concat(chunks)) });
    res.setHeader('Content-Type', 'application/json');
    if (request.url.endsWith('/internal')) res.end('{"code":0,"tenant_access_token":"fixture-tenant"}');
    else res.end('{"code":0,"data":{"message_id":"om_reply","parent_id":"om_thread_root","thread_id":"omt_1","sender":{"id":"cli_test","tenant_key":"tenantA"}}}');
  });
  const reply = await sendFeishuReply({ bot, credential, source, messageId, text: '你好', uuid,
    checkCurrent() { assert.equal(requests.length, 1); }, fetch: serverFetch(origin, requests) });
  assert.deepEqual(reply, { status: 'sent', messageId: 'om_reply' });
  assert.deepEqual(received[0].body, { app_id: bot.appId, app_secret: credential.appSecret });
  assert.equal(received[1].path, '/open-apis/im/v1/messages/om_original/reply');
  assert.equal(received[1].headers.authorization, 'Bearer fixture-tenant');
  assert.deepEqual(received[1].body, { msg_type: 'text', content: '{"text":"你好"}', uuid });
});

test('reply fails before POST for missing credentials or incorrect source, and rechecks configured state after authentication', async t => {
  const origin = await localServer(t, (_request, res) => res.end('{"code":0,"tenant_access_token":"fixture-tenant"}'));
  const requests = [];
  const options = { bot, credential, source, messageId, text: '真', uuid, fetch: serverFetch(origin, requests) };
  await assert.rejects(sendFeishuReply({ ...options, credential: { verificationToken: 'valid-inbound' } }),
    { code: 'credentials_unavailable' });
  await assert.rejects(sendFeishuReply({ ...options, source: { ...source, tenantKey: 'other' } }), { code: 'invalid_source' });
  await assert.rejects(sendFeishuReply({ ...options, source: null }), { code: 'invalid_source' });
  await assert.rejects(sendFeishuReply({ ...options, uuid: '' }), { code: 'invalid_input' });
  assert.deepEqual(requests, []);
  const revoked = Object.assign(new Error('disabled'), { code: 'disabled' });
  await assert.rejects(sendFeishuReply({ ...options, checkCurrent() { throw revoked; } }), { code: 'disabled' });
  assert.equal(requests.length, 1);
});

test('reply maps official rate errors and reports ambiguous POST without automatic retries', async t => {
  let behavior = 'rate';
  const origin = await localServer(t, (request, res) => {
    if (request.url.endsWith('/internal')) { res.end('{"code":0,"tenant_access_token":"fixture-tenant"}'); return; }
    if (behavior === 'rate') {
      res.writeHead(400, { 'Retry-After': '2' });
      res.end('{"code":230020,"msg":"must not surface"}');
      return;
    }
    if (behavior === 'denied') { res.writeHead(401).end('{"code":1}'); return; }
    if (behavior === 'sending') { res.writeHead(400).end('{"code":230049}'); return; }
    request.socket.destroy();
  });
  const requests = [];
  const options = { bot, credential, source, messageId, text: '重试用原 UUID', uuid, fetch: serverFetch(origin, requests) };
  await assert.rejects(sendFeishuReply(options), { code: 'rate_limited', retryable: true, retryAfterMs: 2000 });
  behavior = 'denied';
  await assert.rejects(sendFeishuReply(options), { code: 'upstream_denied', retryable: false });
  behavior = 'sending';
  await assert.rejects(sendFeishuReply(options), { code: 'delivery_unknown', retryable: true });
  behavior = 'ambiguous';
  await assert.rejects(sendFeishuReply(options), { code: 'delivery_unknown', retryable: true });
  assert.equal(requests.filter(([path]) => path.endsWith('/reply')).length, 4);
  assert.ok(requests.filter(([path]) => path.endsWith('/reply')).every(([, init]) => JSON.parse(init.body).uuid === uuid));
});

test('secret parser remains compatible with callback-only credentials', () => {
  assert.deepEqual(parseConnectorSecret('feishu-im', { verificationToken: 'callback' }), { verificationToken: 'callback' });
  assert.deepEqual(parseConnectorSecret('feishu-im', credential), credential);
  assert.throws(() => parseConnectorSecret('feishu-im', { verificationToken: 'callback', appId: bot.appId }), { code: 'invalid_input' });
});

test('recipient throttling blocks the sixth outbound operation in the same window', async t => {
  const paths = [];
  const origin = await localServer(t, (request, res) => {
    if (request.url.endsWith('/internal')) res.end('{"code":0,"tenant_access_token":"fixture-tenant"}');
    else res.end('{"code":0,"data":{"message_id":"om_reply"}}');
  });
  const options = { bot, credential, source, messageId, text: '限流测试', fetch: serverFetch(origin, paths) };
  await Promise.all(Array.from({ length: 5 }, (_, index) => sendFeishuReply({ ...options, uuid: 'first-' + index })));
  await assert.rejects(sendFeishuReply({ ...options, uuid: 'sixth' }), { code: 'rate_limited', retryable: true });
  assert.equal(paths.filter(([path]) => path.endsWith('/reply')).length, 5);
});

test('runtime confirms an inbox draft and sends through the official client exactly once', async t => {
  const requests = [];
  const origin = await localServer(t, (request, res) => {
    if (request.url.endsWith('/internal')) res.end('{"code":0,"tenant_access_token":"fixture-tenant"}');
    else res.end('{"code":0,"data":{"message_id":"om_reply","sender":{"id":"cli_test","tenant_key":"tenantA"}}}');
  });
  const directory = mkdtempSync(join(tmpdir(), 'ming-feishu-pipeline-'));
  const runtime = createConnectorRuntime({
    path: join(directory, 'connector.sqlite3'),
    fetch: serverFetch(origin, requests),
    resolveSecret: async () => credential,
    generateImReply: async () => '拟回复',
  });
  t.after(async () => { await runtime.close(); rmSync(directory, { recursive: true, force: true }); });
  const selected = await runtime.dispatch('im.bot.save', {
    label: '测试', enabled: true, credentialRef: 'im', appId: bot.appId, tenantKey: bot.tenantKey,
    botOpenId: 'ou_bot', groupAllowlist: ['oc_group'],
  });
  const listener = await startFeishuListener({ runtime, port: 0 });
  t.after(() => new Promise(resolve => listener.close(resolve)));
  const response = await fetch('http://127.0.0.1:' + listener.address().port + '/feishu/' + selected.id, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(event()),
  });
  assert.equal(response.status, 200);
  const inbox = await runtime.dispatch('im.inbox.list', { botId: selected.id });
  await runtime.dispatch('im.reply.preview', { botId: selected.id, id: inbox[0].id });
  assert.equal(await runtime.drainIm(), 1);
  const [reply] = await runtime.dispatch('im.reply.list', { botId: selected.id });
  assert.equal(requests.length, 0);
  await runtime.dispatch('im.reply.confirm', { botId: selected.id, id: reply.id, confirmed: true });
  assert.equal(await runtime.drainIm(), 1);
  const [sent] = await runtime.dispatch('im.reply.list', { botId: selected.id });
  assert.equal(sent.status, 'sent');
  assert.equal(requests.filter(([path]) => path.endsWith('/reply')).length, 1);
  assert.equal(JSON.parse(requests.at(-1)[1].body).uuid, reply.id);
  assert.equal(await runtime.drainIm(), 0);
});
