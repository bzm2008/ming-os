import assert from 'node:assert/strict';
import { mkdtempSync, chmodSync, mkdirSync, statSync, writeFileSync } from 'node:fs';
import { createServer } from 'node:http';
import { DatabaseSync } from 'node:sqlite';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { randomUUID } from 'node:crypto';
import { spawnSync } from 'node:child_process';
import test from 'node:test';
import { EventEmitter, once } from 'node:events';
import { WorkspaceStore } from '../apps/ming-agent/lib/workspace-store.mjs';
import { DesktopController } from '../apps/ming-agent/lib/desktop-controller.mjs';
import { attachWorkspace } from '../apps/ming-agent/lib/workspace-runtime.mjs';

class Sessions extends EventEmitter {
  sessions = new Map();
  notes = [];
  runs = [];
  createSession({ title = '新会话' } = {}) {
    const row = { id: randomUUID(), title, updatedAt: new Date(0).toISOString(), events: [] };
    this.sessions.set(row.id, row);
    return row;
  }
  listSessions() { return [...this.sessions.values()]; }
  openSession(id) { return { events: this.sessions.get(id)?.events || [] }; }
  getMessage(id, seq) {
    const event = this.sessions.get(id)?.events.find(item => item.seq === Number(String(seq).split(':').at(-1)));
    if (!event || !['user', 'text'].includes(event.kind)) return null;
    return { role: event.kind === 'text' ? 'assistant' : 'user', text: event.text, ...event };
  }
  event(id, event) { this.sessions.get(id).events.push(event); this.emit('event', { ...event, sessionId: id }); }
  appendNote(id, text, source) { this.notes.push({ id, text, source }); }
  getRecentNotes(id) { return this.notes.filter(note => note.id === id).toReversed(); }
  async dispatchGoal(id, prompt, options) {
    this.runs.push({ id, prompt, ...options });
    return { status: 'completed' };
  }
  setContextProvider() {}
  setReactionHandler() {}
  setGoalProposalHandler() {}
}

function fixture(options = {}) {
  const directory = mkdtempSync(join(tmpdir(), 'ming-workspace-test-'));
  chmodSync(directory, 0o700);
  const controller = new Sessions();
  let now = Date.parse('2026-11-26T18:00:00Z');
  const open = () => new WorkspaceStore(controller, { directory, clock: () => now, listApps: () => [], ...options });
  return { directory, controller, open, advance: ms => { now += ms; }, now: () => now };
}

test('main and side anchors persist and only explicitly selected assistant results return', async () => {
  const { directory, controller, open } = fixture();
  let store = open();
  const main = store.home().mainId;
  controller.event(main, { seq: 1, kind: 'user', text: '主线需求' });
  const side = store.openSide({ sessionId: main, messageId: main + ':1', selection: '需求' });
  assert.equal(store.openSide({ sessionId: main, messageId: 1 }).id, side.id);
  controller.event(side.id, { seq: 1, kind: 'user', text: '侧线问题' });
  controller.event(side.id, { seq: 2, kind: 'text', text: '我们选择方案二。' });
  assert.equal(controller.notes.length, 0);
  await assert.rejects(() => store.returnSide({ sideId: side.id, messageId: 1 }));
  await assert.rejects(() => store.returnSide({ sideId: side.id, messageId: 2, text: '其他文本' }));
  await store.returnSide({ sideId: side.id, messageId: 2, text: '方案二' });
  await store.returnSide({ sideId: side.id, messageId: 2, text: '方案二' });
  assert.equal(controller.notes.length, 1);
  assert.match(controller.notes[0].text, /方案二/);
  await store.close();
  assert.equal(statSync(join(directory, 'workspace.sqlite3')).mode & 0o777, 0o600);
  store = open();
  assert.equal(store.home().mainId, main);
  assert.equal(store.openSide({ sessionId: main, messageId: 1 }).id, side.id);
  assert.equal(store.home().history.some(row => row.id === side.id), false);
  await store.close();
});

