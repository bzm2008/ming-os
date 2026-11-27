import test from 'node:test';
import assert from 'node:assert/strict';
import { destinations, messageId, searchHistory, splitActivities, usageProgress } from '../workspace-view.mjs';
import { Conversation } from '../conversation.mjs';

test('places approval, running and scheduled items in one queue each', () => {
  const now = new Date(2026, 10, 26, 12);
  const today = { id: 'today', status: 'completed', updatedAt: now.toISOString() };
  const approval = { id: 'approval', status: 'waiting', updatedAt: now.toISOString() };
  const running = { id: 'running', status: 'running' };
  const scheduled = { id: 'scheduled', status: 'scheduled' };
  const older = { id: 'older', status: 'completed' };
  assert.deepEqual(splitActivities([today, approval, running, scheduled, older], now), {
    approval: [approval], running: [running], scheduled: [scheduled], today: [today], older: [older],
  });
});

test('search normalizes width and case and requires every search term', () => {
  const first = { title: '家庭 ＱＡ 预算' };
  assert.deepEqual(searchHistory([first, { title: 'qa' }], 'qa 预算'), [first]);
});

test('assistant message anchors keep the first sequence of a streamed reply', () => {
  const conversation = new Conversation('family');
  conversation.apply({ sessionId: 'family', runId: 'r', seq: 8, kind: 'text', text: '家庭' });
  conversation.apply({ sessionId: 'family', runId: 'r', seq: 9, kind: 'text', text: '预算' });
  assert.equal(messageId(conversation.items[0]), 'family:8');
  assert.equal(conversation.items[0].text, '家庭预算');
});

import { activityReason, filterResources, ideaFlow, resourceOrigin, memoryBudgetText, filterLibraryEntries, libraryPresetLabel, feedReplyTarget } from '../workspace-view.mjs';
test('distinguishes content feed from execution activity records', () => {
  assert.equal(destinations.feed.title, '动态');
  assert.equal(destinations.activities.title, '活动记录');
  assert.notEqual(destinations.feed, destinations.activities);
});

test('activity reasons explain the trigger and flag a missing source', () => {
  assert.equal(activityReason({ kind: 'tool', sourceSessionId: 's' }), '铭荼在对话里调用了工具。');
  assert.match(activityReason({ kind: 'text' }), /来源对话已不可用/);
  assert.equal(activityReason({ kind: 'goal' }), '你设置了一个进行中的目标');
});

test('idea flow follows accept, run and library steps and expires on time', () => {
  const now = new Date('2026-11-26T12:00:00Z');
  assert.equal(ideaFlow({ status: 'available', expiresAt: '2026-11-25T00:00:00Z' }, now).state, 'expired');
  assert.equal(ideaFlow({ status: 'accepted', acceptedMode: 'run' }, now).step, 2);
  assert.equal(ideaFlow({ status: 'accepted', acceptedMode: 'goal' }, now).step, 1);
  assert.equal(ideaFlow({ status: 'available', expiresAt: '2026-12-01T00:00:00Z' }, now).state, 'available');
});

test('resource origin names snapshots when the source is gone', () => {
  const origin = resourceOrigin({ type: 'result', sourceAvailable: false, snapshotCapturedAt: '2026-11-20T08:00:00Z' });
  assert.equal(origin.available, false);
  assert.match(origin.text, /快照/);
  assert.equal(resourceOrigin({ type: 'app', sourceAvailable: true }).type, '小程序');
});

test('resource filter keeps pinned first and matches type and words', () => {
  const list = [
    { id: 'a', type: 'file', title: '预算表' },
    { id: 'b', type: 'result', title: '旅行 预算', pinned: true },
    { id: 'c', type: 'result', title: '周报' },
  ];
  assert.deepEqual(filterResources(list, { query: '预算' }).map(item => item.id), ['b', 'a']);
  assert.deepEqual(filterResources(list, { type: 'result' }).map(item => item.id), ['b', 'c']);
});

test('library files are searchable by path and feed discussion preserves a structured target', () => {
  const entries = [
    { name: '旧预算', path: 'workspace/your_files/budget.txt', modifiedAt: '2026-01-01' },
    { name: '封面', path: 'workspace/artifacts/cover.png', modifiedAt: '2026-02-01' },
  ];
  assert.deepEqual(filterLibraryEntries(entries, 'ARTIFACTS').map(entry => entry.name), ['封面']);
  assert.equal(filterLibraryEntries(entries)[0].name, '封面');
  assert.equal(libraryPresetLabel('recents'), 'Library');
  assert.deepEqual(feedReplyTarget({ id: 'unit-1', title: '今日日程' }), {
    type: 'feed_unit', unitId: 'unit-1', text: '今日日程',
  });
});

test('memory budget text is plain language', () => {
  assert.equal(memoryBudgetText(0), '不带入任何记忆');
  assert.equal(memoryBudgetText(2400), '每次最多带入约 800 个汉字');
});

test('usage progress handles count and currency quotas and clamps the meter', () => {
  assert.deepEqual(usageProgress({ used: 3, limit: 8 }), { percent: 38, label: '已用 3 次 / 8 次', state: 'normal' });
  assert.deepEqual(usageProgress({ used: 12, limit: 10, currency: 'CNY' }), { percent: 100, label: '已用 ¥12.00 / ¥10.00', state: 'full' });
  assert.deepEqual(usageProgress({ used: 2 }), { percent: null, label: '用量上限暂不可用', state: 'unknown' });
});
