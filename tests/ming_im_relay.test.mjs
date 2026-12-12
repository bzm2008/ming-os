import test from 'node:test';
import assert from 'node:assert/strict';
import { mkdtemp, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { DesktopImRelay, ImRelayStore } from '../apps/ming-agent/lib/im-relay.mjs';

async function fixture(t, options = {}) {
  const directory = await mkdtemp(join(tmpdir(), 'ming-relay-test-'));
  const store = new ImRelayStore({directory});
  const calls = [];
  const controller = {listSessions: () => [], getEventsAfter: () => [], createSession: () => {},
    send: (...args) => calls.push(args), stop: (...args) => calls.push(args)};
  const relay = new DesktopImRelay(controller, {store,
    ticket: async () => ({hubUrl: 'https://im.test', token: 'fixture', userId: 'u1', expiresIn: 300}),
    fetch: async () => Response.json({commands: []}), ...options});
  t.after(async () => { await relay.close(); await rm(directory, {recursive: true, force: true}); });
  return {relay, store, calls, controller, directory};
}

test('退出登录使尚未完成的票据请求失效', async t => {
  let resolveTicket;
  const {relay} = await fixture(t, {ticket: () => new Promise(resolve => { resolveTicket = resolve; })});
  let syncs = 0;
  relay.fetch = async () => { syncs++; return Response.json({commands: []}); };
  const tick = relay.tick();
  relay.invalidate();
  resolveTicket({hubUrl: 'https://im.test', token: 'old-account', userId: 'u1', expiresIn: 300});
  await tick;
  assert.equal(syncs, 0);
  assert.equal(relay.session, undefined);
});

test('系统账户失效后，已有的云端票据也不能继续同步', async t => {
  let allowed = true;
  let syncs = 0;
  const {relay} = await fixture(t, {
    beforeSync: async () => {
      if (!allowed) throw new Error('系统账户已退出');
    },
    fetch: async () => { syncs++; return Response.json({commands: []}); },
  });
  await relay.tick();
  assert.equal(syncs, 1);
  assert.ok(relay.session);
  allowed = false;
  await relay.tick();
  assert.equal(syncs, 1);
});

test('绑定的微信会话先注册到已验证 SCA 身份，并拒绝其他账户认领', async t => {
  const {relay, store} = await fixture(t);
  const sessionId = crypto.randomUUID();
  assert.equal(relay.verifiedOwner(), undefined);
  await relay.tick();
  relay.registerLocalSession('u1', sessionId);
  assert.equal(store.owned('u1')[0].local_id, sessionId);
  assert.throws(() => relay.registerLocalSession('u2', sessionId), /归属无效/u);
  assert.doesNotThrow(() => relay.registerLocalSession('u1', sessionId));
});

test('退出登录后晚到的同步回复不会执行旧账户命令', async t => {
  let resolveResponse;
  const {relay, calls} = await fixture(t, {fetch: () => new Promise(resolve => { resolveResponse = resolve; })});
  const tick = relay.tick();
  while (!resolveResponse) await new Promise(resolve => setImmediate(resolve));
  relay.invalidate();
  resolveResponse(Response.json({commands: [{id: 'old-send', kind: 'send', sessionId: crypto.randomUUID(), text: '旧账户'}]}));
  await tick;
  assert.equal(calls.length, 0);
  assert.equal(relay.acks.length, 0);
});

test('会话归属、事件游标和已完成命令在重启后保留', async t => {
  const {relay, store, controller, calls, directory} = await fixture(t);
  const session = {id: crypto.randomUUID(), title: '私有会话'};
  controller.listSessions = () => [session];
  store.claim('u1', [session]);
  store.claim('u2', [session]);
  assert.equal(store.owned('u2').length, 0);
  const command = {id: 'message-1', kind: 'send', sessionId: session.id, text: '继续'};
  await relay.execute('u1', command);
  store.cursor('u1', session.id, 7);
  const second = new ImRelayStore({directory});
  t.after(() => second.close());
  assert.equal(second.owned('u1')[0].cursor, 7);
  assert.equal(second.command('u1', command.id).status, 'done');
  await relay.execute('u1', command);
  assert.equal(calls.length, 1);
});

test('把桌面主会话映射为跨渠道固定 main，并将远程命令路由回该本地会话', async t => {
  const localMainId = crypto.randomUUID();
  const {relay, store, controller, calls} = await fixture(t, {mainSessionId: () => localMainId});
  const session = {id: localMainId, title: '主会话'};
  controller.listSessions = () => [session];
  let published;
  relay.fetch = async (_url, request) => {
    published = JSON.parse(request.body).sessions;
    return Response.json({commands: []});
  };
  await relay.tick();
  assert.equal(published[0].id, 'main');
  assert.equal(store.owned('u1').find(item => item.remote_id === 'main').local_id, localMainId);
  await relay.execute('u1', {id: 'main-message', kind: 'send', sessionId: 'main', text: 'hello'});
  assert.equal(calls[0][0], localMainId);
});

test('升级旧桌面主会话映射时保留同步游标且不改变账户归属', async t => {
  const {store} = await fixture(t);
  const localMainId = crypto.randomUUID();
  const session = {id: localMainId, title: '旧主会话'};
  store.claim('u1', [session]);
  store.cursor('u1', localMainId, 42);

  store.claim('u1', [session], {mainSessionId: localMainId});
  const migrated = store.owned('u1').find(item => item.local_id === localMainId);
  assert.equal(migrated.remote_id, 'main');
  assert.equal(migrated.cursor, 42);

  store.claim('u2', [session], {mainSessionId: localMainId});
  assert.equal(store.owned('u2').length, 0);
});

test('操作结果不明确时保留失败状态，避免自动重复生成', async t => {
  let generated = 0;
  const {relay, store} = await fixture(t, {workspaceAction: () => { generated++; }});
  store.begin('u1', 'generation-1');
  const result = await relay.execute('u1', {id: 'generation-1', kind: 'workspace', action: 'feed.generate', payload: {}});
  assert.match(result.error, /结果待确认/);
  assert.equal(generated, 0);
});