test('context keeps the side anchor and complete accepted notes within the requested budget', async () => {
  const {controller, open} = fixture();
  const store = open();
  try {
    const main = store.mainId();
    controller.event(main, {seq: 1, kind: 'user', text: 'Primary anchor.'});
    const side = store.openSide({sessionId: main, messageId: 1});
    controller.event(side.id, {seq: 1, kind: 'user', text: 'Keep this anchor.'});
    const nested = store.openSide({sessionId: side.id, messageId: 1});
    controller.event(nested.id, {seq: 1, kind: 'text', text: 'Complete short conclusion.'});
    controller.event(nested.id, {seq: 2, kind: 'text', text: 'Unfit conclusion.' + '字'.repeat(600)});
    await store.returnSide({sideId: nested.id, messageId: 1});
    await store.returnSide({sideId: nested.id, messageId: 2});
    const context = store.context(side.id, 180);
    assert.ok(context.length <= 180);
    assert.match(context, /Primary anchor\./);
    assert.match(context, /Complete short conclusion\./);
    assert.doesNotMatch(context, /Unfit conclusion/);
  } finally { await store.close(); }
});

test('ideas only batch once per cadence with new allowed progress and survive dismiss', async () => {
  const { controller, open, advance } = fixture();
  const store = open();
  const main = store.home().mainId;
  controller.event(main, { seq: 1, kind: 'approval', status: 'denied', toolName: 'delete_app' });
  assert.equal(store.home().ideas.length, 0);
  controller.event(main, { seq: 2, kind: 'user', runId: 'test-run', text: '准备客户访谈记录' });
  controller.event(main, { seq: 3, kind: 'text', runId: 'test-run', text: '整理了三位客户的共同需求。' });
  controller.event(main, { seq: 4, kind: 'end', runId: 'test-run', status: 'completed' });
  const [idea] = store.home().ideas;
  assert.equal(idea.sourceSessionId, main);
  assert.ok(idea.rationale);
  store.dismissIdea({ id: idea.id });
  advance(86400_000);
  assert.equal(store.home().ideas.length, 0);
  store.setPrefs({ cadence: 'off' });
  controller.event(main, { seq: 5, kind: 'text', runId: 'other', text: '新的待办材料已经完成。' });
  controller.event(main, { seq: 6, kind: 'end', runId: 'other', status: 'completed' });
  assert.equal(store.home().ideas.length, 0);
  await store.close();
});

test('ideas use concrete entities and rotate deterministic templates without duplicate keys', async () => {
  const { controller, open } = fixture();
  const store = open();
  const sessionId = store.mainId();
  controller.event(sessionId, { seq: 1, kind: 'user', runId: 'ideas', text: '家庭账本目标' });
  controller.event(sessionId, { seq: 2, kind: 'text', runId: 'ideas', text: '目标「家庭账本」已完成，下一步核对 11 月餐饮支出。' });
  controller.event(sessionId, { seq: 3, kind: 'end', runId: 'ideas', status: 'completed' });
  const [idea] = store.home().ideas;
  assert.ok(idea.summary.includes('家庭账本'));
  assert.ok(idea.summary.includes('11 月'));
  assert.ok(idea.dedupKey);
  assert.equal(idea.generator, 'local-progress-v2');
  controller.event(sessionId, { seq: 4, kind: 'text', runId: 'ideas-2', text: '目标「家庭账本」已完成，下一步核对 11 月餐饮支出。' });
  controller.event(sessionId, { seq: 5, kind: 'end', runId: 'ideas-2', status: 'completed' });
  assert.equal(store.home().ideas.length, 1);
  await store.close();
});

test('ideas cover six deterministic templates and keep their concrete source context', async () => {
  const { controller, open, advance } = fixture();
  const store = open();
  const sessionId = store.mainId();
  const cases = [
    ['核对后续行动', '目标「家庭账本」还有待办：核对餐饮分类。'],
    ['记录方案取舍', '《出差预算》比较了经济与灵活方案。'],
    ['归档项目资料', '《项目复盘.md》已整理三位客户访谈记录。'],
    ['复核周期数据', '11 月家庭账本收入 12000 元、支出 8200 元。'],
    ['补充验证步骤', 'ming-os Android 构建验证通过，需检查测试覆盖。'],
    ['整理进展交接', '任务面板已完成 CSV 导出。'],
  ];
  let seq = 0;
  const actual = [];
  for (const [title, summary] of cases) {
    if (seq) advance(86_400_001);
    const runId = 'template-' + seq;
    controller.event(sessionId, { seq: ++seq, kind: 'text', runId, text: summary });
    controller.event(sessionId, { seq: ++seq, kind: 'end', runId, status: 'completed' });
    const generated = store.home().ideas.find(idea => idea.summary.includes(summary));
    assert.ok(generated, summary);
    assert.equal(generated.title, title);
    assert.equal(generated.generator, 'local-progress-v2');
    assert.ok(generated.dedupKey);
    actual.push(generated.dedupKey);
  }
  assert.equal(new Set(actual).size, cases.length);
  await store.close();
});

