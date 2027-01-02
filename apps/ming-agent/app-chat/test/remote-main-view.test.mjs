import assert from 'node:assert/strict';
import test from 'node:test';
import { RemoteMainState, remoteActiveRun, remoteRows } from '../remote-main-view.mjs';
import { RemoteMain, publicRecord, trustedHub } from '../remote-main.mjs';

test('remote main accepts only a credential-free HTTPS origin or loopback HTTP origin', () => {
  for (const origin of ['https://hub.test', 'http://localhost:8787', 'http://127.0.0.1:8787', 'http://[::1]:8787']) {
    assert.equal(trustedHub(origin).origin, new URL(origin).origin);
  }
  for (const origin of ['http://hub.test', 'ftp://localhost', 'file://localhost', 'https://user:secret@hub.test',
    'https://hub.test/api', 'https://hub.test?token=value', 'https://hub.test#value']) {
    assert.throws(() => trustedHub(origin));
  }
});

test('a missing welcome times out and an obsolete socket cannot make the new connection ready', async () => {
  const sockets = [];
  const timers = new Map();
  class FakeSocket {
    readyState = 1;
    sent = [];
    constructor() { sockets.push(this); }
    send(value) { this.sent.push(JSON.parse(value)); }
    close() { this.readyState = 3; this.onclose?.({code: 1006}); }
    message(value) { this.onmessage?.({data: JSON.stringify(value)}); }
  }
  const remote = new RemoteMain({
    getSession: async () => ({userId: 'u1', token: 'ticket', hubUrl: 'https://hub.test', expiresIn: 300}),
    fetch: async () => ({ok: true, json: async () => ({messages: [], has_more: false, next_seq: 0})}),
    WebSocket: FakeSocket,
    setTimer: (callback, milliseconds) => {
      const handle = {};
      timers.set(handle, {callback, milliseconds});
      return handle;
    },
    clearTimer: handle => timers.delete(handle),
  });
  remote.open();
  await new Promise(resolve => setImmediate(resolve));
  const handshake = [...timers.values()].find(timer => timer.milliseconds === 10_000);
  assert.ok(handshake);
  handshake.callback();
  assert.equal(remote.snapshot().state, 'reconnecting');
  sockets[0].message({type: 'welcome', relay_online: true});
  assert.equal(remote.snapshot().state, 'reconnecting');
  [...timers.values()].find(timer => timer.milliseconds === 1000).callback();
  await new Promise(resolve => setImmediate(resolve));
  sockets[1].message({type: 'welcome', relay_online: true});
  assert.equal(remote.snapshot().state, 'ready');
  assert.ok(![...timers.values()].some(timer => timer.milliseconds === 10_000));
  assert.throws(() => remote.send('hello', {modelId: 'bad\nmodel'}), /模型标识/u);
  assert.throws(() => remote.send('hello', {modelId: ''}), /模型标识/u);
  remote.close();
  assert.equal(timers.size, 0);
});

test('remote history and live runtime records project into deduplicated chat rows', () => {
  const records = [
    {seq: 1, sender: 'user', clientMsgId: 'client-1', text: '做一个记账本'},
    {seq: 2, sender: 'assistant', event: {kind: 'user', clientMsgId: 'client-1', text: '做一个记账本'}},
    {seq: 3, sender: 'assistant', event: {kind: 'text', runId: 'run-1', text: '我先创建'}},
    {seq: 4, sender: 'assistant', event: {kind: 'text', runId: 'run-1', text: '记账本。'}},
  ];
  const rows = remoteRows(records, [{clientMsgId: 'client-2', text: 'pending'}]);
  assert.deepEqual(rows.map(row => [row.role, row.text]), [
    ['user', '做一个记账本'], ['assistant', '我先创建记账本。'], ['user', 'pending'],
  ]);
  assert.equal(remoteActiveRun(records), 'run-1');
  assert.equal(remoteActiveRun([...records,
    {seq: 5, event: {kind: 'start', runId: 'run-2', status: 'queued'}},
    {seq: 6, event: {kind: 'task', runId: 'run-2', status: 'queued'}}]), 'run-1');
  assert.equal(remoteActiveRun([...records, {seq: 5, event: {kind: 'end', runId: 'run-1'}}]), null);
});

