import assert from 'node:assert/strict';
import { EventEmitter } from 'node:events';
import { mkdtempSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import test from 'node:test';
import { createConnectorRuntime } from '../apps/ming-agent/lib/connector-runtime.mjs';

const callback = 'https://ilinkai.weixin.qq.com/scan';
const bindingData = {status: 'confirmed', bot_token: 'isolated-token', ilink_bot_id: 'bot@im.bot',
  ilink_user_id: 'alice@im.wechat', baseurl: 'https://ilinkai.weixin.qq.com'};
const text = (id, message, fields = {}) => ({
  client_id: id, message_type: 1, from_user_id: 'alice@im.wechat', to_user_id: 'bot@im.bot',
  item_list: [{type: 1, text_item: {text: message}}], context_token: 'reply-context', ...fields,
});

function fixture(t, fetch, {controller, now} = {}) {
  const directory = mkdtempSync(join(tmpdir(), 'ming-wechat-'));
  t.after(() => rmSync(directory, {recursive: true, force: true}));
  const saved = new Map();
  const linked = new Map();
  let owner = 'account-a';
  const sessions = new Map();
  const dispatched = new Map();
  const results = new Map();
  const fake = Object.assign(new EventEmitter(), {
    listSessions: () => [...sessions.values()],
    createSession(session) {
      assert.equal(linked.get(session.id), owner);
      sessions.set(session.id, session);
    },
    send(sessionId, message, {dispatchId}) {
      assert.equal(linked.get(sessionId), owner);
      if (!dispatched.has(dispatchId)) {
        const result = {status: 'completed', text: '收到：' + message};
        dispatched.set(dispatchId, {sessionId, message});
        results.set(dispatchId, result);
      }
      return {runId: dispatchId};
    },
    getRunReply(_sessionId, runId) { return results.get(runId); },
    stop() {},
  }, controller);
  const options = {
    path: join(directory, 'connectors.sqlite3'), fetch, now,
    imSession: async () => {
      if (!owner) throw new Error('signed out');
      return {hubUrl: 'https://worker.test', token: 'isolated-test-ticket', userId: owner};
    },
    storeSecret: async (kind, ref, input) => saved.set(kind + ':' + ref, JSON.parse(input)),
    resolveSecret: async (kind, ref) => saved.get(kind + ':' + ref),
    clearSecret: async (kind, ref) => saved.delete(kind + ':' + ref),
    wechat: {controller: fake, owner: () => owner, registerSession(user, id) {
      if (linked.has(id)) assert.equal(linked.get(id), user);
      linked.set(id, user);
    }},
  };
  const runtime = createConnectorRuntime(options);
  const bind = (action, payload) => runtime.dispatch('im.binding.' + action, payload);
  return {runtime, bind, saved, linked, dispatched, options, setOwner: value => { owner = value; }};
}

test('微信二维码、区域轮询和配对码仅通过腾讯接口，绑定凭据留在钥匙环', async t => {
  let step = 0;
  const {runtime, bind, saved} = fixture(t, async (url, request) => {
    assert.equal(request.redirect, 'error');
    assert.equal(request.headers.get('ilink-app-id'), 'bot');
    assert.equal(request.headers.get('authorization'), null);
    if (url.pathname.endsWith('/get_bot_qrcode')) {
      assert.equal(url.searchParams.get('bot_type'), '3');
      assert.deepEqual(JSON.parse(request.body), {local_token_list: []});
      return Response.json({qrcode: 'private-qr', qrcode_img_content: callback});
    }
    assert.equal(url.pathname, '/ilink/bot/get_qrcode_status');
    assert.equal(url.searchParams.get('qrcode'), 'private-qr');
    if (++step === 1) return Response.json({status: 'scaned_but_redirect', redirect_host: 'region.ilinkai.weixin.qq.com'});
    assert.equal(url.hostname, 'region.ilinkai.weixin.qq.com');
    if (step === 2) return Response.json({status: 'need_verifycode'});
    assert.equal(url.searchParams.get('verify_code'), '123456');
    return Response.json(bindingData);
  });
  try {
    const started = await bind('start', {platform: 'wechat'});
    assert.equal(started.status, 'pending');
    assert.match(started.qrUrl, /^data:image\/png;base64,iVBORw0KGgo/u);
    assert.equal((await bind('status', {id: started.id})).status, 'scanning');
    assert.equal((await bind('status', {id: started.id})).status, 'verification_required');
    const confirmed = await bind('verify', {id: started.id, code: '123456'});
    assert.equal(confirmed.status, 'connected');
    assert.equal(confirmed.providerRef, 'bot@im.bot');
    assert.doesNotMatch(JSON.stringify(confirmed), /private-qr|isolated-token|alice@/u);
    assert.equal([...saved.values()][0].token, 'isolated-token');
    await bind('disconnect', {id: started.id});
    assert.equal(saved.size, 0);
    assert.equal((await bind('list'))[0].status, 'disconnected');
  } finally { await runtime.close(); }
});

test('仅向绑定账户回复中文并持久去重，跳过群聊和其他发送者，精确识别大整数 ID', async t => {
  const responses = [];
  const sent = [];
  const {runtime, bind, dispatched, setOwner, linked, options} = fixture(t, async (url, request) => {
    if (url.pathname.endsWith('/get_bot_qrcode')) return Response.json({qrcode: 'qr', qrcode_img_content: callback});
    if (url.pathname.endsWith('/get_qrcode_status')) return Response.json(bindingData);
    assert.equal(request.headers.get('authorization'), 'Bearer isolated-token');
    const payload = JSON.parse(request.body);
    if (url.pathname.endsWith('/getupdates')) {
      assert.equal(payload.get_updates_buf, responses.length === 0 ? 'cursor-1' : '');
      return responses.shift() ?? Response.json({ret: 0, msgs: []});
    }
    assert.equal(url.pathname, '/ilink/bot/sendmessage');
    sent.push(payload.msg);
    return Response.json({ret: 0});
  });
  try {
    const {id} = await bind('start', {platform: 'wechat'});
    await bind('status', {id});
    const items = [text('same', '你好，世界'), text('same', '重复'),
      text('group', '群聊', {group_id: 'group-1'}), text('foreign', '别人的消息', {from_user_id: 'bob@im.wechat'}),
      text(undefined, '第一', {message_id: 'first'}), text(undefined, '第二', {message_id: 'second'})];
    responses.push(new Response(JSON.stringify({ret: 0, msgs: items, get_updates_buf: 'cursor-1'})
      .replace('"first"', '9007199254740992').replace('"second"', '9007199254740993')));
    await runtime.drainWechat();
    assert.deepEqual([...dispatched.values()].map(item => item.message), ['你好，世界', '第一', '第二']);
    assert.equal(linked.size, 1);
    assert.deepEqual(sent.map(item => item.item_list[0].text_item.text), ['收到：你好，世界', '收到：第一', '收到：第二']);
    assert.ok(sent.every(item => item.to_user_id === 'alice@im.wechat' && item.context_token === 'reply-context'));
    assert.equal(new Set(sent.map(item => item.client_id)).size, 3);
    setOwner('account-b');
    await runtime.drainWechat();
    assert.deepEqual(await bind('list'), []);
    await assert.rejects(bind('status', {id}), /找不到/u);
  } finally { await runtime.close(); }
  setOwner('account-a');
  const restarted = createConnectorRuntime(options);
  try {
    await restarted.drainWechat();
    assert.equal(dispatched.size, 3);
    assert.equal(sent.length, 3);
  } finally { await restarted.close(); }
});

test('扫码取消和本地过期会丢弃会话，拒绝把授权请求重定向给其他站点', async t => {
  let time = Date.now();
  const qr = async () => Response.json({qrcode: 'qr', qrcode_img_content: callback});
  let count = 0;
  const {runtime, bind} = fixture(t, async url => {
    assert.equal(url.hostname, 'ilinkai.weixin.qq.com');
    if (url.pathname.endsWith('/get_bot_qrcode')) return qr();
    count++;
    return Response.json({status: 'scaned_but_redirect', redirect_host: 'ilinkai.weixin.qq.com.example.test'});
  }, {now: () => time});
  try {
    let result = await bind('start', {platform: 'wechat'});
    await bind('cancel', {id: result.id});
    assert.equal((await bind('status', {id: result.id})).status, 'cancelled');
    result = await bind('start', {platform: 'wechat'});
    time += 300_000;
    assert.equal((await bind('status', {id: result.id})).status, 'expired');
    assert.equal(count, 0);
    result = await bind('start', {platform: 'wechat'});
    assert.equal((await bind('status', {id: result.id})).status, 'failed');
    assert.equal(count, 1);
  } finally { await runtime.close(); }
});

test('SCA 切换会丢弃旧账户未完成的拉取，送达结果不明的回复在重启后不会自动重发', async t => {
  let pulling;
  let batchRequest;
  let replies = 0;
  let phase = 'switch';
  const {runtime, bind, dispatched, setOwner, options} = fixture(t, async (url, request) => {
    if (url.pathname.endsWith('/get_bot_qrcode')) return Response.json({qrcode: 'qr', qrcode_img_content: callback});
    if (url.pathname.endsWith('/get_qrcode_status')) return Response.json(bindingData);
    if (url.pathname.endsWith('/getupdates')) {
      if (phase === 'switch') {
        batchRequest = request;
        return new Promise(resolve => { pulling = resolve; });
      }
      return Response.json({ret: 0, msgs: [text('after-switch', '切换后发送')]});
    }
    replies++;
    throw new Error('模拟发送成功后连接中断');
  });
  try {
    const {id} = await bind('start', {platform: 'wechat'});
    await bind('status', {id});
    const drain = runtime.drainWechat();
    while (!pulling) await new Promise(resolve => setImmediate(resolve));
    setOwner('account-b');
    runtime.invalidateWechat();
    assert.ok(batchRequest.signal.aborted);
    pulling(Response.json({ret: 0, msgs: [text('old', '旧账户私信')] }));
    await drain;
    assert.equal(dispatched.size, 0);

    setOwner('account-a');
    phase = 'send';
    await runtime.drainWechat();
    assert.deepEqual([...dispatched.values()].map(item => item.message), ['切换后发送']);
    assert.equal(replies, 1);
    assert.match((await bind('status', {id})).message, /送达状态待确认/u);
  } finally { await runtime.close(); }
  const restarted = createConnectorRuntime(options);
  try {
    await restarted.drainWechat();
    assert.equal(dispatched.size, 1);
    assert.equal(replies, 1);
  } finally { await restarted.close(); }
});