test('system-owned goals cannot be paused or edited by ordinary workspace actions', async () => {
  const { directory, open } = fixture();
  const store = open();
  const goal = store.saveGoal({ title: '设备维护', condition: '检查同步服务' });
  const db = new DatabaseSync(join(directory, 'workspace.sqlite3'));
  db.prepare('UPDATE workspace_goals SET systemOwned=1 WHERE id=?').run(goal.id);
  db.close();
  assert.throws(() => store.goalStatus({ id: goal.id, status: 'paused' }), /系统目标/u);
  assert.throws(() => store.queueGoal({ id: goal.id }), /系统目标/u);
  assert.throws(() => store.saveGoal({ id: goal.id, title: '改写', condition: '改写内容' }), /系统目标/u);
  assert.equal(store.goals().find(row => row.id === goal.id).systemOwned, true);
  await store.close();
});

test('goal proposals stay inactive until confirmed and persist step progress', async () => {
  const {directory, open} = fixture();
  let store = open();
  const proposal = store.proposeGoal({title: '整理家庭账目', condition: '每周核对收支并记录差异',
    steps: ['汇总本周账单', '核对预算差异']});
  assert.equal(proposal.status, 'proposed');
  assert.equal(proposal.steps.length, 2);
  assert.deepEqual(store.goals().map(goal => goal.status), ['proposed']);
  assert.throws(() => store.queueGoal({id: proposal.id}), /确认/u);
  assert.throws(() => store.goalStatus({id: proposal.id, status: 'active'}), /确认/u);
  assert.throws(() => store.saveGoal({id: proposal.id, title: proposal.title, condition: proposal.condition}), /确认/u);
  const confirmed = store.confirmGoal({id: proposal.id});
  assert.equal(confirmed.status, 'active');
  store.updateGoalStep({id: proposal.id, stepId: proposal.steps[0].id, status: 'completed'});
  assert.equal(store.goals()[0].steps[0].status, 'completed');
  await store.close();
  store = open();
  assert.equal(store.goals()[0].steps[0].status, 'completed');
  await store.close();
});

test('recurring goal proposals schedule their first run one cadence later and can be dismissed', async () => {
  const {open, now} = fixture();
  const store = open();
  const proposal = store.proposeGoal({title: '每周复核账目', condition: '检查一周收支', repeat: 'weekly'});
  assert.equal(proposal.status, 'proposed');
  assert.equal(Date.parse(proposal.dueAt), now() + 7 * 86_400_000);
  assert.deepEqual(store.dismissGoal({id: proposal.id}), {id: proposal.id, status: 'cancelled'});
  assert.throws(() => store.confirmGoal({id: proposal.id}), /不存在或已经处理/u);
  assert.throws(() => store.queueGoal({id: proposal.id}), /确认/u);
  await store.close();
});

test('scheduled runs receive only their own goal progress and previous result after reopening', async () => {
  const {open, controller, now, advance} = fixture();
  let store = open();
  try {
    const session = store.mainId();
    const otherSession = controller.createSession().id;
    store.saveGoal({title: '另一个会话的目标', condition: 'PRIVATE-OTHER-GOAL', sourceSessionId: otherSession});
    const goal = store.proposeGoal({title: '每日报告', condition: '跟踪每日报告',
      dueAt: new Date(now()).toISOString(), repeat: 'daily', steps: ['核对来源', '归档结果'], sourceSessionId: session});
    store.confirmGoal({id: goal.id});
    store.updateGoalStep({id: goal.id, stepId: goal.steps[0].id, status: 'completed'});
    const contexts = [];
    controller.dispatchGoal = async (id, _prompt, {source}) => {
      contexts.push(store.context(id, 1500, source.id));
      return {status: 'completed', runId: randomUUID()};
    };
    controller.getRunReply = (id, _runId) => {
      assert.equal(id, session);
      return {status: 'completed', text: '上次核对的数据摘要。'};
    };
    await store.tick();
    assert.match(contexts[0], /核对来源.*completed/u);
    assert.match(contexts[0], /归档结果.*pending/u);
    assert.doesNotMatch(contexts[0], /上次核对|PRIVATE-OTHER-GOAL/u);
    await store.close();
    store = open();
    advance(86_400_000);
    await store.tick();
    assert.match(contexts[1], /上次核对的数据摘要/u);
    assert.doesNotMatch(store.context(otherSession, 1500, goal.id), /每日报告|上次核对/u);
    const chatContext = store.context(session, 1500);
    assert.match(chatContext, /每日报告.*跟踪每日报告/u);
    assert.doesNotMatch(chatContext, /上次核对|PRIVATE-OTHER-GOAL/u);
    assert.match(store.context(otherSession, 1500), /PRIVATE-OTHER-GOAL/u);
    assert.equal(store.context(session, 10, goal.id), '');
  } finally {
    await store.close();
  }
});