test('approval notices remain visible in the remote transcript', () => {
  const [row] = remoteRows([{seq: 8, event: {kind: 'approval', runId: 'run-2', status: 'waiting'}}]);
  assert.equal(row.role, 'system');
  assert.match(row.text, /系统弹窗中确认/u);
});

test('approval outcome updates the transcript with allowed, rejected and expired states', () => {
  const records = [
    {seq: 8, event: {kind: 'approval', runId: 'run-2', toolCallId: 'call-1', toolName: 'ming_create_app', status: 'waiting'}},
    {seq: 9, event: {kind: 'approval', runId: 'run-2', toolCallId: 'call-1', toolName: 'ming_create_app', status: 'denied'}},
    {seq: 10, event: {kind: 'approval', runId: 'run-3', toolCallId: 'call-2', toolName: 'ming_edit_app', status: 'timeout'}},
    {seq: 11, event: {kind: 'approval', runId: 'run-4', toolCallId: 'call-3', toolName: 'ming_create_app', status: 'allowed'}},
  ];
  const rows = remoteRows(records).filter(row => row.role === 'system');
  assert.deepEqual(rows.map(row => row.text), ['已拒绝：ming_create_app', '授权已超时：ming_edit_app', '已允许：ming_create_app']);
});

test('goal proposals are retained as typed cards in the remote transcript', () => {
  const [row] = remoteRows([{seq: 12, event: {kind: 'goal-proposal', goalId: 'goal-1', title: '账目复核',
    condition: '每周复核收支', repeat: 'weekly', status: 'proposed', steps: [{id: 's1', title: '记录收支'}]}}]);
  assert.equal(row.goalProposal.id, 'goal-1');
  assert.equal(row.goalProposal.status, 'proposed');
  assert.equal(row.goalProposal.steps[0].title, '记录收支');
});

test('remote host projection keeps bounded goal proposal fields', () => {
  const record = publicRecord({seq: 3, kind: 'runtime', session_id: 'main', body: {event: {kind: 'goal-proposal',
    goalId: 'goal-2', title: '家庭账目', condition: '每周复核', repeat: 'weekly', status: 'proposed',
    steps: [{id: 'step-1', title: '核对收支', status: 'pending'}], secret: 'never forward'}}});
  assert.deepEqual(record.event, {kind: 'goal-proposal', title: '家庭账目', status: 'proposed', goalId: 'goal-2',
    condition: '每周复核', repeat: 'weekly', steps: [{id: 'step-1', title: '核对收支', status: 'pending'}]});
});

test('remote state ignores duplicate sequences and stale generations', () => {
  const state = new RemoteMainState();
  assert.equal(state.apply({generation: 2, state: 'ready', pending: [{clientMsgId: 'old-pending', text: 'old'}], records: [{seq: 1, sender: 'user', text: 'hello'}]}), true);
  assert.equal(state.apply({generation: 2, records: [{seq: 1, sender: 'user', text: 'duplicate'}]}), true);
  assert.equal(state.apply({generation: 1, reset: true, records: [{seq: 3, text: 'stale'}]}), false);
  assert.equal(state.records.length, 1);
  assert.equal(state.records[0].text, 'hello');
  assert.equal(state.canSend(), true);
  state.apply({generation: 3, reset: true, state: 'reconnecting', records: []});
  assert.equal(state.records.length, 0);
  assert.equal(state.pending.length, 0);
  assert.equal(state.canSend(), false);
});

