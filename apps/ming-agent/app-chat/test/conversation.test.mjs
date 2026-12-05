import test from 'node:test';
import assert from 'node:assert/strict';
import { Conversation, shortToolName } from '../conversation.mjs';import { normalizeVerification } from '../shell-security.mjs';

const event = (seq, kind, fields = {}) => ({ sessionId: 'one', runId: 'run', seq, kind, ...fields });

test('merges a live tail with restored events and deduplicates text deltas', () => {
  const conversation = new Conversation('one');
  conversation.apply(event(3, 'text', { text: '世界' }));
  conversation.restore({ events: [event(1, 'user', { text: '你好' }), event(2, 'text', { text: '你好，' }), event(3, 'text', { text: '世界' })], activeRunId: 'run' });
  assert.deepEqual(conversation.items.map(item => item.text), ['你好', '你好，世界']);
  assert.equal(conversation.activeRunId, 'run');
});

test('pairs approval updates and preserves unknown tool outcome after the turn ends', () => {
  const conversation = new Conversation('one');
  conversation.restore({ events: [
    event(1, 'user', { text: '生成成果' }),
    event(2, 'approval', { toolCallId: 'request', status: 'waiting', text: '需要审批' }),
    event(3, 'approval', { toolCallId: 'request', status: 'allowed' }),
    event(4, 'tool', { toolCallId: 'tool', status: 'running', toolName: 'ming_create_app' }),
    event(5, 'artifact', { appId: 'app-1', text: '成果' }),
    event(6, 'end', { status: 'completed' }),
  ], activeRunId: null });
  assert.equal(conversation.items.filter(item => item.kind === 'approval').length, 1);
  assert.equal(conversation.items[1].status, 'allowed');
  assert.equal(conversation.items[1].text, '需要审批');
  assert.equal(conversation.displayStatus(conversation.items[2]), 'unknown');
  assert.equal(conversation.artifacts[0].appId, 'app-1');
  assert.equal(conversation.activeRunId, null);
  assert.equal(shortToolName('read'), '读取文件');
});

test('late history cannot resurrect a run already ended by a live event', () => {
  const conversation = new Conversation('one');
  conversation.apply(event(2, 'end', { status: 'stopped' }));
  conversation.restore({ events: [event(1, 'user', { text: '测试' })], activeRunId: 'run' });
  assert.equal(conversation.activeRunId, null);
  assert.equal(conversation.items.at(-1).status, 'stopped');
});

test('allows official SCA HTTPS sign-in URLs only', () => {
  assert.equal(normalizeVerification('https://sca-hub.cn/oauth/device'), 'https://sca-hub.cn/oauth/device');
  for (const url of ['http://sca-hub.cn/', 'https://untrusted.example/', 'https://cloud.siliconflow.cn/', 'https://sca-hub.cn.evil.test/', 'https://name@sca-hub.cn/', 'https://sca-hub.cn:8443/', 'file:///tmp/code']) {
    assert.throws(() => normalizeVerification(url));
  }
});

test('keeps one artifact per run and updates its display title; later runs retain their own card', () => {
  const conversation = new Conversation('one');
  for (const item of [
    event(1, 'artifact', { toolCallId: 'create', appId: 'same', text: '记账本' }),
    event(2, 'tool', { toolCallId: 'edit', toolName: 'edit_app', status: 'completed' }),
    event(3, 'artifact', { toolCallId: 'edit', appId: 'same', text: '家庭记账本' }),
    event(4, 'end', { status: 'completed' }),
    event(5, 'artifact', { runId: 'next', toolCallId: 'edit', appId: 'same' }),
  ]) conversation.apply(item);
  assert.deepEqual(conversation.artifacts.map(item => item.text), ['家庭记账本', '家庭记账本']);
  assert.equal(conversation.items.filter(item => item.kind === 'tool').length, 1);
  assert.equal(conversation.items.filter(item => item.kind === 'artifact').length, 2);
});

test('returned side notes never start or replace an active conversation run', () => {
  const conversation = new Conversation('one');
  conversation.apply(event(1, 'note', { runId: 'note-one', text: '侧线结论', source: { sessionId: 'side', messageId: 'side:2' } }));
  assert.equal(conversation.activeRunId, null);
  conversation.apply(event(2, 'user', { text: '继续处理' }));
  conversation.apply(event(3, 'note', { runId: 'note-two', text: '另一条侧线结论' }));
  assert.equal(conversation.activeRunId, 'run');
  assert.deepEqual(conversation.items[0].source, { sessionId: 'side', messageId: 'side:2' });
});

test('a queued user and its task leave the active run alone until dispatch', () => {
  const conversation = new Conversation('one');
  const queuedUser = event(2, 'user', { runId: 'second', text: '再问一件事', status: 'queued' });
  const queuedTask = event(3, 'task', { runId: 'second', taskGroup: 'queue', status: 'queued' });
  const events = [event(1, 'user', { text: '先处理这件事' }), queuedUser, queuedTask];
  conversation.restore({ events, activeRunId: 'run', queuedRunIds: ['second'] });
  assert.equal(conversation.activeRunId, 'run');
  assert.equal(conversation.displayStatus(queuedUser), 'queued');

  conversation.apply(event(4, 'end', { status: 'completed' }));
  assert.equal(conversation.activeRunId, null);
  assert.equal(conversation.displayStatus(queuedUser), 'queued');
  conversation.apply(event(5, 'task', { runId: 'second', taskGroup: 'queue', status: 'running' }));
  assert.equal(conversation.activeRunId, 'second');
  assert.equal(conversation.displayStatus(queuedUser), 'running');
});

test('a cancelled queued turn leaves the running turn and its outcome intact', () => {
  const conversation = new Conversation('one');
  const head = event(1, 'user', { text: '先处理这件事' });
  const queued = event(2, 'user', { runId: 'second', text: '再问一件事', status: 'queued' });
  conversation.apply(head);
  conversation.apply(queued);
  conversation.apply(event(3, 'end', { runId: 'second', status: 'stopped' }));
  assert.equal(conversation.activeRunId, 'run');
  assert.equal(conversation.lastEnd, null);
  assert.equal(conversation.displayStatus(queued), 'stopped');
});

test('a child task updates in place as its tool runs and finishes', () => {
  const conversation = new Conversation('one');
  const task = {taskId: 'child', agentId: 'child', agentDepth: 1, title: '检查报价', taskGroup: 'child'};
  conversation.apply(event(1, 'task', {...task, status: 'running'}));
  conversation.apply(event(2, 'tool', {toolCallId: 'read', agentId: 'child', agentDepth: 1, status: 'completed'}));
  conversation.apply(event(3, 'task', {...task, status: 'completed'}));
  assert.deepEqual(conversation.items.map(item => [item.seq, item.kind, item.status]), [
    [1, 'task', 'completed'], [2, 'tool', 'completed'],
  ]);
});