test('a one-time run does not complete a confirmed goal with outstanding steps', async () => {
  const {open, now} = fixture();
  const store = open();
  try {
    const goal = store.proposeGoal({title: '一次检查', condition: '检查归档',
      dueAt: new Date(now()).toISOString(), steps: ['取得完整材料']});
    store.confirmGoal({id: goal.id});
    await store.tick();
    const updated = store.goals().find(entry => entry.id === goal.id);
    assert.equal(updated.status, 'active');
    assert.equal(updated.steps[0].status, 'pending');
    assert.equal(updated.dueAt, null);
  } finally {
    await store.close();
  }
});

test('a running goal records a timeout terminal state when its execution exceeds the deadline', async () => {
  const { directory, controller, open, now } = fixture({ goalRunTimeoutMs: 1 });
  const store = open();
  const goal = store.saveGoal({ title: '慢速同步', condition: '完成同步', dueAt: new Date(now()).toISOString() });
  let aborted = false;
  controller.dispatchGoal = async (_, prompt, { signal }) => {
    signal.addEventListener('abort', () => { aborted = true; }, { once: true });
    return new Promise(() => {});
  };
  await store.tick();
  const db = new DatabaseSync(join(directory, 'workspace.sqlite3'), { readOnly: true });
  const run = db.prepare('SELECT status,finishedAt FROM workspace_goal_runs WHERE goalId=?').get(goal.id);
  db.close();
  assert.equal(aborted, true);
  assert.equal(run.status, 'timed_out');
  assert.ok(run.finishedAt);
  assert.equal(store.goals().find(row => row.id === goal.id).status, 'failed');
  assert.equal(store.activities({ kind: 'goal' }).find(row => row.title === '慢速同步').status, 'timed_out');
  await store.close();
});

test('ideas retain their decision source, deduplicate recurring progress, and dispatch only on explicit execution', async () => {
  const { controller, open, advance } = fixture();
  const store = open();
  const sessionId = store.mainId();
  let seq = 0;
  const finish = (runId, text) => {
    controller.event(sessionId, { seq: ++seq, kind: 'text', runId, text });
    controller.event(sessionId, { seq: ++seq, kind: 'end', runId, status: 'completed' });
  };
  finish('one', '已比较三版账户结算方案。');
  const [idea] = store.home().ideas;
  assert.equal(store.getActivity({ id: idea.sourceActivityId }).sourceMessageId, idea.sourceMessageId);
  assert.ok(idea.generator);
  const saved = store.acceptIdea({ id: idea.id, mode: 'goal' });
  assert.deepEqual(store.acceptIdea({ id: idea.id, mode: 'goal' }), saved);
  assert.throws(() => store.acceptIdea({ id: idea.id, mode: 'run' }));
  assert.equal(store.ideas({ includeArchived: true })[0].goalId, saved.id);
  await store.tick();
  assert.equal(controller.runs.length, 0);
  advance(86_400_000);
  finish('repeat', '已比较三版账户结算方案。');
  assert.equal(store.home().ideas.length, 0);
  finish('new', '尚未跟进客户提出的月末结算问题。');
  const [newIdea] = store.home().ideas;
  const run = store.acceptIdea({ id: newIdea.id, mode: 'run' });
  assert.deepEqual(store.acceptIdea({ id: newIdea.id, mode: 'run' }), run);
  await store.tick();
  assert.equal(controller.runs.length, 1);
  assert.equal(store.ideas({ includeArchived: true }).find(row => row.id === newIdea.id).goalId, run.id);
  advance(86_400_000);
  finish('expire', '下一步核对交付记录。');
  const [expiring] = store.home().ideas;
  advance(4 * 86_400_000);
  assert.equal(store.home().ideas.length, 0);
  assert.equal(store.ideas({ includeArchived: true }).find(row => row.id === expiring.id).status, 'expired');
  await store.close();
});

