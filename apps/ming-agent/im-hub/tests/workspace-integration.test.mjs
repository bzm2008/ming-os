import test from 'node:test';
import assert from 'node:assert/strict';
import { chmod, mkdir, mkdtemp, readFile, rm, writeFile } from 'node:fs/promises';
import { createServer } from 'node:http';
import { once } from 'node:events';
import { join } from 'node:path';
import { setTimeout as delay } from 'node:timers/promises';
import { conversationName } from '../src/session-auth.mjs';
import { createWorkspace, ticket } from './workspace-fixture.mjs';

function receiver(socket) {
  const queue = [];
  let notify;
  socket.addEventListener('message', event => { queue.push(JSON.parse(event.data)); notify?.(); });
  return async type => {
    const deadline = Date.now() + 5000;
    while (Date.now() < deadline) {
      const at = queue.findIndex(value => value.type === type);
      if (at >= 0) return queue.splice(at, 1)[0];
      await new Promise(resolve => { const timer = setTimeout(resolve, 20); notify = () => { clearTimeout(timer); resolve(); }; });
    }
    throw new Error(`Timed out waiting for ${type}: ${JSON.stringify(queue)}`);
  };
}

test('pre-upgrade history remains readable with its original account and pagination', async t => {
  const mf = await createWorkspace(t);
  const user = await ticket('u1');
  const other = await ticket('u2');
  const legacySubject = await ticket('legacy');
  const conv = await mf.getDurableObjectNamespace('CONV');
  const archived = conv.getByName(conversationName('u1', 'main'));
  const archivedResponse = await archived.fetch('https://im.test/ws', {
    headers: {Upgrade: 'websocket', 'x-ming-authenticated-user': 'u1'},
  });
  const socket = archivedResponse.webSocket;
  socket.accept();
  t.after(() => socket.close());
  const next = receiver(socket);
  socket.send(JSON.stringify({type: 'hello', token: user}));
  await next('welcome');
  for (const [id, body] of [['before1', '旧会话第一条'], ['before2', '旧会话第二条']]) {
    socket.send(JSON.stringify({type: 'msg', client_msg_id: id, kind: 'text', body}));
    await next('msg');
  }
  const archive = (token, query) => mf.dispatchFetch(`https://im.test/api/history/archive?${query}`, {
    headers: {Authorization: `Bearer ${token}`},
  });
  const first = await (await archive(user, 'session=main&limit=1')).json();
  assert.deepEqual(first.messages.map(message => message.body.text), ['旧会话第一条']);
  const second = await (await archive(user, `session=main&after=${first.next_seq}`)).json();
  assert.deepEqual(second.messages.map(message => message.body.text), ['旧会话第二条']);
  assert.deepEqual((await (await archive(other, 'session=main')).json()).messages, []);
  assert.equal((await archive(legacySubject, 'session=main')).status, 401);
  assert.equal((await archive(user, 'session=main&after=0.5')).status, 400);
});

