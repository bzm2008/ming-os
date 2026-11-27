import test from 'node:test';
import assert from 'node:assert/strict';
import { mkdtempSync, readFileSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { createConnectorRuntime } from '../apps/ming-agent/lib/connector-runtime.mjs';

const methodId = 'feishu.doc.read';
const documentId = 'docxQA_Family';
const tenantKey = 'tenant-test';
const appId = 'cli_QATest';
const full = ({ eventId = 'evt1', messageId = 'om1', senderId = 'ou_user',
  chatId = 'oc_group', chatType = 'group', botId = 'ou_bot', text = '@_user_1 测试内容',
  token = 'fixture-token', authApp = appId } = {}) => JSON.stringify({
  schema: '2.0',
  header: { event_id: eventId, event_type: 'im.message.receive_v1', token, app_id: authApp, tenant_key: tenantKey },
  event: {
    sender: { sender_id: { open_id: senderId }, sender_type: 'user', tenant_key: tenantKey },
    message: { message_id: messageId, chat_type: chatType, chat_id: chatId, message_type: 'text',
      content: JSON.stringify({ text }), mentions: botId ? [{ key: '@_user_1', id: { open_id: botId } }] : [] },
  },
});

function fixture(t, overrides = {}) {
  const root = mkdtempSync(join(tmpdir(), 'ming-connector-'));
  const path = join(root, 'integrations.sqlite3');
  const live = new Set();
  t.after(() => { for (const runtime of live) runtime.close(); rmSync(root, { recursive: true, force: true }); });
  const requests = [];
  const resolveSecret = async (kind, ref) => {
    if (kind === 'feishu-im') return { verificationToken: 'fixture-token' };
    return { appId: 'cli_' + ref, appSecret: 'fixture-' + ref };
  };
  const options = {
    path, resolveSecret,
    async fetch(url, request) {
      requests.push([String(url), request]);
      if (request.method === 'POST') {
        return Response.json({ code: 0, tenant_access_token: 'tenant-' + JSON.parse(request.body).app_id, expire: 7200 });
      }
      return Response.json({ code: 0, data: { content: '外部文档正文' } });
    },
    ...overrides,
  };
  const open = () => {
    const runtime = createConnectorRuntime(options);
    live.add(runtime);
    return runtime;
  };
  const close = runtime => { live.delete(runtime); runtime.close(); };
  return { open, close, path, requests };
}

async function account(runtime, credentialRef, enabled = true) {
  return runtime.dispatch('connector.account.save', { label: credentialRef, credentialRef, enabled });
}

async function grant(runtime, accountId, allowed = true) {
  return runtime.dispatch('connector.method.set', { accountId, methodId, allowed });
}

function invoke(runtime, accountId, input = { documentId }) {
  return runtime.dispatch('connector.invoke', { accountId, methodId, input });
}

async function bot(runtime, overrides = {}) {
  return runtime.dispatch('im.bot.save', {
    label: '飞书测试 Bot', credentialRef: 'qa-im', appId, tenantKey, botOpenId: 'ou_bot', enabled: true,
    directAllowlist: ['ou_user'], groupAllowlist: ['oc_group'], ...overrides,
  });
}

test('delimits Feishu document use by account and method and sends only the official read request', async t => {
  const { open, path, requests } = fixture(t);
  const runtime = open();
  const a = await account(runtime, 'docA');
  const b = await account(runtime, 'docB');
  await assert.rejects(invoke(runtime, a.id), { code: 'permission_denied' });
  await grant(runtime, a.id);
  const result = await invoke(runtime, a.id);
  assert.deepEqual(result, { documentId, text: '外部文档正文', truncated: false, trust: 'external' });
  await invoke(runtime, a.id);
  assert.deepEqual(requests.map(([url, request]) => [url, request.method]), [
    ['https://open.feishu.cn/open-apis/auth/v3/tenant_access_token/internal', 'POST'],
    ['https://open.feishu.cn/open-apis/docx/v1/documents/docxQA_Family/raw_content', 'GET'],
    ['https://open.feishu.cn/open-apis/docx/v1/documents/docxQA_Family/raw_content', 'GET'],
  ]);
  assert.equal(requests[1][1].headers.Authorization, 'Bearer tenant-cli_docA');
  assert.equal(requests[1][1].redirect, 'error');
  await assert.rejects(invoke(runtime, b.id), { code: 'permission_denied' });
  await assert.rejects(runtime.dispatch('connector.invoke', {
    accountId: a.id, methodId: 'feishu.doc.write', input: { documentId },
  }), { code: 'unsupported_method' });
  await assert.rejects(invoke(runtime, a.id, { documentId: '../../user' }), { code: 'invalid_input' });
  await grant(runtime, b.id);
  await runtime.dispatch('connector.account.remove', { id: a.id });
  assert.equal((await invoke(runtime, b.id)).text, result.text);
  assert.equal(requests.at(-1)[1].headers.Authorization, 'Bearer tenant-cli_docB');
  const state = await runtime.dispatch('connector.list');
  assert.equal(state.accounts.length, 1);
  assert.equal(state.methods[0].methodId, methodId);
  assert.equal(state.methods[0].actionClass, 'read');
  assert.ok(state.methods[0].preview);
  assert.doesNotMatch(JSON.stringify(state), /tenant-cli|fixture-doc/);
  for (const file of [path, path + '-wal']) assert.ok(!readFileSync(file).includes('fixture-doc'));
});

test('dispatches public GitHub/Gitee and named GitHub routes with provider-scoped grants', async t => {
  const requests = [];
  const {open} = fixture(t, {
    resolveSecret: async (kind, ref) => {
      assert.deepEqual([kind, ref], ['github', 'qaGithub']);
      return {token: 'ghp_fixture'};
    },
    fetch: async (url, request) => {
      const headers = new Headers(request.headers);
      requests.push([url.toString(), headers.get('Authorization')]);
      return Response.json({full_name:'demo/repo', name:'repo', owner:{login:'demo'}, default_branch:'main', private:false});
    },
  });
  const runtime = open();
  const input = {owner:'demo', repo:'repo'};
  const get = (methodId, accountId) => runtime.dispatch('connector.invoke', {methodId, accountId, input});
  const methods = (await runtime.dispatch('connector.list')).methods;
  assert.ok(methods.some(method => method.methodId === 'github.repo.read'));
  assert.ok(methods.some(method => method.methodId === 'gitee.issue.read'));
  const account = await runtime.dispatch('connector.account.save', {connectorId:'github', label:'GitHub fixture',
    credentialRef:'qaGithub', enabled:true});
  await assert.rejects(get('github.repo.read', account.id), {code:'permission_denied'});
  await assert.rejects(runtime.dispatch('connector.method.set', {accountId:account.id, methodId:'feishu.doc.read', allowed:true}),
    {code:'permission_denied'});
  await assert.rejects(get('gitee.repo.read', account.id), {code:'permission_denied'});
  await runtime.dispatch('connector.method.set', {accountId:account.id, methodId:'github.repo.read', allowed:true});
  assert.equal((await get('github.repo.read')).repository.fullName, 'demo/repo');
  assert.equal((await get('gitee.repo.read')).repository.fullName, 'demo/repo');
  assert.equal((await get('github.repo.read', account.id)).repository.fullName, 'demo/repo');
  assert.deepEqual(requests, [
    ['https://api.github.com/repos/demo/repo', null],
    ['https://gitee.com/api/v5/repos/demo/repo', null],
    ['https://api.github.com/repos/demo/repo', 'Bearer ghp_fixture'],
  ]);
});

test('disabling an account during a pending request suppresses the result and changing reference removes grants', async t => {
  let release;
  let entered;
  const start = new Promise(resolve => { entered = resolve; });
  const fx = fixture(t, { async fetch(url) {
    if (String(url).endsWith('/internal')) return Response.json({ code: 0, tenant_access_token: 'tenant-fixture', expire: 100 });
    entered();
    return new Promise(resolve => { release = () => resolve(Response.json({ code: 0, data: { content: 'withdrawn' } })); });
  } });
  const runtime = fx.open();
  const a = await account(runtime, 'docA');
  await grant(runtime, a.id);
  const reading = invoke(runtime, a.id);
  await start;
  await runtime.dispatch('connector.account.save', { id: a.id, label: '新帐号', credentialRef: 'docNew', enabled: false });
  release();
  await assert.rejects(reading, { code: 'permission_denied' });
  await runtime.dispatch('connector.account.save', { id: a.id, label: '新帐号', credentialRef: 'docNew', enabled: true });
  await assert.rejects(invoke(runtime, a.id), { code: 'permission_denied' });
});

test('IM authenticates the tenant, requires explicit activation, private allowlists and structured group @', async t => {
  const { open } = fixture(t);
  const runtime = open();
  const disabled = await bot(runtime, { enabled: false });
  assert.deepEqual(await runtime.receiveFeishu(disabled.id, full()), { status: 'disabled' });
  const live = await bot(runtime, { id: disabled.id });
  await assert.rejects(runtime.receiveFeishu(live.id, full({ token: 'other' })), { code: 'verification_failed' });
  await assert.rejects(runtime.receiveFeishu(live.id, full({ authApp: 'cli_foreign' })), { code: 'verification_failed' });
  await assert.rejects(runtime.receiveFeishu(live.id, JSON.stringify({ encrypt: 'opaque' })), { code: 'invalid_event' });
  assert.deepEqual(await runtime.receiveFeishu(live.id, full({ botId: 'ou_other' })), { status: 'ignored' });
  assert.deepEqual(await runtime.receiveFeishu(live.id, full({ chatId: 'oc_other' })), { status: 'ignored' });
  assert.deepEqual(await runtime.receiveFeishu(live.id, full({ chatType: 'p2p', senderId: 'ou_other' })), { status: 'ignored' });
  const challenge = JSON.stringify({ type: 'url_verification', token: 'fixture-token', challenge: 'challengeQA' });
  assert.deepEqual(await runtime.receiveFeishu(live.id, challenge), { challenge: 'challengeQA' });
  const accepted = await runtime.receiveFeishu(live.id, full({ text: '@_user_1 /run 本机操作' }));
  assert.equal(accepted.status, 'accepted');
  const result = await runtime.dispatch('im.inbox.list', { botId: live.id });
  assert.equal(result.length, 1);
  assert.equal(result[0].text, '/run 本机操作');
  assert.equal(result[0].trust, 'external');
  assert.equal(result[0].canExecuteCommands, false);
});

test('IM deduplication persists across reopen and conversation IDs are isolated per bot and origin', async t => {
  const { open, close } = fixture(t);
  let runtime = open();
  const a = await bot(runtime);
  const b = await bot(runtime, { credentialRef: 'qa-im-b' });
  const group = await runtime.receiveFeishu(a.id, full());
  close(runtime);
  runtime = open();
  assert.deepEqual(await runtime.receiveFeishu(a.id, full()), { status: 'duplicate' });
  assert.deepEqual(await runtime.receiveFeishu(a.id, full({ eventId: 'retry-new-header' })), { status: 'duplicate' });
  const repeat = await runtime.receiveFeishu(a.id, full({ eventId: 'evt2', messageId: 'om2' }));
  assert.equal(repeat.conversationId, group.conversationId);
  const direct = await runtime.receiveFeishu(a.id, full({ eventId: 'evt3', messageId: 'om3', chatType: 'p2p' }));
  const otherBot = await runtime.receiveFeishu(b.id, full());
  assert.notEqual(direct.conversationId, group.conversationId);
  assert.notEqual(otherBot.conversationId, group.conversationId);
  assert.equal((await runtime.dispatch('im.inbox.list', { botId: a.id })).length, 3);
  assert.equal((await runtime.dispatch('im.inbox.list', { botId: b.id })).length, 1);
  assert.deepEqual(await runtime.dispatch('im.inbox.list', { botId: b.id, conversationId: group.conversationId }), []);
});

test('ignores an incoming delivery if the robot is disabled while its credential is being looked up', async t => {
  let resolveToken;
  const { open } = fixture(t, { resolveSecret: () => new Promise(resolve => { resolveToken = resolve; }) });
  const runtime = open();
  const original = await bot(runtime);
  const ingress = runtime.receiveFeishu(original.id, full());
  await bot(runtime, { id: original.id, enabled: false });
  resolveToken({ verificationToken: 'fixture-token' });
  assert.deepEqual(await ingress, { status: 'disabled' });
  assert.deepEqual(await runtime.dispatch('im.inbox.list', { botId: original.id }), []);
});

test('uses a bounded textual preview and sanitizes upstream failures', async t => {
  let fail = false;
  const { open } = fixture(t, { async fetch(url) {
    if (String(url).endsWith('/internal')) return Response.json({ code: 0, tenant_access_token: 'test-tenant', expire: 100 });
    if (fail) return Response.json({ secret: 'fixture-upstream-response-do-not-expose' }, { status: 403 });
    return Response.json({ code: 0, data: { content: '字'.repeat(23999) + '🎉' } });
  } });
  const runtime = open();
  const selected = await account(runtime, 'docA');
  await grant(runtime, selected.id);
  const preview = await invoke(runtime, selected.id);
  assert.equal(preview.text.length, 23999);
  assert.equal(preview.truncated, true);
  fail = true;
  await assert.rejects(invoke(runtime, selected.id), error => error.code === 'upstream_denied' && !error.message.includes('fixture'));
});

test('shares an app read rate limit across account aliases and recognizes the official limit code', async t => {
  let clock = 0;
  let rawReads = 0;
  const { open } = fixture(t, {
    now: () => clock,
    resolveSecret: async () => ({ appId: 'cli_shared', appSecret: 'fixture' }),
    async fetch(url) {
      if (String(url).endsWith('/internal')) return Response.json({ code: 0, tenant_access_token: 'test-tenant', expire: 600 });
      rawReads++;
      if (rawReads === 6) return Response.json({ code: 99991400 }, { status: 400 });
      return Response.json({ code: 0, data: { content: '字' } });
    },
  });
  const runtime = open();
  const first = await account(runtime, 'docA');
  const second = await account(runtime, 'docB');
  await grant(runtime, first.id);
  await grant(runtime, second.id);
  for (let index = 0; index < 5; index++) await invoke(runtime, first.id);
  await assert.rejects(invoke(runtime, second.id), { code: 'rate_limited' });
  assert.equal(rawReads, 5);
  clock += 1100;
  await assert.rejects(invoke(runtime, second.id), { code: 'rate_limited' });
  assert.equal(rawReads, 6);
});