test('workspace revision advances with change notices, persists and is included in home snapshots', async () => {
  const { directory, open } = fixture();
  const store = open();
  const first = store.home().revision;
  let notice;
  store.on('changed', detail => { notice = detail; });
  store.notifyChanged({ scope: 'test' });
  assert.equal(notice.revision, first + 1);
  assert.equal(notice.scope, 'test');
  assert.equal(store.home().revision, first + 1);
  await store.close();
  const reopened = open();
  assert.equal(reopened.home().revision, first + 1);
  await reopened.close();
});

test('activity capture is replay safe and exposes searchable run and source links', async () => {
  const { controller, open } = fixture();
  const one = open();
  const two = open();
  const sessionId = one.mainId();
  const runId = randomUUID();
  // Out-of-order distinct events may still be useful and must not be treated as replays.
  two.recordEvent({ sessionId, seq: 7, kind: 'note', text: '较晚的笔记' });
  controller.event(sessionId, { seq: 1, kind: 'text', runId, text: '可复用的交接记录' });
  controller.event(sessionId, { seq: 2, kind: 'end', runId, status: 'completed' });
  const rows = one.activities({ query: '交接', status: 'completed' });
  assert.equal(rows.length, 1);
  assert.equal(rows[0].summary, '可复用的交接记录');
  assert.equal(rows[0].runId, runId);
  assert.equal(one.getActivity({ id: rows[0].id }).sourceMessageId, sessionId + ':1');
  await one.close();
  await two.close();
});

test('resource snapshots survive missing origins and unsave is idempotent without changing originals', async () => {
  const app = { app_id: 'fixture-app', name: '小程序版本一', modified_at: '2026-11-25T16:00:00Z' };
  const apps = [app];
  const { directory, controller, open } = fixture({ listApps: () => apps });
  const store = open();
  const session = store.mainId();
  controller.event(session, { seq: 1, kind: 'text', text: '历史报告可单独保存。' });
  const result = store.saveResource({ sessionId: session, messageId: 1 });
  assert.deepEqual(store.resourceStatus({ sessionId: session, messageId: 1 }), { id: result.id, saved: true });
  const appResource = store.resources('', { type: 'app' })[0];
  assert.deepEqual(store.removeResource({ id: appResource.id }), { id: appResource.id, saved: false });
  assert.deepEqual(store.resourceStatus({ appId: app.app_id }), { saved: false });
  assert.ok(!store.resources('', { type: 'app' }).length);
  assert.equal(store.saveResource({ appId: app.app_id }).id, appResource.id);
  const path = join(directory, 'memo.txt');
  writeFileSync(path, 'private original');
  const file = store.saveFile(path);
  controller.sessions.delete(session);
  apps.pop();
  assert.equal(store.resourceDetail({ id: result.id }).sourceAvailable, false);
  assert.equal(store.resourceDetail({ id: result.id }).text, '历史报告可单独保存。');
  assert.equal(store.resourceDetail({ id: appResource.id }).sourceAvailable, false);
  assert.equal(store.resources('版本一', { type: 'app' })[0].id, appResource.id);
  assert.deepEqual(store.removeResource({ id: file.id }), { id: file.id, saved: false });
  assert.deepEqual(store.removeResource({ id: file.id }), { id: file.id, saved: false });
  assert.ok(statSync(path).isFile());
  assert.equal(store.resources().some(row => row.id === file.id), false);
  const again = store.saveFile(path);
  assert.equal(again.id, file.id);
  await store.close();
});

test('due claims serialize, missed repeats coalesce, and a failure permits the next goal to run', async () => {
  const { open, controller, now, advance } = fixture();
  const first = open();
  const second = open();
  const due = new Date(now()).toISOString();
  const repeat = first.saveGoal({ title: '检查日程', condition: '更新项目日程', dueAt: due, repeat: 'daily' });
  const fail = first.saveGoal({ title: '失败事项', condition: '跟进失败事项', dueAt: due, repeat: 'none' });
  const make = first.saveGoal({ title: '独立事项', condition: '跟进独立事项', dueAt: due, repeat: 'none' });
  const runs = [];
  controller.dispatchGoal = async (_, prompt, options) => {
    runs.push({ prompt, ...options });
    if (prompt.includes('失败事项')) throw new Error('fixture failure');
    return { status: 'completed' };
  };
  advance(3 * 86400_000 + 3000);
  await Promise.all([first.tick(), second.tick()]);
  assert.equal(runs.length, 3);
  const all = first.home().goals;
  assert.equal(all.find(row => row.id === fail.id).status, 'failed');
  assert.equal(all.find(row => row.id === make.id).status, 'completed');
  assert.equal(all.find(row => row.id === repeat.id).dueAt, new Date(Date.parse(due) + 4 * 86400_000).toISOString());
  await first.tick();
  assert.equal(runs.length, 3);
  await first.close();
  await second.close();
});

