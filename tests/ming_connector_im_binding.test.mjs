import assert from 'node:assert/strict';
import { mkdtempSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import test from 'node:test';
import { createConnectorRuntime } from '../apps/ming-agent/lib/connector-runtime.mjs';
import { parseConnectorSecret, secretKey } from '../apps/ming-agent/lib/connector-secrets.mjs';

test('persists desktop IM bindings and delegates lifecycle to the preset Worker', async t => {
  const root = mkdtempSync(join(tmpdir(), 'ming-im-binding-'));
  t.after(() => rmSync(root, {recursive: true, force: true}));
  const requests = [];
  const opened = [];
  const runtime = createConnectorRuntime({path: join(root, 'connectors.sqlite3'), imHubUrl: 'https://worker.test',
    openExternal: async url => opened.push(url),
    fetch: async (url, init = {}) => {
      requests.push([String(url), init.method, init.body]);
      if (init.method === 'POST' && String(url).endsWith('/start')) return Response.json({id: 'bind_1', status: 'pending', authorization_url: 'https://auth.test/1', qr_url: 'data:image/png;base64,abc', account_label: 'Test', accessToken: 'secret'});
      if (init.method === 'GET') return Response.json({status: 'connected', account: 'alice'});
      if (init.method === 'POST') return Response.json({status: 'cancelled'});
      return Response.json({status: 'disconnected'});
    },
  });
  try {
    const started = await runtime.dispatch('im.binding.start', {platform: 'wechat'});
    assert.equal(started.id, 'bind_1');
    assert.deepEqual(opened, []);
    assert.equal('accessToken' in started, false);
    assert.equal(started.qrUrl, 'data:image/png;base64,abc');
    assert.equal(started.accountLabel, 'Test');
    assert.deepEqual(await runtime.dispatch('im.binding.status', {id: 'bind_1'}), {
      id: 'bind_1', platform: 'wechat', status: 'connected', qrUrl: 'data:image/png;base64,abc', accountLabel: 'Test',
    });
    const listed = await runtime.dispatch('im.binding.list');
    assert.equal(listed.length, 1);
    assert.deepEqual(listed[0], {...listed[0], id: 'bind_1', platform: 'wechat', status: 'connected'});
    await runtime.dispatch('im.binding.cancel', {id: 'bind_1'});
    await runtime.dispatch('im.binding.disconnect', {id: 'bind_1'});
    assert.deepEqual(requests.map(([url, method]) => [url, method]), [
      ['https://worker.test/api/im/bind/start', 'POST'], ['https://worker.test/api/im/bind/bind_1', 'GET'],
      ['https://worker.test/api/im/bind/bind_1/cancel', 'POST'], ['https://worker.test/api/im/bind/bind_1', 'DELETE'],
    ]);
  } finally { await runtime.close(); }
});

test('uses the SCA-provided Hub and keeps binding records scoped to the current account', async t => {
  const root = mkdtempSync(join(tmpdir(), 'ming-im-binding-sca-'));
  t.after(() => rmSync(root, {recursive: true, force: true}));
  let userId = 'account-a';
  const runtime = createConnectorRuntime({path: join(root, 'connectors.sqlite3'),
    imSession: async () => ({hubUrl: 'https://worker.test', token: 'isolated-ticket', userId}),
    fetch: async (url, init) => {
      assert.equal(url.origin, 'https://worker.test');
      assert.equal(init.headers.get('authorization'), 'Bearer isolated-ticket');
      return Response.json({id: 'bound-qr', status: 'pending'});
    },
  });
  try {
    await runtime.dispatch('im.binding.start', {platform: 'feishu'});
    assert.equal((await runtime.dispatch('im.binding.list'))[0].id, 'bound-qr');
    userId = 'account-b';
    assert.deepEqual(await runtime.dispatch('im.binding.list'), []);
    await assert.rejects(runtime.dispatch('im.binding.status', {id: 'bound-qr'}), /找不到/);
  } finally { await runtime.close(); }
});

test('uses locally hosted official-provider flows for binding and account-scoped listings', async t => {
  const root = mkdtempSync(join(tmpdir(), 'ming-im-local-provider-'));
  t.after(() => rmSync(root, {recursive: true, force: true}));
  let owner = 'account-a';
  const bindingOwner = owner;
  const calls = [];
  const provider = {
    find: (userId, id) => userId === bindingOwner && id === 'local-bind' ? {id} : undefined,
    start: userId => { calls.push(['start', userId]); return {id: 'local-bind', platform: 'wecom', status: 'pending'}; },
    status: (userId, id) => { calls.push(['status', userId, id]); return {id, platform: 'wecom', status: 'connected'}; },
    finish: (userId, id, state) => { calls.push(['finish', userId, id, state]); return {id, platform: 'wecom', status: state}; },
    list: userId => userId === bindingOwner ? [{id: 'local-bind', platform: 'wecom', status: 'connected'}] : [],
  };
  const runtime = createConnectorRuntime({path: join(root, 'connectors.sqlite3'), providers: {wecom: provider},
    imSession: async () => ({hubUrl: 'https://worker.test', token: 'isolated-ticket', userId: owner}),
    fetch: async () => { throw new Error('Local provider must not call the Worker QR binding route.'); },
  });
  try {
    assert.deepEqual(await runtime.dispatch('im.binding.start', {platform: 'wecom'}), {
      id: 'local-bind', platform: 'wecom', status: 'pending',
    });
    assert.equal((await runtime.dispatch('im.binding.status', {id: 'local-bind'})).status, 'connected');
    owner = 'account-b';
    assert.deepEqual(await runtime.dispatch('im.binding.list'), []);
    await assert.rejects(runtime.dispatch('im.binding.status', {id: 'local-bind'}), /找不到/);
    assert.deepEqual(calls, [['start', 'account-a'], ['status', 'account-a', 'local-bind']]);
  } finally { await runtime.close(); }
});

test('prefers SCA-authenticated local providers when the legacy Hub URL is also configured', async t => {
  const root = mkdtempSync(join(tmpdir(), 'ming-im-local-with-legacy-'));
  t.after(() => rmSync(root, {recursive: true, force: true}));
  const calls = [];
  const provider = {
    find: (_userId, id) => id === 'local-bind' ? {id} : undefined,
    start: userId => { calls.push(['start', userId]); return {id: 'local-bind', platform: 'wechat', status: 'pending'}; },
    status: (userId, id) => { calls.push(['status', userId, id]); return {id, platform: 'wechat', status: 'connected'}; },
    finish: () => ({status: 'disconnected'}),
    list: () => [{id: 'local-bind', platform: 'wechat', status: 'connected'}],
  };
  const runtime = createConnectorRuntime({path: join(root, 'connectors.sqlite3'), imHubUrl: 'https://legacy-worker.test',
    providers: {wechat: provider}, imSession: async () => ({hubUrl: 'https://sca-worker.test', token: 'sca-ticket', userId: 'account-a'}),
    fetch: async () => { throw new Error('SCA-authenticated local providers must not use the legacy Worker route.'); },
  });
  try {
    assert.equal((await runtime.dispatch('im.binding.start', {platform: 'wechat'})).id, 'local-bind');
    assert.equal((await runtime.dispatch('im.binding.status', {id: 'local-bind'})).status, 'connected');
    assert.deepEqual(calls, [['start', 'account-a'], ['status', 'account-a', 'local-bind']]);
  } finally { await runtime.close(); }
});

test('routes Feishu PersonalAgent QR binding through the shared IM contract and system secret kind', async t => {
  const root = mkdtempSync(join(tmpdir(), 'ming-feishu-personal-agent-'));
  t.after(() => rmSync(root, {recursive: true, force: true}));
  const credentials = {appId: 'cli_0123456789abcdef', appSecret: 'fixture-secret', openId: 'ou_fixture', domain: 'feishu'};
  const secrets = new Map();
  const calls = [];
  const controller = {
    on() {}, off() {},
    listSessions: () => [], createSession() {}, send() { throw new Error('no incoming message expected'); },
    stop() {}, getRunReply() { return null; },
  };
  const runtime = createConnectorRuntime({path: join(root, 'connectors.sqlite3'), imHubUrl: 'https://legacy-worker.test',
    imSession: async () => ({hubUrl: 'https://worker.test', token: 'sca-ticket', userId: 'account-a'}),
    feishuBot: {controller, owner: () => 'account-a', registerSession() {}, api: {
      start: async () => ({deviceCode: 'device', domain: 'feishu', qrUrl: 'data:image/png;base64,fixture', interval: 1000, expiresIn: 600000}),
      status: async () => ({status: 'connected', credentials}),
      connect: async () => ({ready: true, start() {}, waitUntilReady() {}, close() {}}),
      reply: async () => ({status: 'sent'}), close() {},
    }},
    storeSecret: async (kind, key, value) => secrets.set(kind + ':' + key, JSON.parse(value.toString('utf8'))),
    resolveSecret: async (kind, key) => secrets.get(kind + ':' + key),
    clearSecret: async (kind, key) => secrets.delete(kind + ':' + key),
    fetch: async () => { calls.push('worker'); throw new Error('local PersonalAgent binding must not use Worker binding routes'); },
  });
  try {
    assert.deepEqual(secretKey('feishu-bot', 'fs_fixture'), [
      'application', 'ming-agent', 'component', 'connectors', 'kind', 'feishu-bot', 'reference', 'fs_fixture',
    ]);
    assert.deepEqual(parseConnectorSecret('feishu-bot', credentials), credentials);
    const pending = await runtime.dispatch('im.binding.start', {platform: 'feishu'});
    assert.equal(pending.status, 'pending');
    assert.equal(pending.qrUrl, 'data:image/png;base64,fixture');
    const connected = await runtime.dispatch('im.binding.status', {id: pending.id});
    assert.equal(connected.status, 'connected');
    assert.deepEqual((await runtime.dispatch('im.binding.list')).map(item => item.id), [pending.id]);
    assert.deepEqual(calls, []);
    await runtime.dispatch('im.binding.disconnect', {id: pending.id});
    assert.equal(secrets.size, 0);
  } finally { await runtime.close(); }
});
