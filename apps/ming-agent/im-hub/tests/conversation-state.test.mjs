import assert from 'node:assert/strict';
import test from 'node:test';
import {conversationPet, conversationRows, createConversationView, insertRecord} from '../public/conversation-state.mjs';

test('mobile chat projects a synchronized goal proposal as a typed card', () => {
  const [row] = conversationRows([{seq: 9, kind: 'runtime', body: {event: {kind: 'goal-proposal', goalId: 'goal-1',
    title: '家庭账目', condition: '每周复核收支', repeat: 'weekly', status: 'proposed',
    steps: [{id: 'step-1', title: '记录收支', status: 'pending'}]}}}]);
  assert.equal(row.goalProposal.id, 'goal-1');
  assert.equal(row.goalProposal.status, 'proposed');
  assert.equal(row.goalProposal.steps[0].title, '记录收支');
});

test('history can overlap live messages without duplicating text or mixing sessions', () => {
  const records = [];
  const add = (seq, text, session = 'main') => insertRecord(records, {seq, session_id: session,
    body: {event: {kind: 'text', runId: 'reply', text}}}, 'main');
  assert.ok(add(4, '茶'));
  assert.ok(add(1, '一'));
  assert.ok(add(3, '杯'));
  assert.equal(add('3', '重复'), false);
  assert.equal(add(5, '串线', 'side'), false);
  assert.equal(add(-1, '无效'), false);
  assert.deepEqual(records.map(item => item.seq), [1, 3, 4]);
  assert.equal(conversationRows(records)[0].text, '一杯茶');
});


test('streaming a long chat preserves previous frames, steps, replay order and pending messages', () => {
  const view = createConversationView();
  const history = Array.from({length: 10000}, (_, i) => ({seq: i + 1, body: {text: String(i)}}));
  const send = (seq, event) => insertRecord(history, {seq, body: {event: {runId: 'r', ...event}}}, 'main');
  send(10002, {kind: 'text', text: '茶'});
  const first = view(history);
  assert.equal(first.rows.length, 120);
  assert.equal(first.hasEarlier, true);
  assert.equal(first.active, 'r');
  send(10003, {kind: 'text', text: '馆'});
  send(10004, {kind: 'file', attachment: {id: 'doc'}});
  const next = view(history);
  assert.equal(first.rows.at(-1).text, '茶');
  assert.equal(first.rows.at(-1).attachments, undefined);
  assert.equal(next.rows.at(-1).text, '茶馆');
  assert.equal(next.rows.at(-1).attachments.length, 1);
  assert.equal(first.rows[0], next.rows[0]);
  assert.equal(first.steps, next.steps);
  send(10001, {kind: 'text', text: '去'});
  assert.equal(view(history).rows.at(-1).text, '去茶馆');
  send(10005, {kind: 'end'});
  const pending = [{client_msg_id: 'new', body: '再聊聊'}];
  const last = view(history, pending, 240);
  assert.equal(last.rows.length, 240);
  assert.equal(last.rows.at(-1).pending, true);
  assert.equal(last.active, null);
  assert.equal(last.steps.at(0).kind, 'end');
  send(10006, {kind: 'user', clientMsgId: 'new', text: '再聊聊'});
  view(history);
  insertRecord(history, {seq: 10007, sender: {kind: 'user'}, client_msg_id: 'new', body: {text: '再聊聊'}}, 'main');
  assert.equal(view(history, pending).rows.filter(row => row.text === '再聊聊').length, 1);
  assert.deepEqual(view([]), {rows: [], hasEarlier: false, active: null, steps: []});
});

test('cloud acceptance and host queueing do not restore the previous completed state', () => {
  const view = createConversationView();
  const records = [{seq: 1, body: {event: {kind: 'end', runId: 'old', status: 'completed'}}},
    {seq: 2, sender: {kind: 'user'}, client_msg_id: 'c', body: {text: '你好'}}];
  assert.equal(conversationPet(view(records))[1], '已发送，等待主机接收');
  records.push({seq: 3, body: {event: {kind: 'start', clientMsgId: 'c', runId: 'next', status: 'queued'}}});
  const task = {kind: 'task', taskId: 'next', runId: 'next', taskGroup: 'queue'};
  records.push({seq: 4, body: {event: {...task, status: 'queued'}}});
  assert.equal(view(records).active, null);
  assert.equal(conversationPet(view(records))[1], '已排队，等待主机处理');
  records.push({seq: 5, body: {event: {...task, status: 'running'}}});
  assert.equal(view(records).active, 'next');
  assert.equal(conversationPet(view(records))[1], '正在思考');
  assert.equal(view(records).rows.length, 1);
});

test('pet follows the active run through queueing, tool completion, text and end', () => {
  const view = createConversationView();
  const rows = [];
  function step(event) {
    rows.push({seq: rows.length + 1, body: {event: {runId: 'current', ...event}}});
    return conversationPet(view(rows));
  }
  assert.equal(step({kind: 'end', status: 'completed', runId: 'previous'})[0], 'completed');
  assert.equal(step({kind: 'start'})[1], '正在思考');
  assert.equal(view(rows).rows.length, 0);
  assert.equal(conversationPet(view(rows), {runId: 'current'})[0], 'acknowledged');
  assert.match(conversationPet(view(rows), {runId: 'current', hasFiles: true})[1], /附件/);
  assert.equal(step({kind: 'text', text: '我来查一下'})[1], '正在回复');
  assert.equal(step({kind: 'tool', toolName: 'search_web', toolCallId: 'q', status: 'running'})[1], '正在联网搜索');
  assert.equal(step({kind: 'user', status: 'queued', runId: 'next'})[1], '正在联网搜索');
  assert.equal(step({kind: 'tool', toolCallId: 'q', status: 'completed'})[0], 'thinking');
  assert.equal(step({kind: 'text', text: '收到'})[1], '正在回复');
  assert.equal(step({kind: 'tool', toolName: 'propose_goal', toolCallId: 'p', status: 'completed', goalId: 'saved'})[1],
    '目标提案已保存，正在整理说明');
  assert.equal(step({kind: 'end', status: 'failed'})[0], 'failed');
});