test('a repeat preserves the selected local hour across the daylight-saving transition', async () => {
  const initialZone = process.env.TZ;
  process.env.TZ = 'Europe/Paris';
  const { open, advance, now } = fixture();
  const store = open();
  try {
    const dueAt = '2027-03-27T08:00:00+01:00';
    store.saveGoal({ title: '早间安排', condition: '核对计划', dueAt, repeat: 'daily' });
    advance(Date.parse(dueAt) + 5000 - now());
    await store.tick();
    assert.equal(store.home().goals[0].dueAt, '2027-03-28T06:00:00.000Z');
  } finally {
    await store.close();
    if (initialZone === undefined) delete process.env.TZ;
    else process.env.TZ = initialZone;
  }
});

test('resources link saved assistant text and native file paths with a stable app identity', async () => {
  const app = { app_id: 'fixture-app', name: '原始小程序', modified_at: '2026-11-25T16:00:00Z' };
  const { directory, controller, open } = fixture({ listApps: () => [app] });
  const store = open();
  const main = store.mainId();
  controller.event(main, { seq: 1, kind: 'text', runId: 'root', text: '文档中的关键摘要。' });
  const result = store.saveResource({ sessionId: main, messageId: 1, title: '摘要', text: '关键摘要' });
  const original = store.resources().find(row => row.appId === app.app_id);
  store.pinResource({ id: original.id, pinned: true });
  app.name = '更新小程序';
  app.modified_at = '2026-11-26T16:00:00Z';
  controller.event(main, { seq: 2, kind: 'artifact', runId: 'root', appId: app.app_id });
  const [updated] = store.resources('更新');
  assert.equal(updated.id, original.id);
  assert.equal(updated.pinned, true);
  assert.equal(updated.sourceMessageId, main + ':2');
  assert.equal(store.resources('摘要')[0].id, result.id);
  assert.equal(store.useResource({ id: result.id }).text, '关键摘要');
  const path = join(directory, 'fixture.txt');
  writeFileSync(path, 'private fixture');
  const file = store.saveFile(path);
  assert.equal(store.getResource(file.id).path, path);
  assert.equal(store.useResource({ id: file.id }).text, '文件：fixture.txt');
  await store.close();
});

test('workspace upgrades a version-zero database and rejects unsupported future schemas', async () => {
  const { directory, open } = fixture();
  const path = join(directory, 'workspace.sqlite3');
  writeFileSync(path, '', { mode: 0o600 });
  let db = new DatabaseSync(path);
  db.exec("CREATE TABLE workspace_settings (key TEXT PRIMARY KEY, value TEXT NOT NULL); INSERT INTO workspace_settings VALUES ('cadence','weekly');");
  db.close();
  const upgraded = open();
  assert.equal(upgraded.home().prefs.cadence, 'weekly');
  await upgraded.close();
  db = new DatabaseSync(path);
  assert.equal(db.prepare('PRAGMA user_version').get().user_version, 4);
  db.exec('ALTER TABLE workspace_goals DROP COLUMN systemOwned; PRAGMA user_version=2');
  db.close();
  const fromVersionTwo = open();
  await fromVersionTwo.close();
  db = new DatabaseSync(path);
  assert.equal(db.prepare('PRAGMA user_version').get().user_version, 4);
  db.exec('PRAGMA user_version=999');
  db.close();
  assert.throws(open, /更新版本/);
});

test('closing the desktop records the final approval and run events before closing the feed', async (t) => {
  const { directory, controller } = fixture();
  const previous = process.env.MING_AGENT_STATE_DIR;
  process.env.MING_AGENT_STATE_DIR = directory;
  t.after(() => {
    if (previous === undefined) delete process.env.MING_AGENT_STATE_DIR;
    else process.env.MING_AGENT_STATE_DIR = previous;
  });
  const runtime = attachWorkspace(controller);
  const sessionId = runtime.workspace.mainId();
  const runId = randomUUID();
  controller.event(sessionId, { seq: 1, kind: 'approval', status: 'waiting', runId, toolCallId: 'fixture' });
  controller.event(sessionId, { seq: 2, kind: 'approval', status: 'waiting', runId, toolCallId: 'abandoned' });
  controller.close = async () => {
    await new Promise(setImmediate);
    controller.event(sessionId, { seq: 3, kind: 'approval', status: 'denied', runId, toolCallId: 'fixture' });
    controller.event(sessionId, { seq: 4, kind: 'end', status: 'stopped', runId });
  };
  await runtime.close();
  const path = join(directory, 'desktop', 'workspace.sqlite3');
  const db = new DatabaseSync(path, { readOnly: true });
  assert.deepEqual(db.prepare("SELECT status FROM workspace_activities WHERE kind='approval' AND runId=? ORDER BY rowid")
    .all(runId).map(({ status }) => status), ['denied', 'stopped']);
  assert.equal(db.prepare("SELECT status FROM workspace_activities WHERE kind='end' AND runId=?").get(runId).status, 'stopped');
  db.close();
});