test('SCA workspace queues once, relays runtime to the right session, persists Feed, and isolates accounts', async t => {
  const mf = await createWorkspace(t);
  const user = await ticket('u1');
  const relay = await ticket('u1', 'im:relay');
  const other = await ticket('u2');
  const api = (path, token = user, body) => mf.dispatchFetch(`https://im.test${path}`, {method: body ? 'POST' : 'GET',
    headers: {Authorization: `Bearer ${token}`, 'content-type': 'application/json'}, ...(body ? {body: JSON.stringify(body)} : {})});
  const created = await (await api('/api/sessions', user, {title: '记账本'})).json();
  const binding = await (await api('/api/im/bind/start', user, {platform: 'wechat'})).json();
  assert.match(binding.id, /^[a-f0-9]{24}$/u);
  assert.equal((await (await api(`/api/im/bind/${binding.id}`)).json()).status, 'pending');
  assert.equal((await api(`/api/im/bind/${binding.id}`, other)).status, 404);
  assert.equal((await (await api(`/api/im/bind/${binding.id}/cancel`, user, {})).json()).status, 'cancelled');
  const second = await (await api('/api/sessions', user, {title: '另一个会话'})).json();
  const otherSessions = (await (await api('/api/sessions', other)).json()).sessions;
  assert.deepEqual(otherSessions.map(item => item.id), ['main']);
  const socketResponse = await mf.dispatchFetch(`https://im.test/ws?session=${created.id}&token=${user}`, {headers: {Upgrade: 'websocket'}});
  const socket = socketResponse.webSocket;
  socket.accept();
  const next = receiver(socket);
  socket.send(JSON.stringify({type: 'hello', token: user, since_seq: 0}));
  await next('welcome');
  const request = {type: 'msg', kind: 'text', client_msg_id: 'message1', body: '做记账本', model_id: 'qa/ledger-model'};
  request.model_policy = {
    main: {model: request.model_id, effort: 'auto'},
    child: {model: 'auto', effort: 'medium'},
    grandchild: {model: 'auto', effort: 'high'},
  };
  socket.send(JSON.stringify(request));
  const message = await next('msg');
  assert.equal(message.session_id, created.id);
  socket.send(JSON.stringify(request));
  await next('msg');
  socket.send(JSON.stringify({...request, model_id: 'auto'}));
  assert.equal((await next('error')).code, 'invalid_message');
  const sync = {hostId: 'desktop1', sessions: [], events: [], acks: []};
  assert.equal((await api('/api/relay/sync', user, sync)).status, 403);
  const queued = await (await api('/api/relay/sync', relay, sync)).json();
  assert.equal(queued.commands.length, 1);
  assert.equal(queued.commands[0].id, 'message1');
  assert.equal(queued.commands[0].modelId, 'qa/ledger-model');
  assert.deepEqual(queued.commands[0].policy, request.model_policy);
  const runId = crypto.randomUUID();
  const event = {sessionId: created.id, runId, seq: 1, kind: 'text', text: '已完成记账本'};
  const workspace = {feed: {preferences: {prompt: '科技'}, editions: [{id: 'ed1', title: '今日阅读', status: 'completed', units: [{id: 'unit1', title: '知识', summary: '摘要', content: '正文'}]}]}, ideas: [], resources: []};
  const completed = {...sync, events: [event], acks: [{id: 'message1'}], workspace};
  assert.equal((await api('/api/relay/sync', relay, completed)).status, 200);
  const runtime = await next('runtime');
  assert.equal(runtime.event.text, '已完成记账本');
  assert.equal((await (await api('/api/relay/sync', relay, completed)).json()).commands.length, 0);
  const history = await (await api(`/api/history?session=${created.id}&after=0&limit=200`)).json();
  assert.equal(history.messages.length, 2);
  assert.equal((await (await api(`/api/history?session=${second.id}`)).json()).messages.length, 0);
  assert.equal((await (await api('/api/workspace')).json()).feed.editions[0].units[0].content, '正文');
  assert.equal((await (await api('/api/workspace', other)).json()).feed.editions.length, 0);
  socket.send(JSON.stringify({type: 'stop', client_msg_id: 'stop1', run_id: runId}));
  let pending;
  for (let i = 0; i < 5; i++) {
    pending = await (await api('/api/relay/sync', relay, sync)).json();
    if (pending.commands.length) break;
  }
  assert.equal(pending.commands[0].kind, 'stop');
  assert.equal(pending.commands[0].sessionId, created.id);
  const feedAction = {client_msg_id: 'feed-action-1', action: 'feed.react', payload: {editionId: 'ed1', unitId: 'unit1', saved: true}};
  await api('/api/workspace/action', user, feedAction);
  await api('/api/workspace/action', user, feedAction);
  const queuedActions = await (await api('/api/relay/sync', relay, sync)).json();
  assert.equal(queuedActions.commands.filter(item => item.id === 'feed-action-1').length, 1);
  socket.close();
});

test('each account receives a stable main conversation before creating optional sessions', async t => {
  const mf = await createWorkspace(t);
  const user = await ticket('main-user');
  const other = await ticket('other-main-user');
  const api = (token, path = '/api/sessions') => mf.dispatchFetch(`https://im.test${path}`, {
    headers: {Authorization: `Bearer ${token}`},
  });
  assert.notEqual((await api(user, '/api/history?session=main')).status, 404);
  const first = await (await api(user)).json();
  const second = await (await api(user)).json();
  const isolated = await (await api(other)).json();
  assert.equal(first.sessions[0].id, 'main');
  assert.equal(second.sessions[0].id, 'main');
  assert.equal(isolated.sessions[0].id, 'main');
});

test('problem reports require an SCA account, validate inputs, and stay isolated per account', async t => {
  const mf = await createWorkspace(t);
  const user = await ticket('feedback-user');
  const other = await ticket('feedback-other');
  const relay = await ticket('feedback-user', 'im:relay');
  const legacy = await ticket('legacy');
  const api = (token, body) => mf.dispatchFetch('https://im.test/api/feedback', {
    method: 'POST', headers: {Authorization: `Bearer ${token}`, 'content-type': 'application/json'},
    body: JSON.stringify(body),
  });
  const submitted = await api(user, {
    description: '点击检查更新后没有反应。', platform: 'darwin', appVersion: '1.2.3', sessionId: 'main',
    diagnostics: {hostOnline: true, osVersion: 'macOS 15', secret: 'must not be stored'},
  });
  assert.equal(submitted.status, 201);
  const accepted = await submitted.json();
  assert.match(accepted.id, /^[0-9a-f-]{36}$/u);
  assert.equal(Number.isFinite(accepted.createdAt), true);

  assert.equal((await api(relay, {description: 'relay 不应提交', platform: 'web', appVersion: '1'})).status, 403);
  assert.equal((await api(other, {description: '', platform: 'web', appVersion: '1'})).status, 400);
  assert.equal((await api(user, {description: 'x'.repeat(4001), platform: 'web', appVersion: '1'})).status, 400);
  assert.equal((await api(user, {description: '问题', platform: 'plan9', appVersion: '1'})).status, 400);
  assert.equal((await api(user, {description: '问题', platform: 'web', appVersion: '1', sessionId: 'bad id'})).status, 400);
  assert.equal((await api(legacy, {description: '问题', platform: 'web', appVersion: '1'})).status, 401);
  assert.equal((await mf.dispatchFetch('https://im.test/api/feedback', {method: 'POST',
    headers: {'content-type': 'application/json'}, body: JSON.stringify({description: '匿名'})})).status, 401);
});