test('remote main loads history before subscribing and resends pending text after reconnect', async () => {
  const sockets = [];
  const timers = [];
  const requests = [];
  const emitted = [];
  class FakeSocket {
    constructor(url) { this.url = url; this.readyState = 0; this.sent = []; sockets.push(this); }
    send(value) { this.sent.push(JSON.parse(value)); }
    close() { this.readyState = 3; this.onclose?.({code: 1006}); }
    open() { this.readyState = 1; this.onopen?.(); }
    message(value) { this.onmessage?.({data: JSON.stringify(value)}); }
  }
  const response = messages => ({ok: true, status: 200, json: async () => ({messages, has_more: false, next_seq: messages.at(-1)?.seq ?? 0})});
  const remote = new RemoteMain({
    getSession: async () => ({userId: 'u1', token: 'ticket', hubUrl: 'https://hub.test', expiresIn: 3600}),
    expectUser: () => 'u1',
    fetch: async url => { requests.push(String(url)); return response([{seq: 1, session_id: 'main', sender: {kind: 'user'}, body: {text: '历史消息'}}]); },
    WebSocket: FakeSocket,
    emit: value => emitted.push(value),
    setTimer: fn => { timers.push(fn); return fn; },
    clearTimer: timer => {
      const index = timers.indexOf(timer);
      if (index !== -1) timers.splice(index, 1);
    },
  });

  const first = remote.open();
  assert.equal(first.state, 'connecting');
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(requests.length, 1);
  assert.equal(sockets.length, 1);
  sockets[0].open();
  sockets[0].message({type: 'welcome', relay_online: true});
  assert.equal(remote.snapshot().state, 'ready');
  assert.deepEqual(sockets[0].sent[0], {type: 'hello', token: 'ticket', since_seq: 1});

  const {clientMsgId} = remote.send('断线前的消息', {modelId: 'qa/original-model'});
  assert.equal(remote.snapshot().pending[0].clientMsgId, clientMsgId);
  sockets[0].close();
  assert.equal(remote.snapshot().state, 'reconnecting');
  timers.shift()();
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(sockets.length, 2);
  sockets[1].open();
  sockets[1].message({type: 'welcome', relay_online: true});
  assert.deepEqual(sockets[1].sent.at(-1), {type: 'msg', kind: 'text', client_msg_id: clientMsgId,
    body: '断线前的消息', model_id: 'qa/original-model'});
  assert.equal(remote.snapshot().pending[0].clientMsgId, clientMsgId);
});

test('remote main surfaces host rejection and stop commands', async () => {
  const sockets = [];
  const emitted = [];
  class FakeSocket {
    readyState = 1;
    sent = [];
    constructor() { sockets.push(this); }
    send(value) { this.sent.push(JSON.parse(value)); }
    open() { this.onopen?.(); }
    message(value) { this.onmessage?.({data: JSON.stringify(value)}); }
    close() {}
  }
  const remote = new RemoteMain({
    getSession: async () => ({userId: 'u1', token: 'ticket', hubUrl: 'https://hub.test', expiresIn: 3600}),
    expectUser: () => 'u1',
    fetch: async () => ({ok: true, status: 200, json: async () => ({messages: [], has_more: false, next_seq: 0})}),
    WebSocket: FakeSocket,
    emit: value => emitted.push(value),
    setTimer: () => 0,
    clearTimer: () => {},
  });
  remote.open();
  await new Promise(resolve => setImmediate(resolve));
  const socket = sockets[0];
  socket.open();
  socket.message({type: 'welcome', relay_online: true});
  assert.equal(remote.snapshot().state, 'ready');
  assert.equal(remote.stop('run_1'), true);
  assert.deepEqual(socket.sent.at(-1), {type: 'stop', client_msg_id: socket.sent.at(-1).client_msg_id, run_id: 'run_1'});

  const {clientMsgId} = remote.send('会被运行主机拒绝');
  socket.message({type: 'error', code: 'host_unavailable', client_msg_id: clientMsgId, message: '运行主机离线。'});
  assert.equal(remote.snapshot().hostOnline, false);
  assert.deepEqual(remote.snapshot().pending, []);
  assert.deepEqual(emitted.at(-1).rejected, {clientMsgId, text: '会被运行主机拒绝'});
  assert.equal(emitted.at(-1).notice, '运行主机离线。');
});