test('home repairs stale historical activities from persisted events and preserves live approval', async (t) => {
  const { directory } = fixture();
  const previous = process.env.MING_AGENT_STATE_DIR;
  process.env.MING_AGENT_STATE_DIR = directory;
  t.after(() => {
    if (previous === undefined) delete process.env.MING_AGENT_STATE_DIR;
    else process.env.MING_AGENT_STATE_DIR = previous;
  });
  const desktop = new DesktopController();
  t.after(() => desktop.close());
  const store = new WorkspaceStore(desktop);
  t.after(() => store.close());
  const stopped = store.mainId();
  const live = desktop.createSession({ title: 'Live approval' }).id;
  const endedRun = randomUUID();
  const liveRun = randomUUID();
  const events = new DatabaseSync(join(directory, 'desktop', 'events.sqlite3'));
  const add = (sessionId, runId, seq, payload) => {
    const event = { sessionId, runId, seq, ...payload };
    events.prepare('INSERT INTO events VALUES (?, ?, ?)').run(sessionId, seq, JSON.stringify(event));
    return event;
  };
  store.recordEvent(add(stopped, endedRun, 1, { kind: 'approval', status: 'waiting', toolCallId: 'denied-call' }));
  store.recordEvent(add(stopped, endedRun, 2, { kind: 'approval', status: 'waiting', toolCallId: 'orphan-call' }));
  store.recordEvent(add(stopped, endedRun, 3, { kind: 'tool', status: 'running', toolCallId: 'orphan-tool' }));
  store.recordEvent(add(stopped, endedRun, 4, { kind: 'task', status: 'running', taskGroup: 'child', taskId: 'orphan-task' }));
  store.recordEvent(add(stopped, endedRun, 5, { kind: 'text', text: 'draft' }));
  add(stopped, endedRun, 6, { kind: 'approval', status: 'denied', toolCallId: 'denied-call' });
  add(stopped, endedRun, 7, { kind: 'end', status: 'stopped' });
  store.recordEvent(add(live, liveRun, 1, { kind: 'approval', status: 'waiting', toolCallId: 'live-call' }));
  events.prepare('INSERT INTO active_run VALUES (1, ?, ?, ?)').run(live, liveRun, process.pid);
  events.close();
  const { activities } = store.home();
  const states = new Map(activities.filter(activity => activity.kind !== 'end')
    .map(activity => [activity.sourceMessageId, activity.status]));
  assert.equal(states.get(stopped + ':1'), 'denied');
  assert.equal(states.get(stopped + ':2'), 'stopped');
  assert.equal(states.get(stopped + ':3'), 'stopped');
  assert.equal(states.get(stopped + ':4'), 'stopped');
  assert.equal(states.get(stopped + ':5'), 'stopped');
  assert.equal(states.get(live + ':1'), 'waiting');
});

test('the real headless entry settles a due occurrence with the GUI closed', async () => {
  const directory = mkdtempSync(join(tmpdir(), 'ming-workspace-cli-'));
  const root = process.env.MING_AGENT_STATE_DIR;
  process.env.MING_AGENT_STATE_DIR = directory;
  let controller;
  let store;
  try {
    controller = new DesktopController();
    store = new WorkspaceStore(controller);
    const mainId = store.mainId();
    const goal = store.saveGoal({ title: '本地定时验证', condition: '!fixture guard', dueAt: new Date(0).toISOString() });
    await store.close();
    await controller.close();
    const result = spawnSync(process.execPath, [
      new URL('../apps/ming-agent/lib/workspace-tick.mjs', import.meta.url).pathname,
    ], { env: { ...process.env }, encoding: 'utf8', timeout: 8000 });
    assert.equal(result.status, 0, result.stderr || result.error?.message);
    controller = new DesktopController();
    store = new WorkspaceStore(controller);
    assert.equal(store.mainId(), mainId);
    assert.equal(store.home().goals.find(entry => entry.id === goal.id).status, 'completed');
    const transcript = controller.openSession(mainId).events;
    assert.equal(transcript.filter(event => event.kind === 'end' && event.status === 'completed').length, 1);
  } finally {
    await store?.close();
    await controller?.close();
    if (root === undefined) delete process.env.MING_AGENT_STATE_DIR;
    else process.env.MING_AGENT_STATE_DIR = root;
  }
});