test('production feedback only forwards authenticated reports and returns the SCA receipt', async t => {
  const user = await ticket('123');
  const relay = await ticket('123', 'im:relay');
  const received = [];
  const mf = await createWorkspace(t, {feedbackService: async request => {
    received.push({url: request.url, authenticated: request.headers.get('Authorization') === `Bearer ${user}`,
      body: await request.json()});
    return Response.json({id: '25'}, {status: 201});
  }});
  const send = (token, description) => mf.dispatchFetch('https://im.test/api/feedback', {
    method: 'POST', headers: {Authorization: `Bearer ${token}`, 'content-type': 'application/json'},
    body: JSON.stringify({description, platform: 'web', appVersion: 'web', sessionId: 'private-session'}),
  });
  assert.equal((await send('anonymous', 'test')).status, 401);
  assert.equal((await send(relay, 'test')).status, 403);
  assert.equal((await send(user, 'x'.repeat(17 * 1024))).status, 413);
  const result = await send(user, '无法打开设置');
  assert.equal(result.status, 201, JSON.stringify(received));
  assert.deepEqual(await result.json(), {id: '25'});
  assert.deepEqual(received, [{url: 'https://sca-hub.cn/api/ming-agent/auth/im/feedback', authenticated: true,
    body: {description: '无法打开设置', platform: 'web', appVersion: 'web'}}]);
});

test('offline host history remains paginated and a replacement host cannot receive its new commands', {timeout: 40_000}, async t => {
  const mf = await createWorkspace(t);
  const user = await ticket('host-switch');
  const relay = await ticket('host-switch', 'im:relay');
  const session = 'original';
  const runId = 'original-run';
  const api = (path, token, body) => mf.dispatchFetch(`https://im.test${path}`, {method: body ? 'POST' : 'GET',
    headers: {Authorization: `Bearer ${token}`, 'content-type': 'application/json'},
    ...(body ? {body: JSON.stringify(body)} : {})});
  const hostKey = 'c'.repeat(64);
  const sync = (hostId, sessions = [], events = []) => api('/api/relay/sync', relay, {hostId, hostKey, sessions, events, acks: []});
  const events = Array.from({length: 4}, (_, i) => ({sessionId: session, runId, seq: i + 1, kind: 'text', text: '账'.repeat(120_000)}));
  assert.equal((await sync('old-host', [{id: session, title: '原主机对话'}], events)).status, 200);
  const first = await (await api(`/api/history?session=${session}`, user)).json();
  assert.equal(first.messages.length, 2);
  assert.equal(first.has_more, true);
  const second = await (await api(`/api/history?session=${session}&after=${first.next_seq}`, user)).json();
  assert.equal(second.has_more, false);
  assert.deepEqual([...first.messages, ...second.messages].map(value => value.body.event), events);
  assert.equal((await sync('new-host')).status, 200);
  await delay(25_100);
  assert.equal((await sync('new-host')).status, 200);
  const available = (await (await api('/api/sessions', user)).json()).sessions.find(item => item.id === session);
  assert.equal(available.hostAvailable, false);
  const file = crypto.randomUUID();
  const fileUrl = `https://im.test/api/files/${file}?session_id=${session}`;
  const contents = '离线时上传';
  const upload = await mf.dispatchFetch(fileUrl, {method: 'POST', body: contents,
    headers: {Authorization: `Bearer ${user}`, 'X-Ming-Filename': 'offline.txt',
      'X-Ming-File-Size': String(Buffer.byteLength(contents))}});
  assert.equal(upload.status, 201);
  const response = await mf.dispatchFetch(`https://im.test/ws?session=${session}&token=${user}`, {headers: {Upgrade: 'websocket'}});
  const socket = response.webSocket;
  socket.accept();
  t.after(() => socket.close());
  const next = receiver(socket);
  socket.send(JSON.stringify({type: 'hello', token: user, since_seq: second.next_seq}));
  await next('welcome');
  socket.send(JSON.stringify({type: 'msg', kind: 'text', client_msg_id: 'late-message', body: '继续记账'}));
  const rejected = await next('error');
  assert.equal(rejected.code, 'host_unavailable');
  assert.equal(rejected.client_msg_id, 'late-message');
  socket.send(JSON.stringify({type: 'stop', client_msg_id: 'late-stop', run_id: runId}));
  assert.equal((await next('error')).code, 'host_unavailable');
  assert.deepEqual((await (await sync('new-host')).json()).commands, []);
  assert.deepEqual((await (await api(`/api/history?session=${session}&after=${second.next_seq}`, user)).json()).messages, []);
  socket.send(JSON.stringify({type: 'msg', kind: 'text', client_msg_id: 'queued-file', body: '回来看附件', attachments: [file]}));
  assert.equal((await next('msg')).body.attachments[0].id, file);
  assert.equal(await (await mf.dispatchFetch(fileUrl, {headers: {Authorization: `Bearer ${user}`}})).text(), contents);
  assert.deepEqual((await (await sync('new-host')).json()).commands, []);
  const commands = (await (await sync('old-host')).json()).commands;
  assert.deepEqual(commands.map(command => [command.id, command.hostId]), [['queued-file', 'old-host']]);
});

