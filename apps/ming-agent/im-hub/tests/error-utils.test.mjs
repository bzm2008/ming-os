import test from 'node:test';
import assert from 'node:assert/strict';
import {clientErrorMessage} from '../public/error-utils.mjs';
import {conversationRows, executionSteps, activeRun} from '../public/conversation-state.mjs';

test('maps browser network failures to a recoverable Chinese message', () => {
  assert.equal(clientErrorMessage(new TypeError('Failed to fetch')), '暂时无法连接服务，请检查网络后重试。');
  assert.equal(clientErrorMessage({name: 'TimeoutError'}), '请求超时，请稍后重试。');
});
test('preserves useful server messages and maps internal codes', () => {
  assert.equal(clientErrorMessage(new Error('SCA 登录已过期，请重新登录。')), 'SCA 登录已过期，请重新登录。');
  assert.equal(clientErrorMessage(new Error('sca_metadata_unavailable')), '主站套餐与模型暂时无法读取。');
  assert.equal(clientErrorMessage(undefined, '自定义提示'), '自定义提示');
});

test('conversationRows merges streaming runtime chunks, deduplicates user messages, and tracks activeRun', () => {
  const records = [
    {seq: 1, msg_id: 'm1', client_msg_id: 'c1', sender: {kind: 'user'}, kind: 'text', body: {text: '你好'}, created_at: 1000},
    {seq: 2, kind: 'runtime', body: {event: {sessionId: 'main', seq: 1, kind: 'user', clientMsgId: 'c1', text: '你好'}}, created_at: 1001},
    {seq: 3, kind: 'runtime', body: {event: {sessionId: 'main', runId: 'r1', seq: 2, kind: 'text', text: '我是'}}, created_at: 1002},
    {seq: 4, kind: 'runtime', body: {event: {sessionId: 'main', runId: 'r1', seq: 3, kind: 'text', text: '铭荼。'}}, created_at: 1003},
  ];
  const pending = [
    {client_msg_id: 'c1', body: '你好', created_at: 1000},
    {client_msg_id: 'c2', body: '下一条', created_at: 1004},
  ];
  const rows = conversationRows(records, pending);
  assert.equal(rows.length, 3);
  assert.deepEqual(rows.map(r => ({role: r.role, text: r.text, pending: Boolean(r.pending)})), [
    {role: 'user', text: '你好', pending: false},
    {role: 'assistant', text: '我是铭荼。', pending: false},
    {role: 'user', text: '下一条', pending: true},
  ]);
  assert.equal(activeRun(records), 'r1');

  const completed = [
    ...records,
    {seq: 5, kind: 'runtime', body: {event: {sessionId: 'main', runId: 'r1', seq: 4, kind: 'end', status: 'completed'}}, created_at: 1005},
  ];
  assert.equal(activeRun(completed), null);
  const steps = executionSteps(completed);
  assert.equal(steps.length, 1);
  assert.equal(steps[0].kind, 'end');
  assert.equal(steps[0].status, 'completed');
});