test('the real Pi request contains the returned excerpt after restart and excludes the remaining side conversation', async (t) => {
  const state = mkdtempSync('/tmp/ming-workspace-pi-');
  const runtime = join(state, 'runtime');
  const sockets = join(runtime, 'ming-ai');
  mkdirSync(runtime, { mode: 0o700 });
  mkdirSync(sockets, { mode: 0o700 });
  const path = join(sockets, 'sca.sock');
  const returned = '食品支出每周预算 300 元。';
  const excluded = '侧聊候选甲 · 每周日对账。';
  const leftInSameReply = '私下补充：先别提交账本。';
  const requests = [];
  const server = createServer(async (request, response) => {
    const data = [];
    for await (const chunk of request) data.push(chunk);
    const raw = Buffer.concat(data).toString('utf8');
    const { model, messages } = JSON.parse(raw);
    const current = messages.findLast(message => message.role === 'user')?.content;
    const prompt = typeof current === 'string' ? current : current?.map(part => part.text).join('');
    requests.push({ raw, messages, prompt });
    const answer = {
      'SIDE FIRST': excluded,
      'SIDE SECOND': returned + leftInSameReply,
    }[prompt] || '已收到。';
    const event = (delta, finish_reason = null) => 'data: ' + JSON.stringify({
      id: 'fixture', object: 'chat.completion.chunk', model,
      choices: [{ index: 0, delta, finish_reason }],
    }) + '\n\n';
    response.writeHead(200, { 'Content-Type': 'text/event-stream' });
    response.end(event({ role: 'assistant', content: answer }) + event({}, 'stop') + 'data: [DONE]\n\n');
  });
  server.listen(path);
  await once(server, 'listening');
  chmodSync(path, 0o600);
  t.after(() => new Promise(resolve => server.close(resolve)));
  const env = { MING_AGENT_STATE_DIR: state, XDG_RUNTIME_DIR: runtime };
  for (const [name, value] of Object.entries(env)) {
    const old = process.env[name];
    process.env[name] = value;
    t.after(() => { if (old === undefined) delete process.env[name]; else process.env[name] = old; });
  }
  let controller = new DesktopController();
  let desktop = attachWorkspace(controller);
  t.after(() => desktop.close());
  async function send(sessionId, prompt) {
    const run = controller.send(sessionId, prompt);
    const deadline = AbortSignal.timeout(10_000);
    for (;;) {
      const [event] = await once(controller, 'event', { signal: deadline });
      if (event.kind !== 'end' || event.runId !== run.runId) continue;
      assert.equal(event.status, 'completed', event.detail);
      return controller.openSession(sessionId).events.filter(item => item.runId === run.runId);
    }
  }

  const main = desktop.workspace.mainId();
  const root = await send(main, 'MAIN START');
  const side = desktop.workspace.openSide({ sessionId: main, messageId: root[0].messageId });
  await send(side.id, 'SIDE FIRST');
  const second = await send(side.id, 'SIDE SECOND');
  const assistant = second.find(event => event.kind === 'text');
  assert.equal(controller.openSession(main).events.filter(event => event.kind === 'note').length, 0);
  await desktop.workspace.returnSide({ sideId: side.id, messageId: assistant.messageId, text: returned });
  await desktop.close();
  controller = new DesktopController();
  desktop = attachWorkspace(controller);
  const [note] = controller.openSession(main).events.filter(event => event.kind === 'note');
  assert.ok(note.text.includes(returned));
  await send(main, 'QA SIDE CHECK');
  const wire = requests.findLast(request => request.prompt === 'QA SIDE CHECK');
  assert.ok(wire);
  assert.ok(wire.messages.some(message => message.role === 'system' && message.content.includes(returned)));
  assert.ok(wire.raw.includes(returned));
  for (const forbidden of [excluded, leftInSameReply, 'SIDE FIRST', 'SIDE SECOND']) {
    assert.ok(!wire.raw.includes(forbidden), forbidden);
  }
});