test('simultaneous relays receive commands and events only for their owned sessions', async t => {
  const mf = await createWorkspace(t);
  const user = await ticket('multi-host');
  const relay = await ticket('multi-host', 'im:relay');
  const api = (path, token = user, body) => mf.dispatchFetch(`https://im.test${path}`, {method: body ? 'POST' : 'GET',
    headers: {Authorization: `Bearer ${token}`, 'content-type': 'application/json'}, ...(body ? {body: JSON.stringify(body)} : {})});
  const sync = (hostId, sessions = [], events = [], acks = []) => api('/api/relay/sync', relay, {hostId, sessions, events, acks});
  const sessions = await Promise.all(['desktop-a', 'desktop-b', 'legacy-session'].map(async (title) =>
    (await api('/api/sessions', user, {title})).json()));
  const [sessionA, sessionB, legacySession] = sessions;

  assert.equal((await sync('desktop-a', [{id: sessionA.id, title: '桌面 A'}])).status, 200);
  assert.equal((await sync('desktop-b', [{id: sessionB.id, title: '桌面 B'}])).status, 200);
  assert.equal((await (await api('/api/sessions')).json()).relayOnline, true);

  const connect = async sessionId => {
    const response = await mf.dispatchFetch(`https://im.test/ws?session=${sessionId}&token=${user}`, {headers: {Upgrade: 'websocket'}});
    const socket = response.webSocket;
    socket.accept();
    const next = receiver(socket);
    socket.send(JSON.stringify({type: 'hello', token: user, since_seq: 0}));
    await next('welcome');
    return {socket, next};
  };
  const clientA = await connect(sessionA.id);
  const clientB = await connect(sessionB.id);
  const legacyClient = await connect(legacySession.id);
  t.after(() => { clientA.socket.close(); clientB.socket.close(); legacyClient.socket.close(); });

  const send = async (client, id, body) => {
    client.socket.send(JSON.stringify({type: 'msg', kind: 'text', client_msg_id: id, body}));
    await client.next('msg');
  };
  await send(clientA, 'desktop-a-command', '给桌面 A 的消息');
  await send(clientB, 'desktop-b-command', '给桌面 B 的消息');
  await send(legacyClient, 'legacy-command', '旧会话消息');

  const commandsA = await (await sync('desktop-a')).json();
  assert.deepEqual(commandsA.commands.map(command => command.id).sort(), ['desktop-a-command', 'legacy-command']);
  const commandsB = await (await sync('desktop-b', [], [], [{id: 'desktop-a-command'}])).json();
  assert.deepEqual(commandsB.commands.map(command => command.id), ['desktop-b-command']);
  const retriedA = await (await sync('desktop-a')).json();
  assert.deepEqual(retriedA.commands.map(command => command.id).sort(), ['desktop-a-command', 'legacy-command']);

  const eventA = {sessionId: sessionA.id, runId: 'run-a', seq: 1, kind: 'text', text: '桌面 A 的响应'};
  const eventB = {sessionId: sessionB.id, runId: 'run-b', seq: 1, kind: 'text', text: '桌面 B 的响应'};
  assert.equal((await sync('desktop-a', [], [eventA])).status, 200);
  assert.equal((await sync('desktop-b', [], [eventB])).status, 200);
  assert.equal((await sync('desktop-b', [], [{...eventA, seq: 2, text: '越权响应'}])).status, 400);

  const historyA = await (await api(`/api/history?session=${sessionA.id}`)).json();
  const historyB = await (await api(`/api/history?session=${sessionB.id}`)).json();
  const historyLegacy = await (await api(`/api/history?session=${legacySession.id}`)).json();
  assert.deepEqual(historyA.messages.filter(message => message.kind === 'runtime').map(message => message.body.event.text), ['桌面 A 的响应']);
  assert.deepEqual(historyB.messages.filter(message => message.kind === 'runtime').map(message => message.body.event.text), ['桌面 B 的响应']);
  assert.deepEqual(historyLegacy.messages.map(message => message.body.text), ['旧会话消息']);
});

