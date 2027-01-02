import test from 'node:test';
import assert from 'node:assert/strict';
import { destinations, messageId, searchHistory, splitActivities, usageProgress, modelOptionLabel, modelOptionPresentation, modelBalanceNotice, agentSections } from '../workspace-view.mjs';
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
  assert.equal(destinations.feed.title, '资讯');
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

test('model options show pay-as-you-go price metadata and preserve unavailable state', () => {
  assert.equal(modelOptionLabel({
    id: 'glm-5.3', name: 'GLM 5.3', billingMode: '按量', currency: 'CNY',
    paygInputPer1m: 0.4, paygOutputPer1m: 1.2, priceBasis: '每百万 tokens', requiresTier: 'pro',
    available: false,
  }), 'GLM 5.3 · 按量 · 输入 ¥0.4 / 输出 ¥1.2 · 每百万 tokens · 需 pro · 暂不可用');
  assert.equal(modelOptionLabel({id: 'free', name: 'Free', billingMode: '免费'}), 'Free · 免费');
  assert.match(modelOptionLabel({id: 'call', name: 'Call', billingHint: '按次计费', callPrice: 0.02, currency: 'CNY'}), /调用 ¥0.02 · 按次计费/);
});

test('model picker presents a separate price subtitle and accessible name', () => {
  assert.deepEqual(modelOptionPresentation({
    id: 'glm-5.3', name: 'GLM 5.3', billingMode: 'payg', currency: 'CNY',
    paygInputPer1m: 0.4, paygOutputPer1m: 1.2, priceBasis: '每百万 tokens',
  }), {
    name: 'GLM 5.3',
    subtitle: 'payg · 输入 ¥0.4 / 输出 ¥1.2 · 每百万 tokens',
    accessibleLabel: 'GLM 5.3 · payg · 输入 ¥0.4 / 输出 ¥1.2 · 每百万 tokens',
  });
  assert.deepEqual(modelOptionPresentation('legacy-model'), {
    name: 'legacy-model', subtitle: '', accessibleLabel: 'legacy-model',
  });
});

test('zero pay-as-you-go balance gives a recharge hint and free plans keep catalog choices', () => {
  assert.equal(modelBalanceNotice({loggedIn: true, usage: {currency: 'CNY', balance: 0}}), '按量余额不足，请前往 SCA 主站充值后再试。');
  assert.equal(modelBalanceNotice({loggedIn: true, usage: {currency: 'CNY', balance: 0.01}}), '');
});

test('system-managed chat distinguishes package budget, included Auto, Free and pay-as-you-go', () => {
  const managed = {loggedIn: true, systemManaged: true};
  const paid = {...managed, mode: 'paid', usage: {currency: 'CNY', balance: 0}};
  assert.equal(modelBalanceNotice({...paid, autoFree: {remaining: 1}}), '');
  assert.match(modelBalanceNotice({...paid, autoFree: {remaining: 0}}), /套餐内 Auto 次数和套餐预算已用完.*不会使用按量余额/);
  assert.equal(modelBalanceNotice(paid), '');
  assert.equal(modelBalanceNotice({...paid, usage: {currency: 'CNY', balance: 0.01}, autoFree: {remaining: 0}}), '');
  const payg = {...managed, mode: 'payg', usage: {currency: 'CNY', balance: 20}};
  assert.match(modelBalanceNotice(payg), /只有按量余额.*不会使用这笔余额/);
  assert.match(modelBalanceNotice({...managed, mode: 'free', usage: {remaining: 0}}), /Free.*次数已用完/);
  assert.equal(modelBalanceNotice({...managed, mode: 'free', usage: {remaining: 1, balance: 0}}), '');
  assert.match(modelBalanceNotice({...managed, plan: {key:'free'}, usage: {balance: 0}}), /暂无法确认/);
  assert.equal(modelBalanceNotice({systemManaged: true, loggedIn:false}), '');
  for (const account of [paid, payg, {...managed, mode: 'free', usage: {remaining: 0}}]) {
    assert.doesNotMatch(modelBalanceNotice(account), /充值|切换.*模型/);
  }
});

test('agent sections keep main first and number subagents by first appearance', () => {
  const sections = agentSections([
    {kind: 'user', text: '问题'},
    {kind: 'tool', agentId: 'worker-b', agentDepth: 1},
    {kind: 'tool', agentId: 'worker-a', agentDepth: 2},
    {kind: 'text', agentDepth: 0},
    {kind: 'approval', agentId: 'worker-b', agentDepth: 1},
  ]);
  assert.deepEqual(sections.map(section => [section.kind, section.subagentNumber, section.items.length]), [
    ['main', null, 2], ['subagent', 1, 2], ['subagent', 2, 1],
  ]);
});

test('agent sections keep missing depth and missing agent identity in MAIN', () => {
  const noDepth = {kind: 'tool', agentId: 'worker-a'};
  const noId = {kind: 'tool', agentDepth: 1};
  const zeroDepth = {kind: 'text', agentId: 'worker-a', agentDepth: 0};
  const invalidDepth = {kind: 'tool', agentId: 'worker-a', agentDepth: 'unknown'};
  const subagent = {kind: 'approval', agentId: 'worker-a', agentDepth: 1};
  const sections = agentSections([noDepth, noId, zeroDepth, invalidDepth, subagent]);

  assert.deepEqual(sections.map(section => [section.kind, section.subagentNumber, section.items]), [
    ['main', null, [noDepth, noId, zeroDepth, invalidDepth]],
    ['subagent', 1, [subagent]],
  ]);
});

test('agent sections can focus one subagent while preserving its flat transcript', () => {
  const main = {kind: 'text', text: '根代理'};
  const first = {kind: 'tool', agentId: 'worker-a', agentDepth: 1, parentAgentId: 'root'};
  const nested = {kind: 'tool', agentId: 'worker-b', agentDepth: 2, parentAgentId: 'worker-a'};
  assert.deepEqual(agentSections([main, first, nested], 'worker-b'), [
    {kind: 'subagent', subagentNumber: 2, agentId: 'worker-b', agentDepth: 2, items: [nested]},
  ]);
});

test('prices keep actual scale, currency and billing unit for generic and named fields', () => {
  assert.match(modelOptionLabel({id: 'tiny', currency: 'USD', inputPrice: 0.0000004, billingUnit: '每千 tokens'}), /输入 0.0000004 USD · 每千 tokens/);
  assert.match(modelOptionLabel({id: 'legacy', inputPrice: 3}), /输入 3 · 计费单位未提供/);
  assert.match(modelOptionLabel({id: 'named', inputRmbPer1m: 0}), /输入 ¥0 \/ 每百万 tokens/);
  assert.match(modelOptionLabel({id: 'per-call', paygCallPrice: 0.03}), /调用 ¥0.03 \/ 次/);
});