test('main conversation keeps its history when the selected host changes and pins commands and stops to their hosts', async t => {
  const mf = await createWorkspace(t);
  const user = await ticket('multihost-main');
  const other = await ticket('other-main');
  const desktop = await ticket('multihost-main', 'im:relay');
  const official = await ticket('multihost-main', 'im:relay', 'official-a');
  const api = (path, token = user, method = 'GET', body) => mf.dispatchFetch(`https://im.test${path}`, {method,
    headers: {Authorization: `Bearer ${token}`, 'content-type': 'application/json'}, ...(body && {body: JSON.stringify(body)})});
  const sync = (token, hostId, events = [], acks = []) =>
    api('/api/relay/sync', token, 'POST', {hostId, events, acks, sessions: []});
  assert.equal((await sync(official, 'wrong-host')).status, 403);
  assert.equal((await sync(official, 'official-a')).status, 200);
  assert.equal((await sync(desktop, 'official-a')).status, 403);
  assert.equal((await (await api('/api/hosts')).json()).defaultHostId, null);
  assert.equal((await sync(desktop, 'desktop-a')).status, 200);
  const hostList = await (await api('/api/hosts')).json();
  assert.equal(hostList.defaultHostId, 'desktop-a');
  assert.deepEqual(hostList.hosts.map(({id, kind, online}) => [id, kind, online]),
    [['desktop-a', 'desktop', true], ['official-a', 'official-vps', true]]);
  assert.deepEqual(await (await api('/api/hosts', other)).json(), {defaultHostId: null, hosts: []});
  assert.equal((await api('/api/hosts', other, 'PUT', {hostId: 'official-a'})).status, 404);
  assert.equal((await api('/api/hosts', desktop, 'PUT', {hostId: 'official-a'})).status, 403);

  const opened = await mf.dispatchFetch(`https://im.test/ws?session=main&token=${user}`, {headers: {Upgrade: 'websocket'}});
  const socket = opened.webSocket;
  socket.accept();
  t.after(() => socket.close());
  const next = receiver(socket);
  socket.send(JSON.stringify({type: 'hello', token: user}));
  assert.equal((await next('welcome')).defaultHostId, 'desktop-a');
  const send = async (id, body) => {
    socket.send(JSON.stringify({type: 'msg', kind: 'text', client_msg_id: id, body}));
    assert.equal((await next('msg')).client_msg_id, id);
  };
  await send('first', '给桌面');
  assert.equal((await api('/api/hosts', user, 'PUT', {hostId: 'official-a'})).status, 200);
  await send('second', '给 VPS');
  // A phone reconnecting after a host switch must not redirect an old queued prompt.
  socket.send(JSON.stringify({type: 'msg', kind: 'text', client_msg_id: 'old-destination', body: '仍给桌面', expected_host_id: 'desktop-a'}));
  const staleHost = await next('error');
  assert.equal(staleHost.code, 'host_changed');
  assert.equal(staleHost.client_msg_id, 'old-destination');
  // Already accepted requests can still be reconciled using their original ID.
  socket.send(JSON.stringify({type: 'msg', kind: 'text', client_msg_id: 'first', body: '给桌面', expected_host_id: 'desktop-a'}));
  assert.equal((await next('msg')).client_msg_id, 'first');

  assert.deepEqual((await (await sync(desktop, 'desktop-a')).json()).commands.map(({id, hostId}) => [id, hostId]), [['first', 'desktop-a']]);
  assert.deepEqual((await (await sync(official, 'official-a', [], [{id: 'first'}])).json()).commands.map(({id, hostId}) => [id, hostId]),
    [['second', 'official-a']]);
  const desktopEvent = {sessionId: 'main', runId: 'desktop-run', seq: 1, kind: 'text', text: '桌面响应'};
  const officialEvent = {...desktopEvent, runId: 'official-run', text: 'VPS 响应'};
  await sync(desktop, 'desktop-a', [desktopEvent], [{id: 'first'}]);
  assert.equal((await next('runtime')).event.hostId, 'desktop-a');
  assert.equal((await sync(official, 'official-a', [{...desktopEvent, seq: 2}])).status, 400);
  await sync(official, 'official-a', [officialEvent], [{id: 'second'}]);
  await sync(official, 'official-a', [officialEvent]);
  assert.equal((await next('runtime')).event.hostId, 'official-a');
  socket.send(JSON.stringify({type: 'stop', client_msg_id: 'stop-desktop', run_id: 'desktop-run'}));
  const barrier = await api('/api/hosts');
  assert.equal(barrier.status, 200);
  assert.deepEqual((await (await sync(official, 'official-a')).json()).commands, []);
  const stops = [];
  for (let attempt = 0; attempt < 10 && !stops.length; attempt++) {
    stops.push(...(await (await sync(desktop, 'desktop-a')).json()).commands);
    if (!stops.length) await delay(20);
  }
  assert.deepEqual(stops.map(({id, runId, hostId}) => [id, runId, hostId]), [['stop-desktop', 'desktop-run', 'desktop-a']]);
  const history = await (await api('/api/history?session=main')).json();
  assert.deepEqual(history.messages.map(row => row.body.text ?? row.body.event.text), ['给桌面', '给 VPS', '桌面响应', 'VPS 响应']);
});

test('the Hub round-trips remote chat and reading actions through DesktopImRelay and Pi', {timeout: 40_000}, async t => {
  const mf = await createWorkspace(t);
  const root = await mkdtemp('/tmp/ming-im-e2e-');
  const sca = join(root, 'ming-ai');
  const chatRequests = [];
  const chatTools = [];
  const modelFiles = [];
  let discontinued = false;
  let feedRequests = 0;
  const broker = createServer(async (request, response) => {
    const data = [];
    for await (const chunk of request) data.push(chunk);
    const payload = JSON.parse(Buffer.concat(data));
    if (request.url === '/search') {
      response.writeHead(200, {'content-type': 'application/json'}).end(JSON.stringify({topic: 'news', depth: 'advanced',
        results: [{title: '家庭记账参考', url: 'https://news.example.test/ledger', content: '家庭财务报道。', published: null, score: 0.9}]}));
      return;
    }
    if (!payload.stream) {
      feedRequests++;
      const content = JSON.stringify({title: '今日阅读', units: [{title: '开展家庭记账', summary: '先按类别分组', content: '记录固定支出。'}]});
      response.writeHead(200, {'content-type': 'application/json'}).end(JSON.stringify({choices: [{message: {content}}]}));
      return;
    }
    const prompts = payload.messages.filter(item => item.role === 'user').map(item => {
      const text = typeof item.content === 'string' ? item.content : item.content.map(part => part.text).join('');
      const prefix = 'MING_USER_MESSAGE_V1\n';
      if (!text.startsWith(prefix)) return text;
      const envelope = JSON.parse(text.slice(prefix.length));
      modelFiles.push(...(envelope.attachments ?? []));
      return envelope.text;
    });
    chatRequests.push(prompts);
    chatTools.push((payload.tools || []).map(tool => tool.function.name));
    const prompt = prompts.at(-1);
    const model = payload.model;
    const chunk = (delta, reason = null) => 'data: ' + JSON.stringify({id: 'fixture', object: 'chat.completion.chunk', model,
      choices: [{index: 0, delta, finish_reason: reason}]}) + '\n\n';
    response.writeHead(200, {'content-type': 'text/event-stream'});
    const text = prompt === '先写再停止' ? '保留文字' : prompt === '继续修改' ? '继续记账' : '开始记账';
    const first = Buffer.from(chunk({role: 'assistant', content: text.slice(0, 2)}));
    const split = first.indexOf(Buffer.from(text[0])) + 1;
    response.write(first.subarray(0, split));
    await delay(20);
    response.write(first.subarray(split));
    response.write(chunk({content: text.slice(2)}));
    if (prompt === '先写再停止') response.once('close', () => { discontinued = true; });
    else response.end(chunk({}, 'stop') + 'data: [DONE]\n\n');
  });
  let controller, relay, feed;
  const previous = {MING_AGENT_STATE_DIR: process.env.MING_AGENT_STATE_DIR, XDG_RUNTIME_DIR: process.env.XDG_RUNTIME_DIR,
    MING_AGENT_HOSTED: process.env.MING_AGENT_HOSTED};
  t.after(async () => {
    await relay?.close();
    await controller?.close();
    await feed?.close();
    broker.closeAllConnections();
    if (broker.listening) await new Promise(resolve => broker.close(resolve));
    for (const [name, value] of Object.entries(previous)) {
      if (value === undefined) delete process.env[name]; else process.env[name] = value;
    }
    await rm(root, {recursive: true, force: true});
  });
  process.env.MING_AGENT_STATE_DIR = join(root, 'state');
  process.env.XDG_RUNTIME_DIR = root;
  const [{DesktopController}, {createFeedRuntime}, {DesktopImRelay, ImRelayStore}] = await Promise.all([
    import('../../lib/desktop-controller.mjs'), import('../../lib/feed-runtime.mjs'), import('../../lib/im-relay.mjs'),
  ]);
  await mkdir(sca, {mode: 0o700});
  const socketPath = join(sca, 'sca.sock');
  broker.listen(socketPath);
  await once(broker, 'listening');
  await chmod(socketPath, 0o600);

  const user = await ticket('round-trip');
  const relayToken = await ticket('round-trip', 'im:relay');
  const api = async (path, input) => {
    const response = await mf.dispatchFetch(`https://im.test${path}`, {method: input ? 'POST' : 'GET',
      headers: {Authorization: `Bearer ${user}`, 'content-type': 'application/json'}, ...(input ? {body: JSON.stringify(input)} : {})});
    assert.ok(response.ok, `${path}: ${response.status}`);
    return response.json();
  };
  const open = async (session, since = 0) => {
    const response = await mf.dispatchFetch(`https://im.test/ws?session=${session}&token=${user}`, {headers: {Upgrade: 'websocket'}});
    assert.equal(response.status, 101);
    const socket = response.webSocket;
    const next = receiver(socket);
    socket.accept();
    const send = value => socket.send(JSON.stringify(value));
    send({type: 'hello', token: user, since_seq: since});
    await next('welcome');
    return {socket, next, send};
  };
  controller = new DesktopController();
  feed = createFeedRuntime();
  const feedMethods = new Map([['feed.generate', 'startGeneration'], ['feed.react', 'react'], ['feed.read', 'markRead'], ['feed.prompt', 'setPrompt']]);
  const startRelay = () => {
    const instance = new DesktopImRelay(controller, {
      ticket: async () => ({hubUrl: 'https://im.test', token: relayToken, userId: 'round-trip', expiresIn: 300}),
      fetch: (url, init) => mf.dispatchFetch(url.href, init), interval: 25,
      workspaceSnapshot: () => ({feed: feed.snapshot(), ideas: [], resources: []}),
      workspaceAction: (action, payload) => feed[feedMethods.get(action)](payload),
    });
    instance.start();
    return instance;
  };
  const first = controller.createSession({title: '家庭记账'});
  const firstClient = await open(first.id);
  relay = startRelay();
  const status = await firstClient.next('sessions');
  assert.equal(status.items.find(item => item.id === first.id).title, '家庭记账');
  assert.equal((await api('/api/sessions')).relayOnline, true);
  const second = await api('/api/sessions', {title: '隔离会话'});
  const secondClient = await open(second.id);
  const chat = (client, id, body) => client.send({type: 'msg', kind: 'text', client_msg_id: id, body});
  const run = async (client, sessionId, lastSeq = 0) => {
    const events = [];
    while (true) {
      const message = await client.next('runtime');
      assert.equal(message.session_id, sessionId);
      if (message.seq <= lastSeq) continue;
      events.push(message.event);
      if (message.event.kind === 'end') return {events, cursor: message.seq};
    }
  };
  chat(firstClient, 'book', '做记账本');
  chat(firstClient, 'book', '做记账本');
  const completed = await run(firstClient, first.id);
  assert.equal(completed.events.at(-1).status, 'completed', JSON.stringify({events: completed.events, chatRequests}));
  assert.equal(completed.events.filter(event => event.kind === 'start').length, 1);
  assert.equal(completed.events.filter(event => event.kind === 'text').map(event => event.text).join(''), '开始记账');
  assert.equal((await api(`/api/history?session=${first.id}`)).messages.filter(item => item.sender.kind === 'user').length, 1);
  assert.equal((await api(`/api/history?session=${second.id}`)).messages.length, 0);

  const attachmentId = crypto.randomUUID();
  const attachmentText = '上月房租 1200';
  const attachmentUrl = `https://im.test/api/files/${attachmentId}?session_id=${second.id}`;
  const upload = await mf.dispatchFetch(attachmentUrl, {method: 'POST', body: attachmentText,
    headers: {Authorization: `Bearer ${user}`, 'X-Ming-Filename': encodeURIComponent('预算.txt'),
      'X-Ming-File-Size': String(Buffer.byteLength(attachmentText))}});
  assert.equal(upload.status, 201);
  secondClient.send({type: 'msg', kind: 'text', client_msg_id: 'slow', body: '先写再停止', attachments: [attachmentId]});

  const accepted = await secondClient.next('msg');
  assert.equal(accepted.body.attachments[0].id, attachmentId);
  const started = await secondClient.next('runtime');
  assert.equal(started.event.kind, 'start');
  assert.equal(started.event.hasFiles, true);
  assert.equal(started.event.text, undefined);
  const partial = await secondClient.next('runtime');
  assert.equal(started.event.runId, partial.event.runId);
  assert.equal(partial.event.kind, 'text');
  assert.equal(partial.session_id, second.id);
  secondClient.send({type: 'stop', client_msg_id: 'stop-remote', run_id: partial.event.runId});
  const stopped = await run(secondClient, second.id);
  assert.equal(stopped.events.at(-1).status, 'stopped');
  assert.equal(discontinued, true);
  const localSecond = relay.store.owned('round-trip').find(item => item.remote_id === second.id).local_id;
  const received = await controller.files.get(localSecond, attachmentId);
  assert.equal(await readFile(received.path, 'utf8'), attachmentText);
  assert.deepEqual(modelFiles, [{name: '预算.txt', content: attachmentText}]);

  firstClient.socket.close();
  await relay.close();
  await controller.close();
  controller = new DesktopController();
  relay = startRelay();
  const resumed = await open(first.id, completed.cursor);
  chat(resumed, 'resume', '继续修改');
  const continued = await run(resumed, first.id, completed.cursor);
  assert.equal(continued.events.filter(event => event.kind === 'text').map(event => event.text).join(''), '继续记账');
  assert.deepEqual(chatRequests, [['做记账本'], ['先写再停止'], ['做记账本', '继续修改']]);

  const localPath = join(root, '清单.txt');
  await writeFile(localPath, '本机附件');
  const localFile = await controller.files.importPath(first.id, localPath);
  controller.send(first.id, '同步本机附件', {attachments: [localFile]});
  const synced = await resumed.next('runtime');
  assert.equal(synced.event.attachments[0].id, localFile.id);
  const download = await mf.dispatchFetch(`https://im.test/api/files/${localFile.id}?session_id=${first.id}`,
    {headers: {Authorization: `Bearer ${user}`}});
  assert.equal(await download.text(), '本机附件');
  await run(resumed, first.id);

  const action = async (id, name, payload) => {
    await api('/api/workspace/action', {client_msg_id: id, action: name, payload});
    while (true) {
      const result = await resumed.next('workspace_action');
      if (result.id === id && result.status !== 'queued') return result;
    }
  };
  const missing = await action('missing-theme', 'feed.generate', {});
  assert.equal(missing.status, 'failed');
  assert.match(missing.error, /先填写/);
  assert.deepEqual((await api('/api/workspace')).actions[0], Object.fromEntries(Object.entries(missing).filter(([key]) => key !== 'type')));
  assert.equal((await action('set-theme', 'feed.prompt', {prompt: '家庭财务'})).status, 'completed');
  assert.equal((await action('new-edition', 'feed.generate', {})).status, 'completed');
  let edition;
  for (let attempt = 0; attempt < 60; attempt++) {
    edition = (await api('/api/workspace')).feed.editions[0];
    if (edition?.status === 'completed') break;
    await delay(25);
  }
  assert.equal(edition?.title, '今日阅读', edition?.error);
  const pick = {editionId: edition.id, unitId: edition.units[0].id};
  assert.equal((await action('read-unit', 'feed.read', pick)).status, 'completed');
  assert.equal((await action('save-unit', 'feed.react', {...pick, reaction: 'love', saved: true})).status, 'completed');
  const saved = (await api('/api/workspace')).feed.editions[0].units[0];
  assert.ok(saved.readAt);
  assert.equal(saved.reaction, 'love');
  assert.equal(saved.saved, true);
  assert.equal(feedRequests, 1);
  resumed.socket.close();
  secondClient.socket.close();

  await relay.close();
  await controller.close();
  process.env.MING_AGENT_STATE_DIR = join(root, 'hosted-state');
  process.env.MING_AGENT_HOSTED = '1';
  controller = new DesktopController();
  const hostedId = controller.createSession({title: '主对话'}).id;
  const officialHost = 'hosted-fixture';
  const hostedTicket = await ticket('round-trip', 'im:relay', officialHost);
  relay = new DesktopImRelay(controller, {
    store: new ImRelayStore({hostId: officialHost}), mainSessionId: () => hostedId, interval: 25,
    ticket: async () => ({hubUrl: 'https://im.test', token: hostedTicket, userId: 'round-trip', expiresIn: 300}),
    fetch: (url, init) => mf.dispatchFetch(url.href, init),
  });
  const ready = once(relay, 'status');
  relay.start();
  assert.equal((await ready)[0].online, true);
  const select = await mf.dispatchFetch('https://im.test/api/hosts', {method: 'PUT',
    headers: {Authorization: `Bearer ${user}`, 'content-type': 'application/json'}, body: JSON.stringify({hostId: officialHost})});
  assert.equal(select.status, 200);
  const hosted = await open('main');
  t.after(() => hosted.socket.close());
  chat(hosted, 'hosted-prompt', '托管对话');
  const hostedResult = await run(hosted, 'main');
  assert.equal(hostedResult.events.at(-1).status, 'completed', JSON.stringify(hostedResult.events));
  assert.ok(hostedResult.events.every(event => event.hostId === officialHost));
  assert.deepEqual(chatTools.at(-1), ['search_web']);
});
