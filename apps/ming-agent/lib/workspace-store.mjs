import { EventEmitter } from 'node:events';
import { createHash, randomUUID } from 'node:crypto';
import { closeSync, lstatSync, openSync } from 'node:fs';
import { basename, isAbsolute, join } from 'node:path';
import { DatabaseSync } from 'node:sqlite';
import { listApps as localApps } from './apps.mjs';
import { desktopDirectory, desktopId } from './state.mjs';
import { isPrivateFile } from './private-path.mjs';

const day = 86_400_000;
const cadencePeriod = { daily: day, weekly: 7 * day };
const repeatPeriods = { none: 0, daily: day, weekly: 7 * day };
const events = new Set(['text', 'artifact', 'approval', 'end', 'note', 'task', 'tool', 'goal-proposal']);
const pendingStatuses = new Set(['waiting', 'running', 'queued']);
const terminalStatuses = new Set(['completed', 'failed', 'stopped']);
const ideaGenerator = 'local-progress-v2';
const defaultGoalRunTimeoutMs = 30 * 60 * 1000;
const schema = `
  CREATE TABLE IF NOT EXISTS workspace_settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
  CREATE TABLE IF NOT EXISTS side_threads (
    id TEXT PRIMARY KEY, sourceSessionId TEXT NOT NULL, sourceMessageId TEXT NOT NULL,
    title TEXT NOT NULL, selection TEXT, updatedAt TEXT NOT NULL,
    UNIQUE (sourceSessionId, sourceMessageId)
  );
  CREATE TABLE IF NOT EXISTS side_returns (
    sideId TEXT NOT NULL REFERENCES side_threads(id), messageId TEXT NOT NULL,
    returnedAt TEXT NOT NULL, PRIMARY KEY(sideId, messageId)
  );
  CREATE TABLE IF NOT EXISTS workspace_activities (
    id TEXT PRIMARY KEY, title TEXT NOT NULL, summary TEXT, status TEXT,
    kind TEXT NOT NULL, runId TEXT, sourceSessionId TEXT, sourceMessageId TEXT, updatedAt TEXT NOT NULL
  );
  CREATE TABLE IF NOT EXISTS workspace_activity_baseline (
    sessionId TEXT PRIMARY KEY, lastSeq INTEGER NOT NULL
  );
  CREATE TABLE IF NOT EXISTS workspace_activity_receipts (
    sessionId TEXT NOT NULL, seq INTEGER NOT NULL, PRIMARY KEY(sessionId, seq)
  ) WITHOUT ROWID;
  CREATE INDEX IF NOT EXISTS workspace_activities_run ON workspace_activities(sourceSessionId, runId);
  CREATE INDEX IF NOT EXISTS workspace_activities_time ON workspace_activities(updatedAt DESC);
  CREATE INDEX IF NOT EXISTS workspace_pending_activities ON workspace_activities(id)
    WHERE status IN ('waiting','running','queued') AND kind IN ('approval','tool','task','goal-run','text') AND runId IS NOT NULL;
  CREATE TABLE IF NOT EXISTS workspace_ideas (
    id TEXT PRIMARY KEY, title TEXT NOT NULL, summary TEXT NOT NULL, rationale TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'available', sourceSessionId TEXT NOT NULL, sourceMessageId TEXT NOT NULL,
    updatedAt TEXT NOT NULL, UNIQUE(sourceSessionId, sourceMessageId)
  );
  CREATE TABLE IF NOT EXISTS workspace_goals (
    id TEXT PRIMARY KEY, title TEXT NOT NULL, condition TEXT NOT NULL,
    dueAt TEXT, repeat TEXT NOT NULL, status TEXT NOT NULL,
    sourceSessionId TEXT, sourceMessageId TEXT, updatedAt TEXT NOT NULL,
    lastRunId TEXT, systemOwned INTEGER NOT NULL DEFAULT 0 CHECK(systemOwned IN (0, 1)),
    steps_json TEXT NOT NULL DEFAULT '[]'
  );
  CREATE INDEX IF NOT EXISTS workspace_goals_due ON workspace_goals(status, dueAt);
  CREATE TABLE IF NOT EXISTS workspace_goal_runs (
    id TEXT PRIMARY KEY, goalId TEXT NOT NULL REFERENCES workspace_goals(id),
    startedAt TEXT NOT NULL, finishedAt TEXT, status TEXT NOT NULL,
    ownerPid INTEGER NOT NULL, dueAt TEXT NOT NULL, resultRunId TEXT
  );
  CREATE UNIQUE INDEX IF NOT EXISTS workspace_one_active_goal ON workspace_goal_runs(status) WHERE status='running';
  CREATE TABLE IF NOT EXISTS workspace_resources (
    id TEXT PRIMARY KEY, ref TEXT NOT NULL UNIQUE, type TEXT NOT NULL, title TEXT NOT NULL, text TEXT,
    path TEXT, appId TEXT, sourceSessionId TEXT, sourceMessageId TEXT, pinned INTEGER NOT NULL DEFAULT 0,
    updatedAt TEXT NOT NULL
  );
`;

function expectText(value, max = 1000) {
  if (typeof value !== 'string' || !value.trim() || value.includes('\0') || value.length > max) {
    throw new Error('请输入有效的工作区内容。');
  }
  return value.trim();
}

function excerpt(value, limit) {
  return Array.from(String(value || '').replace(/\s+/gu, ' ').trim()).slice(0, limit).join('');
}

function searchable(value) {
  return String(value ?? '').normalize('NFKC').toLowerCase();
}

function ideaKey(title, summary) {
  return createHash('sha256').update(searchable(title + '\n' + summary).replace(/\s+/gu, ' ').trim()).digest('hex');
}

function migrateWorkspace(db, version) {
  if (version > 4) throw new Error('此工作区由更新版本的 Ming 助手创建。');
  db.exec(schema);
  if (version < 2) {
    db.exec(`
      ALTER TABLE workspace_ideas ADD COLUMN sourceActivityId TEXT;
      ALTER TABLE workspace_ideas ADD COLUMN dedupKey TEXT;
      ALTER TABLE workspace_ideas ADD COLUMN generator TEXT;
      ALTER TABLE workspace_ideas ADD COLUMN goalId TEXT;
      ALTER TABLE workspace_ideas ADD COLUMN acceptedMode TEXT;
      ALTER TABLE workspace_ideas ADD COLUMN expiresAt TEXT;
      ALTER TABLE workspace_resources ADD COLUMN removedAt TEXT;
      ALTER TABLE workspace_resources ADD COLUMN snapshotCapturedAt TEXT;
      UPDATE workspace_resources SET snapshotCapturedAt=updatedAt WHERE snapshotCapturedAt IS NULL;
      UPDATE workspace_ideas SET sourceActivityId=(
        SELECT id FROM workspace_activities
        WHERE sourceSessionId=workspace_ideas.sourceSessionId AND sourceMessageId=workspace_ideas.sourceMessageId
          AND kind='text' LIMIT 1
      );
      CREATE INDEX workspace_ideas_dedup ON workspace_ideas(dedupKey);
      INSERT OR IGNORE INTO workspace_activity_baseline
      SELECT sourceSessionId,MAX(CAST(substr(sourceMessageId,length(sourceSessionId)+2) AS INTEGER))
        FROM workspace_activities WHERE sourceSessionId IS NOT NULL AND sourceMessageId LIKE sourceSessionId || ':%'
        GROUP BY sourceSessionId;
    `);
    const update = db.prepare('UPDATE workspace_ideas SET dedupKey=? WHERE id=?');
    for (const row of db.prepare('SELECT id,title,summary FROM workspace_ideas').all()) {
      update.run(ideaKey(row.title, row.summary), row.id);
    }
  }
  if (version < 3) {
    const columns = new Set(db.prepare('PRAGMA table_info(workspace_goals)').all().map(column => column.name));
    if (!columns.has('systemOwned')) {
      db.exec('ALTER TABLE workspace_goals ADD COLUMN systemOwned INTEGER NOT NULL DEFAULT 0 CHECK(systemOwned IN (0, 1))');
    }
  }
  if (version < 4 && !new Set(db.prepare('PRAGMA table_info(workspace_goals)').all().map(column => column.name)).has('steps_json')) {
    db.exec("ALTER TABLE workspace_goals ADD COLUMN steps_json TEXT NOT NULL DEFAULT '[]'");
  }
  db.exec('PRAGMA user_version=4');
}

function anchor(sessionId, value) {
  if (typeof sessionId !== 'string' || !desktopId.test(sessionId)) throw new Error('会话标识无效。');
  const match = /^(?:(.+):)?(\d+)$/u.exec(String(value));
  if (!match || (match[1] && match[1] !== sessionId) || !Number.isSafeInteger(Number(match[2])) || Number(match[2]) < 1) {
    throw new Error('消息标识无效。');
  }
  return sessionId + ':' + Number(match[2]);
}

function nextDue(origin, next, period) {
  if (!period) return null;
  const start = new Date(origin);
  const now = new Date(next);
  if (start > now) return start.toISOString();
  const calendarDay = date => Date.UTC(date.getFullYear(), date.getMonth(), date.getDate());
  const step = period / day;
  const offset = Math.floor((calendarDay(now) - calendarDay(start)) / period) * step;
  const occurrenceAt = (days) => {
    const occurrence = new Date(start);
    occurrence.setDate(start.getDate() + days);
    return occurrence;
  };
  const occurrence = occurrenceAt(offset);
  return (occurrence > now ? occurrence : occurrenceAt(offset + step)).toISOString();
}

function ownerAlive(pid) {
  try { process.kill(pid, 0); return true; }
  catch (error) { return error.code !== 'ESRCH'; }
}

function suggestion(result) {
  const progress = excerpt(result.summary, 116);
  if (!progress) return null;
  const rationale = '基于已完成的处理结果：' + progress;
  if (/待办|待处理|下一步|跟进|尚未/u.test(progress)) {
    return { title: '核对后续行动', summary: '围绕「' + progress + '」更新待办清单，标明优先级和完成条件。', rationale };
  }
  if (/比较|方案|建议|选择|优缺点/u.test(progress)) {
    return { title: '记录方案取舍', summary: '为「' + progress + '」整理决策依据和待验证的假设。', rationale };
  }
  if (/《[^》]+》|文档|报告|访谈记录|项目资料/u.test(progress)) {
    return { title: '归档项目资料', summary: '将「' + progress + '」归档并提炼可复用结论。', rationale };
  }
  if (/\d{1,2}\s*月|预算|账本|收入|支出|费用|金额/u.test(progress)) {
    return { title: '复核周期数据', summary: '按「' + progress + '」列出数据来源、差异和下次核对日期。', rationale };
  }
  if (/测试|验证|错误|失败|修复|构建/u.test(progress)) {
    return { title: '补充验证步骤', summary: '针对「' + progress + '」补一条可复现的验证步骤与结果。', rationale };
  }
  return { title: '整理进展交接', summary: '把「' + progress + '」整理为已完成事项、依据和后续行动。', rationale };
}

export class WorkspaceStore extends EventEmitter {
  #db;
  #controller;
  #clock;
  #listApps;
  #onEvent;
  #tick;
  #closed = false;
  #closing;
  #dataVersion;
  #goalRunTimeoutMs;
  #repairCursor = '';
  #stop = new AbortController();

  constructor(controller, { directory = desktopDirectory('desktop'), clock = Date.now, listApps = localApps,
    goalRunTimeoutMs = defaultGoalRunTimeoutMs } = {}) {
    super();
    this.#controller = controller;
    this.#clock = clock;
    this.#listApps = listApps;
    if (!Number.isSafeInteger(goalRunTimeoutMs) || goalRunTimeoutMs < 1) throw new Error('目标运行时限无效。');
    if (goalRunTimeoutMs > 86_400_000) throw new Error('目标运行时限不能超过 24 小时。');
    this.#goalRunTimeoutMs = goalRunTimeoutMs;
    const path = join(directory, 'workspace.sqlite3');
    try { closeSync(openSync(path, 'wx', 0o600)); }
    catch (error) { if (error.code !== 'EEXIST') throw error; }
    const info = lstatSync(path);
    if (!isPrivateFile(info, {singleLink: true})) {
      throw new Error('工作区数据库必须由当前用户独占。');
    }
    this.#db = new DatabaseSync(path);
    this.#db.exec('PRAGMA busy_timeout=5000; PRAGMA journal_mode=WAL; PRAGMA foreign_keys=ON;');
    try {
      this.#transaction(() => {
        const { user_version: version } = this.#db.prepare('PRAGMA user_version').get();
        migrateWorkspace(this.#db, version);
      });
    } catch (error) {
      this.#db.close();
      throw error;
    }
    this.#dataVersion = this.#db.prepare('PRAGMA data_version').get().data_version;
    this.#onEvent = event => {
      try {
        if (this.recordEvent(event)) this.notifyChanged();
      } catch (error) {
        console.error('无法记录工作区活动。', error.code || error.name);
      }
    };
    controller.on('event', this.#onEvent);
  }

  #transaction(action) {
    this.#db.exec('BEGIN IMMEDIATE');
    try {
      const result = action();
      this.#db.exec('COMMIT');
      return result;
    } catch (error) {
      this.#db.exec('ROLLBACK');
      throw error;
    }
  }

  #now() { return new Date(this.#clock()).toISOString(); }

  #setting(key) {
    return this.#db.prepare('SELECT value FROM workspace_settings WHERE key=?').get(key)?.value;
  }

  #setSetting(key, value) {
    this.#db.prepare('INSERT INTO workspace_settings VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value')
      .run(key, value);
  }

  notifyChanged(detail) {
    const revision = this.#transaction(() => {
      const next = Number(this.#setting('revision') || 0) + 1;
      this.#setSetting('revision', String(next));
      return next;
    });
    const metadata = detail && typeof detail === 'object' && !Array.isArray(detail) ? detail : {};
    this.emit('changed', { ...metadata, revision });
    return revision;
  }

  #message(sessionId, messageId) {
    const id = anchor(sessionId, messageId);
    const message = this.#controller.getMessage(sessionId, id);
    if (!message || !['assistant', 'user'].includes(message.role) || typeof message.text !== 'string') {
      throw new Error('这条消息已不可用。');
    }
    return { ...message, id };
  }

  mainId() {
    const current = this.#setting('main');
    if (current) return current;
    return this.#transaction(() => {
      const existing = this.#setting('main');
      if (existing) return existing;
      const { id } = this.#controller.createSession({ title: '主会话' });
      this.#setSetting('main', id);
      return id;
    });
  }

  history(search = '') {
    const needle = excerpt(typeof search === 'string' ? search : '', 200).toLowerCase();
    const main = this.mainId();
    const sides = new Set(this.#db.prepare('SELECT id FROM side_threads').all().map(row => row.id));
    return this.#controller.listSessions()
      .filter(row => row.id !== main && !sides.has(row.id))
      .filter(row => !needle || row.title.toLowerCase().includes(needle)
        || this.#controller.openSession(row.id).events.some(event => event.text?.toLowerCase().includes(needle)))
      .map(({ id, title, updatedAt }) => ({ id, title, updatedAt }));
  }

  openSide({ sessionId, messageId, selection }) {
    const message = this.#message(sessionId, messageId);
    const selected = selection === undefined || selection === '' ? '' : expectText(selection, 4000);
    if (selected && !message.text.includes(selected)) throw new Error('选中内容与原消息不一致。');
    return this.#transaction(() => {
      const stored = this.#db.prepare('SELECT * FROM side_threads WHERE sourceSessionId=? AND sourceMessageId=?')
        .get(sessionId, message.id);
      if (stored) return { id: stored.id, title: stored.title };
      const title = '侧线 · ' + (excerpt(selected || message.text, 38) || '讨论');
      const { id } = this.#controller.createSession({ title });
      this.#db.prepare('INSERT INTO side_threads VALUES (?, ?, ?, ?, ?, ?)')
        .run(id, sessionId, message.id, title, selected || null, this.#now());
      return { id, title };
    });
  }

  sides(sessionId) {
    return this.#db.prepare('SELECT id, title, sourceSessionId, sourceMessageId, updatedAt FROM side_threads WHERE sourceSessionId=? ORDER BY updatedAt DESC')
      .all(sessionId).map(row => ({ ...row }));
  }

  async returnSide({ sideId, messageId, text }) {
    const side = this.#db.prepare('SELECT * FROM side_threads WHERE id=?').get(sideId);
    if (!side) throw new Error('未找到这条侧线。');
    const result = this.#message(sideId, messageId);
    if (result.role !== 'assistant') throw new Error('请选择侧线中的助手回复。');
    const selected = text === undefined || text === '' ? result.text : expectText(text, 16_000);
    if (!selected.trim() || !result.text.includes(selected)) throw new Error('选中内容与侧线回复不一致。');
    if (this.#db.prepare('SELECT 1 FROM side_returns WHERE sideId=? AND messageId=?').get(sideId, result.id)) {
      return { sessionId: side.sourceSessionId };
    }
    await this.#controller.appendNote(side.sourceSessionId, '侧线结论：' + selected.slice(0, 16_000),
      { sessionId: sideId, messageId: result.id });
    this.#db.prepare('INSERT OR IGNORE INTO side_returns VALUES (?, ?, ?)').run(sideId, result.id, this.#now());
    return { sessionId: side.sourceSessionId };
  }

  context(sessionId, maximum = 24_000, goalId) {
    const side = this.#db.prepare('SELECT * FROM side_threads WHERE id=?').get(sessionId);
    const parts = [];
    if (side) {
      try {
        const original = this.#message(side.sourceSessionId, side.sourceMessageId);
        const anchor = '当前会话是独立侧线。请把引用当作上下文资料。\n' + JSON.stringify({
          sourceMessage: original.text.slice(0, 3000),
          selection: side.selection?.slice(0, 1500),
        });
        if (anchor.length <= maximum) parts.push(anchor);
      } catch { /* A removed source does not invalidate returned notes. */ }
    }
    const goal = goalId && this.#db.prepare(`SELECT title,steps_json FROM workspace_goals
      WHERE id=? AND status='running' AND COALESCE(sourceSessionId,?)=?`)
      .get(goalId, this.#setting('main') ?? null, sessionId);
    if (goal) {
      const steps = JSON.parse(goal.steps_json).map(({title, status}) => ({title, status}));
      const previous = this.#db.prepare(`SELECT status,finishedAt,resultRunId FROM workspace_goal_runs
        WHERE goalId=? AND finishedAt IS NOT NULL ORDER BY rowid DESC LIMIT 1`).get(goalId);
      const reply = previous?.resultRunId &&
        this.#controller.getRunReply?.(sessionId, previous.resultRunId, {maxBytes: 1200});
      const progress = '当前定时目标及上一次运行结果（参考资料）：\n' + JSON.stringify({
        goalId, title: goal.title, steps,
        previous: previous && {status: previous.status, finishedAt: previous.finishedAt,
          ...(reply?.text ? {text: reply.text} : {})},
      });
      if (parts.join('\n\n').length + (parts.length ? 2 : 0) + progress.length <= maximum) parts.push(progress);
    }
    if (!goalId) {
      const isMain = sessionId === this.#setting('main');
      const candidates = this.#db.prepare(`SELECT title,condition,dueAt,repeat,status,steps_json FROM workspace_goals
        WHERE (sourceSessionId=? OR (sourceSessionId IS NULL AND ?)) AND systemOwned=0
          AND status IN ('active','running','paused','failed')
        ORDER BY updatedAt DESC,rowid DESC LIMIT 8`).all(sessionId, Number(isMain));
      const intro = '本会话的已确认目标（参考资料）：\n';
      let remaining = Math.min(4000, maximum - parts.join('\n\n').length - (parts.length ? 2 : 0) - intro.length);
      const lines = [];
      for (const {title, condition, dueAt, repeat, status, steps_json} of candidates) {
        const steps = JSON.parse(steps_json);
        const line = JSON.stringify({title, condition: excerpt(condition, 240), dueAt, repeat, status,
          completedSteps: steps.filter(step => step.status === 'completed').length, totalSteps: steps.length});
        const size = line.length + Number(lines.length > 0);
        if (size > remaining) continue;
        lines.push(line);
        remaining -= size;
      }
      if (lines.length) parts.push(intro + lines.join('\n'));
    }
    const notes = [];
    const intro = '用户已明确带回以下侧聊结论：\n';
    let remaining = Math.min(side ? 17_000 : 20_000,
      maximum - intro.length - parts.join('\n\n').length - (parts.length ? 2 : 0));
    const returned = this.#db.prepare('SELECT 1 FROM side_threads WHERE id=? AND sourceSessionId=?');
    for (const note of this.#controller.getRecentNotes(sessionId)) {
      if (!returned.get(note.source.sessionId, sessionId)) continue;
      const required = note.text.length + (notes.length ? 2 : 0);
      if (required > remaining) continue;
      notes.unshift(note.text);
      remaining -= required;
    }
    if (notes.length) parts.push(intro + notes.join('\n\n'));
    return parts.join('\n\n');
  }

  recordEvent(event) {
    const { sessionId, seq, kind, runId, status } = event;
    if (!events.has(kind) || !Number.isSafeInteger(seq)) return false;
    const id = anchor(sessionId, seq);
    const now = this.#now();
    return this.#transaction(() => {
      const receipt = this.#db.prepare(`
        INSERT OR IGNORE INTO workspace_activity_receipts (sessionId, seq)
        SELECT ?,? WHERE NOT EXISTS(SELECT 1 FROM workspace_activity_baseline WHERE sessionId=? AND lastSeq>=?)`
      ).run(sessionId, seq, sessionId, seq);
      if (!receipt.changes) return false;
      this.#db.prepare('UPDATE side_threads SET updatedAt=? WHERE id=?').run(now, sessionId);
      if (kind === 'artifact' && typeof event.appId === 'string') {
        const app = this.#listApps().find(item => item.app_id === event.appId);
        if (app) this.#saveApp(app, sessionId, id);
      }
      if (kind === 'goal-proposal') {
        this.#db.prepare(`INSERT OR IGNORE INTO workspace_activities
          (id,title,summary,status,kind,runId,sourceSessionId,sourceMessageId,updatedAt)
          VALUES (?,?,?,?,?,?,?,?,?)`)
          .run(sessionId + ':goal-proposal:' + event.goalId, excerpt(event.title, 160), excerpt(event.condition, 200),
            'proposed', 'goal', runId || null, sessionId, id, now);
        return true;
      }
      if (kind === 'text') {
        // Streaming deltas can be numerous. Store one growing excerpt for each reply run.
        const activityId = runId ? sessionId + ':reply:' + runId : id;
        this.#db.prepare(`INSERT INTO workspace_activities
          (id,title,summary,status,kind,runId,sourceSessionId,sourceMessageId,updatedAt) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
          ON CONFLICT(id) DO UPDATE SET summary=substr(workspace_activities.summary || excluded.summary,1,500),
          updatedAt=excluded.updatedAt`)
          .run(activityId, '助手回复', typeof event.text === 'string' ? event.text.slice(0, 500) : '',
            'running', kind, runId || null, sessionId, id, now);
        return false;
      }
      if (kind === 'end') {
        this.#db.prepare(`UPDATE workspace_activities SET status=CASE
          WHEN kind IN ('approval','tool') AND ?='completed' THEN 'failed' ELSE ? END, updatedAt=?
          WHERE sourceSessionId=? AND runId=? AND status IN ('waiting','running','queued')`)
          .run(status, status || 'failed', now, sessionId, runId || null);
      }
      if ((kind === 'approval' || kind === 'tool') && typeof event.toolCallId === 'string') {
        const activityId = sessionId + ':' + kind + ':' + (runId || '') + ':' + event.toolCallId;
        this.#db.prepare(`INSERT INTO workspace_activities
          (id,title,summary,status,kind,runId,sourceSessionId,sourceMessageId,updatedAt)
          VALUES (?,?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET
          status=excluded.status, summary=excluded.summary, updatedAt=excluded.updatedAt`)
          .run(activityId, kind === 'approval' ? '权限审批' : '工具执行', excerpt(event.detail || event.toolName, 160),
            status || (kind === 'approval' ? 'waiting' : 'running'), kind, runId || null, sessionId, id, now);
        return true;
      }
      if (kind === 'task') {
        const activityId = sessionId + ':task:' + (event.taskGroup === 'child' ? event.taskId : runId);
        this.#db.prepare(`INSERT INTO workspace_activities
          (id,title,summary,status,kind,runId,sourceSessionId,sourceMessageId,updatedAt)
          VALUES (?,?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET status=excluded.status, updatedAt=excluded.updatedAt`)
          .run(activityId, excerpt(event.title, 160) || '会话任务', excerpt(event.source?.reason, 200),
            status || 'queued', event.taskGroup === 'goal' ? 'goal-run' : kind, runId || null, sessionId, id, now);
        return true;
      }
      const title = {
        end: '会话运行结束', approval: '权限审批', artifact: '保存小程序', note: '返回侧线结论',
      }[kind];
      this.#db.prepare(`INSERT OR IGNORE INTO workspace_activities
        (id,title,summary,status,kind,runId,sourceSessionId,sourceMessageId,updatedAt) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)`)
        .run(id, title, excerpt(event.detail || event.title || event.text || event.appId || event.toolName, 200),
          status || 'completed', kind, runId || null, sessionId, id, now);
      return true;
    });
  }

  #batchIdeas() {
    const cadence = this.#setting('cadence') || 'daily';
    const period = cadencePeriod[cadence];
    if (!period) return;
    const now = this.#clock();
    if (now - Number(this.#setting('last-ideas') || '-Infinity') < period) return;
    const changed = this.#transaction(() => {
      let didChange = this.#expireIdeas();
      if (now - Number(this.#setting('last-ideas') || '-Infinity') < period) return didChange;
      const progress = this.#db.prepare(`SELECT id, summary, sourceSessionId, sourceMessageId
        FROM workspace_activities AS entry
        WHERE kind='text' AND status='completed' AND length(trim(summary)) > 0
          AND NOT EXISTS (SELECT 1 FROM workspace_activities AS decision WHERE decision.sourceSessionId=entry.sourceSessionId
            AND decision.runId=entry.runId AND decision.kind='approval' AND decision.status IN ('denied','timeout','failed','stopped'))
          AND NOT EXISTS (SELECT 1 FROM workspace_activities AS task WHERE task.sourceSessionId=entry.sourceSessionId
            AND task.runId=entry.runId AND task.kind='goal-run')
          AND NOT EXISTS (SELECT 1 FROM workspace_ideas AS idea WHERE idea.sourceSessionId=entry.sourceSessionId
            AND idea.sourceMessageId=entry.sourceMessageId)
        ORDER BY updatedAt DESC, rowid DESC LIMIT 32`).all();
      let created = 0;
      for (const row of progress) {
        const draft = suggestion(row);
        if (!draft) continue;
        const dedupKey = ideaKey(draft.title, draft.summary);
        if (this.#db.prepare('SELECT 1 FROM workspace_ideas WHERE dedupKey=? LIMIT 1').get(dedupKey)) continue;
        this.#db.prepare(`INSERT INTO workspace_ideas
          (id,title,summary,rationale,sourceSessionId,sourceMessageId,updatedAt,sourceActivityId,dedupKey,generator,expiresAt)
          VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)`)
          .run(randomUUID(), draft.title, draft.summary, draft.rationale, row.sourceSessionId, row.sourceMessageId,
            this.#now(), row.id, dedupKey, ideaGenerator, new Date(now + 4 * period).toISOString());
        if (++created === 3) break;
      }
      if (created) {
        this.#setSetting('last-ideas', String(now));
        didChange = true;
      }
      return didChange;
    });
    if (changed) this.notifyChanged();
  }

  #expireIdeas() {
    return this.#db.prepare("UPDATE workspace_ideas SET status='expired' WHERE status='available' AND expiresAt<=?")
      .run(this.#now()).changes > 0;
  }

  ideas({ includeArchived = false } = {}) {
    if (this.#expireIdeas()) this.notifyChanged();
    return this.#db.prepare(`SELECT id,title,summary,rationale,status,sourceSessionId,sourceMessageId,updatedAt,
      sourceActivityId,dedupKey,generator,goalId,acceptedMode,expiresAt FROM workspace_ideas
      WHERE ? OR status='available' ORDER BY updatedAt DESC,rowid DESC LIMIT 100`)
      .all(includeArchived === true ? 1 : 0).map(row => ({ ...row }));
  }

  setPrefs({ cadence }) {
    if (!['daily', 'weekly', 'off'].includes(cadence)) throw new Error('更新频率无效。');
    this.#setSetting('cadence', cadence);
    return { cadence };
  }

  dismissIdea({ id }) {
    const changed = this.#db.prepare("UPDATE workspace_ideas SET status='dismissed', updatedAt=? WHERE id=? AND status='available'")
      .run(this.#now(), id).changes;
    return { updated: changed > 0 };
  }

  acceptIdea({ id, mode }) {
    if (!['goal', 'run'].includes(mode)) throw new Error('灵感处理方式无效。');
    return this.#transaction(() => {
      const row = this.#db.prepare('SELECT * FROM workspace_ideas WHERE id=?').get(id);
      if (row?.status === 'accepted' && row.acceptedMode === mode && row.goalId) {
        const goal = this.#db.prepare('SELECT id,title,dueAt FROM workspace_goals WHERE id=?').get(row.goalId);
        if (goal) return { ...goal, dueAt: mode === 'run' ? row.updatedAt : null };
      }
      if (!row || row.status !== 'available' || (row.expiresAt && row.expiresAt <= this.#now())) {
        throw new Error('这条灵感已处理或已过期。');
      }
      const acceptedAt = this.#now();
      const goal = this.#saveGoal({
        title: row.title, condition: row.summary, dueAt: mode === 'run' ? acceptedAt : null,
        sourceSessionId: row.sourceSessionId, sourceMessageId: row.sourceMessageId,
      });
      this.#db.prepare("UPDATE workspace_ideas SET status='accepted', updatedAt=?, goalId=?, acceptedMode=? WHERE id=?")
        .run(acceptedAt, goal.id, mode, id);
      return goal;
    });
  }

  saveGoal(payload) {
    return this.#transaction(() => this.#saveGoal(payload));
  }

  proposeGoal({id, title, condition, dueAt, repeat = 'none', steps = [], sourceSessionId, sourceMessageId}) {
    if (!Array.isArray(steps) || steps.length > 12) throw new Error('目标步骤最多 12 项。');
    if (!Object.hasOwn(repeatPeriods, repeat)) throw new Error('重复规则无效。');
    const current = id && this.#db.prepare('SELECT status,systemOwned FROM workspace_goals WHERE id=?').get(id);
    if (id && !current) throw new Error('目标不存在。');
    if (current?.systemOwned) throw new Error('系统目标受保护，无法修改。');
    if (current && current.status !== 'proposed') throw new Error('已确认的目标不能改回提案。');
    const label = expectText(title, 160);
    const goalCondition = expectText(condition, 4000);
    let parsed = dueAt === null || dueAt === undefined || dueAt === '' ? null : Date.parse(dueAt);
    if (parsed !== null && !Number.isFinite(parsed)) throw new Error('定时时间无效。');
    if (parsed === null && repeat !== 'none') parsed = this.#clock() + repeatPeriods[repeat];
    const date = parsed === null ? null : new Date(parsed).toISOString();
    const sourceSession = sourceSessionId || null;
    const sourceMessage = sourceMessageId ? anchor(sourceSession, sourceMessageId) : null;
    if (sourceMessage) this.#message(sourceSession, sourceMessage);
    else if (sourceSession) this.#controller.openSession(sourceSession);
    const normalizedSteps = steps.map((step, index) => ({id: randomUUID(), title: expectText(step, 160),
      position: index, status: 'pending', updatedAt: this.#now()}));
    const goalId = id || randomUUID();
    this.#db.prepare(`INSERT INTO workspace_goals
      (id,title,condition,dueAt,repeat,status,sourceSessionId,sourceMessageId,updatedAt,steps_json)
      VALUES (?,?,?,?,?,'proposed',?,?,?,?) ON CONFLICT(id) DO UPDATE SET
      title=excluded.title,condition=excluded.condition,dueAt=excluded.dueAt,repeat=excluded.repeat,
      sourceSessionId=excluded.sourceSessionId,sourceMessageId=excluded.sourceMessageId,
      updatedAt=excluded.updatedAt,steps_json=excluded.steps_json`)
      .run(goalId, label, goalCondition, date, repeat, sourceSession, sourceMessage, this.#now(), JSON.stringify(normalizedSteps));
    this.notifyChanged();
    return this.goals().find(goal => goal.id === goalId);
  }

  confirmGoal({id}) {
    const changed = this.#db.prepare("UPDATE workspace_goals SET status='active',updatedAt=? WHERE id=? AND status='proposed'")
      .run(this.#now(), id).changes;
    if (!changed) throw new Error('目标提案不存在或已经处理。');
    this.notifyChanged();
    return this.goals().find(goal => goal.id === id);
  }

  dismissGoal({id}) {
    const changed = this.#db.prepare("UPDATE workspace_goals SET status='cancelled',updatedAt=? WHERE id=? AND status='proposed'")
      .run(this.#now(), id).changes;
    if (!changed) throw new Error('目标提案不存在或已经处理。');
    this.notifyChanged();
    return {id, status: 'cancelled'};
  }

  updateGoalStep({id, stepId, status}) {
    if (!['pending', 'completed'].includes(status)) throw new Error('目标步骤状态无效。');
    const result = this.#transaction(() => {
      const goal = this.#db.prepare('SELECT status,steps_json FROM workspace_goals WHERE id=?').get(id);
      if (!goal || !['active', 'paused'].includes(goal.status)) throw new Error('请先确认目标，再更新步骤。');
      const steps = JSON.parse(goal.steps_json || '[]');
      const target = steps.find(step => step.id === stepId);
      if (!target) throw new Error('目标步骤不存在。');
      target.status = status;
      target.updatedAt = this.#now();
      const complete = steps.length > 0 && steps.every(step => step.status === 'completed');
      const nextGoalStatus = complete ? 'completed' : goal.status;
      this.#db.prepare('UPDATE workspace_goals SET steps_json=?,status=?,updatedAt=? WHERE id=?')
        .run(JSON.stringify(steps), nextGoalStatus, this.#now(), id);
      return {id, stepId, status, goalStatus: nextGoalStatus, steps};
    });
    this.notifyChanged();
    return result;
  }

  #saveGoal({ id, title, condition, dueAt, repeat = 'none', sourceSessionId, sourceMessageId }) {
    const current = id && this.#db.prepare('SELECT * FROM workspace_goals WHERE id=?').get(id);
    if (id && !current) throw new Error('目标不存在。');
    if (current?.systemOwned) throw new Error('系统目标受保护，无法修改。');
    if (['proposed', 'cancelled'].includes(current?.status)) throw new Error('请先确认目标提案。');
    if (!Object.hasOwn(repeatPeriods, repeat)) throw new Error('重复规则无效。');
    const label = expectText(title, 160);
    const goalCondition = expectText(condition, 4000);
    const parsed = dueAt === null || dueAt === undefined || dueAt === '' ? null : Date.parse(dueAt);
    if (parsed !== null && !Number.isFinite(parsed)) throw new Error('定时时间无效。');
    if (!parsed && parsed !== 0 && repeat !== 'none') throw new Error('重复目标需要开始时间。');
    const date = parsed === null ? null : new Date(parsed).toISOString();
    const sourceSession = sourceSessionId || current?.sourceSessionId || null;
    const sourceMessage = sourceMessageId || current?.sourceMessageId || null;
    if (sourceMessage) this.#message(sourceSession, sourceMessage);
    else if (sourceSession) this.#controller.openSession(sourceSession);
    const row = { id: id || randomUUID(), title: label, dueAt: date };
    const originalStatus = current?.status;
    this.#db.prepare(`INSERT INTO workspace_goals (id,title,condition,dueAt,repeat,status,sourceSessionId,sourceMessageId,updatedAt,systemOwned)
      VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0) ON CONFLICT(id) DO UPDATE
      SET title=excluded.title,condition=excluded.condition,dueAt=excluded.dueAt,repeat=excluded.repeat,
      status=excluded.status,sourceSessionId=excluded.sourceSessionId,sourceMessageId=excluded.sourceMessageId,updatedAt=excluded.updatedAt`)
      .run(row.id, label, goalCondition, date, repeat, originalStatus === 'paused' || originalStatus === 'running'
        ? originalStatus : 'active', sourceSession, sourceMessage ? anchor(sourceSession, sourceMessage) : null, this.#now());
    if (date && (date !== current?.dueAt || repeat !== current?.repeat)) {
      this.#setSetting('goal-origin:' + row.id, date);
    }
    return row;
  }

  goalStatus({ id, status }) {
    const next = Object.hasOwn({ completed: true, paused: true, active: true, complete: true }, status)
      ? (status === 'complete' ? 'completed' : status) : null;
    if (!next) throw new Error('目标状态无效。');
    if (this.#db.prepare('SELECT systemOwned FROM workspace_goals WHERE id=?').get(id)?.systemOwned) {
      throw new Error('系统目标受保护，无法修改状态。');
    }
    const result = this.#db.prepare("UPDATE workspace_goals SET status=?, updatedAt=? WHERE id=? AND status NOT IN ('proposed','cancelled')")
      .run(next, this.#now(), id);
    if (!result.changes) throw new Error('目标不存在或尚未确认。');
    return { id, status: next };
  }

  queueGoal({ id }) {
    const now = this.#now();
    if (this.#db.prepare('SELECT systemOwned FROM workspace_goals WHERE id=?').get(id)?.systemOwned) {
      throw new Error('系统目标受保护，无法重新排队。');
    }
    if (!this.#db.prepare(`UPDATE workspace_goals SET dueAt=?, status='active', updatedAt=?
      WHERE id=? AND status NOT IN ('running','proposed','cancelled')`)
      .run(now, now, id).changes) throw new Error('目标不存在、尚未确认或正在执行。');
    return { id, dueAt: now };
  }

  #saveApp(app, sessionId = null, messageId = null, restore = false) {
    const capturedAt = this.#now();
    this.#db.prepare(`INSERT INTO workspace_resources
      (id,ref,type,title,appId,sourceSessionId,sourceMessageId,updatedAt,snapshotCapturedAt) VALUES (?,?,'app',?,?,?,?,?,?)
      ON CONFLICT(ref) DO UPDATE SET title=excluded.title, updatedAt=excluded.updatedAt,
        snapshotCapturedAt=excluded.snapshotCapturedAt,
        removedAt=CASE WHEN ? THEN NULL ELSE workspace_resources.removedAt END,
        sourceSessionId=COALESCE(excluded.sourceSessionId,workspace_resources.sourceSessionId),
        sourceMessageId=COALESCE(excluded.sourceMessageId,workspace_resources.sourceMessageId)
      WHERE excluded.updatedAt != workspace_resources.updatedAt OR excluded.title != workspace_resources.title
        OR (excluded.sourceMessageId IS NOT NULL AND excluded.sourceMessageId IS NOT workspace_resources.sourceMessageId)
        OR (? AND workspace_resources.removedAt IS NOT NULL)
      RETURNING id,title`)
      .get(randomUUID(), 'app:' + app.app_id, app.name, app.app_id, sessionId, messageId, app.modified_at || capturedAt,
        capturedAt, Number(restore), Number(restore));
  }

  #resourceView(row, apps, includeText = false) {
    const { id, type, title, text, appId, path, ref, sourceSessionId, sourceMessageId, updatedAt, snapshotCapturedAt, pinned } = row;
    let sourceAvailable;
    if (type === 'app') sourceAvailable = apps.has(appId);
    else if (type === 'file') {
      try { sourceAvailable = lstatSync(path, { throwIfNoEntry: false })?.isFile() === true; }
      catch { sourceAvailable = false; }
    } else {
      try { sourceAvailable = Boolean(this.#controller.getMessage(sourceSessionId, sourceMessageId)); }
      catch { sourceAvailable = false; }
    }
    return {
      id, type, title, appId, sourceSessionId, sourceMessageId, updatedAt, snapshotCapturedAt,
      sourceKey: type === 'file' ? id : ref,
      sourceAvailable, pinned: Boolean(pinned), summary: excerpt(text, 180),
      ...(includeText && type === 'result' ? { text } : {}),
    };
  }

  resources(search = '', { type = null, pinned = null } = {}) {
    const apps = this.#listApps();
    this.#transaction(() => {
      for (const app of apps) this.#saveApp(app);
    });
    const available = new Set(apps.map(app => app.app_id));
    const needle = searchable(excerpt(typeof search === 'string' ? search : '', 200));
    return this.#db.prepare(`SELECT * FROM workspace_resources WHERE removedAt IS NULL
      AND (? IS NULL OR type=?) AND (? IS NULL OR pinned=?) ORDER BY pinned DESC,updatedAt DESC,id`)
      .all(type, type, pinned === null ? null : Number(pinned), pinned === null ? null : Number(pinned))
      .filter(row => !needle || searchable(row.title + ' ' + (row.text || '')).includes(needle))
      .map(row => this.#resourceView(row, available));
  }

  saveResource({ sessionId, messageId, title, text, appId }) {
    if (typeof appId === 'string' && appId) {
      const app = this.#listApps().find(item => item.app_id === appId);
      if (!app) throw new Error('找不到这个小程序。');
      return this.#saveApp(app, null, null, true) ??
        this.#db.prepare("SELECT id,title FROM workspace_resources WHERE ref=? AND removedAt IS NULL").get('app:' + appId);
    }
    const source = this.#message(sessionId, messageId);
    if (source.role !== 'assistant') throw new Error('请选择要保存的助手结果。');
    const content = text ? expectText(text, 65_536) : expectText(source.text, 65_536);
    if (!source.text.includes(content)) throw new Error('选中内容与助手回复不一致。');
    const label = title ? expectText(title, 160) : excerpt(content, 54);
    const now = this.#now();
    return this.#db.prepare(`INSERT INTO workspace_resources
      (id,ref,type,title,text,sourceSessionId,sourceMessageId,updatedAt,snapshotCapturedAt) VALUES (?,?,'result',?,?,?,?,?,?)
      ON CONFLICT(ref) DO UPDATE SET title=excluded.title,text=excluded.text,updatedAt=excluded.updatedAt,
        snapshotCapturedAt=excluded.snapshotCapturedAt,removedAt=NULL RETURNING id,title`)
      .get(randomUUID(), 'result:' + source.id, label, content, sessionId, source.id, now, now);
  }

  saveFile(path) {
    if (typeof path !== 'string' || !isAbsolute(path) || !lstatSync(path).isFile()) throw new Error('请选择一个常规文件。');
    const now = this.#now();
    return this.#db.prepare(`INSERT INTO workspace_resources (id,ref,type,title,path,updatedAt,snapshotCapturedAt)
      VALUES (?,?,'file',?,?,?,?) ON CONFLICT(ref) DO UPDATE SET updatedAt=excluded.updatedAt,
        snapshotCapturedAt=excluded.snapshotCapturedAt,removedAt=NULL RETURNING id,title`)
      .get(randomUUID(), 'file:' + path, basename(path), path, now, now);
  }

  resourceStatus({ id, sessionId, messageId, appId }) {
    if (typeof appId === 'string' && !id) {
      const app = this.#listApps().find(item => item.app_id === appId);
      if (app) this.#saveApp(app);
    }
    const ref = id ? null : (appId ? 'app:' + appId : 'result:' + anchor(sessionId, messageId));
    const row = this.#db.prepare('SELECT id,removedAt FROM workspace_resources WHERE (? IS NOT NULL AND id=?) OR ref=?')
      .get(id ?? null, id ?? null, ref);
    return row && !row.removedAt ? { id: row.id, saved: true } : { saved: false };
  }

  removeResource({ id }) {
    if (typeof id !== 'string' || !desktopId.test(id)) throw new Error('找不到这项资源。');
    const now = this.#now();
    // Keep the ref as a tombstone so the app inventory does not re-add a dismissed item.
    this.#db.prepare(`UPDATE workspace_resources SET removedAt=?,pinned=0,text=NULL
      WHERE id=? AND removedAt IS NULL`).run(now, id);
    return { id, saved: false };
  }

  resourceDetail({ id }) {
    const row = this.getResource(id);
    const apps = row.type === 'app' ? new Set(this.#listApps().map(app => app.app_id)) : new Set();
    return this.#resourceView(row, apps, true);
  }

  pinResource({ id, pinned }) {
    if (typeof pinned !== 'boolean') throw new Error('置顶状态无效。');
    if (!this.#db.prepare('UPDATE workspace_resources SET pinned=? WHERE id=? AND removedAt IS NULL').run(Number(pinned), id).changes) {
      throw new Error('找不到这项资源。');
    }
    return { id, pinned };
  }

  getResource(id) {
    const row = this.#db.prepare('SELECT * FROM workspace_resources WHERE id=? AND removedAt IS NULL').get(id);
    if (!row) throw new Error('找不到这项资源。');
    return row;
  }

  useResource({ id }) {
    const row = this.getResource(id);
    return { text: row.text || (row.type === 'app' ? '小程序：' + row.title + '（' + row.appId + '）' : '文件：' + row.title) };
  }

  activities({ query = '', status = null, kind = null, limit = 120 } = {}) {
    if (!this.#stop.signal.aborted && this.#reconcileActivities()) this.notifyChanged();
    const needle = searchable(excerpt(typeof query === 'string' ? query : '', 200));
    const count = Number.isInteger(limit) ? Math.max(1, Math.min(limit, 120)) : 120;
    const rows = this.#db.prepare(`SELECT id,title,summary,status,kind,runId,sourceSessionId,sourceMessageId,updatedAt
      FROM workspace_activities WHERE (? IS NULL OR status=?) AND (? IS NULL OR kind=?)
      ORDER BY updatedAt DESC,rowid DESC`).iterate(status, status, kind, kind);
    const result = [];
    for (const row of rows) {
      if (needle && !searchable(row.title + ' ' + (row.summary || '')).includes(needle)) continue;
      result.push({ ...row });
      if (result.length === count) break;
    }
    return result;
  }

  getActivity({ id }) {
    const row = this.#db.prepare(`SELECT id,title,summary,status,kind,runId,sourceSessionId,sourceMessageId,updatedAt
      FROM workspace_activities WHERE id=?`).get(id);
    return row ? { ...row } : null;
  }

  #reconcileActivities() {
    if (typeof this.#controller.getActivityState !== 'function') return false;
    const stale = this.#db.prepare(`SELECT id, kind, status, runId, sourceSessionId, sourceMessageId
      FROM workspace_activities WHERE id>? AND status IN ('waiting','running','queued')
        AND kind IN ('approval','tool','task','goal-run','text') AND runId IS NOT NULL
      ORDER BY id LIMIT 128`).all(this.#repairCursor);
    this.#repairCursor = stale.length === 128 ? stale.at(-1).id : '';
    if (stale.length === 0) return false;
    return this.#transaction(() => {
      const update = this.#db.prepare('UPDATE workspace_activities SET status=?, updatedAt=? WHERE id=? AND status=?');
      let changed = false;
      for (const entry of stale) {
        const { terminal, latest } = this.#controller.getActivityState(entry);
        let next = latest;
        if ((!next || pendingStatuses.has(next)) && terminalStatuses.has(terminal)) {
          next = (entry.kind === 'approval' || entry.kind === 'tool') && terminal === 'completed' ? 'failed' : terminal;
        }
        if (next === 'queued' && entry.status === 'running') continue;
        if (next && next !== entry.status) changed = update.run(next, this.#now(), entry.id, entry.status).changes > 0 || changed;
      }
      return changed;
    });
  }

  goals() {
    return this.#db.prepare(`SELECT *, condition AS summary FROM workspace_goals
      ORDER BY updatedAt DESC,rowid DESC LIMIT 200`).all().map(row => ({ ...row,
      systemOwned: Boolean(row.systemOwned), steps: JSON.parse(row.steps_json || '[]') }));
  }

  home() {
    const mainId = this.mainId();
    const activities = this.activities();
    this.#batchIdeas();
    const goals = this.goals();
    const ideas = this.ideas().slice(0, 30);
    activities.unshift(...goals.filter(goal => goal.status === 'active' && goal.dueAt).map(goal => ({
      id: goal.id, title: goal.title, summary: goal.condition, status: 'scheduled', kind: 'goal',
      sourceSessionId: goal.sourceSessionId, sourceMessageId: goal.sourceMessageId, dueAt: goal.dueAt, updatedAt: goal.updatedAt,
    })));
    return {
      mainId, revision: Number(this.#setting('revision') || 0), history: this.history(), activities, goals, ideas, resources: this.resources(),
      prefs: { cadence: this.#setting('cadence') || 'daily' },
      sides: this.sides(mainId),
    };
  }

  #finishRun(run, status, resultRunId = null) {
    const now = this.#now();
    this.#transaction(() => {
      this.#db.prepare("UPDATE workspace_goal_runs SET status=?, finishedAt=?, resultRunId=? WHERE id=? AND status='running'")
        .run(status, now, resultRunId, run.id);
      this.#db.prepare(`UPDATE workspace_goals SET status=CASE
        WHEN status!='running' THEN status WHEN dueAt IS NOT NULL THEN 'active'
        WHEN ?!='completed' THEN 'failed'
        WHEN EXISTS (SELECT 1 FROM json_each(steps_json) WHERE json_extract(value, '$.status')!='completed') THEN 'active'
        ELSE 'completed' END, updatedAt=? WHERE id=? AND lastRunId=?`)
        .run(status, now, run.goalId, run.id);
      this.#db.prepare(`UPDATE workspace_activities SET status=?, updatedAt=? WHERE id=?`)
        .run(status, now, 'goal:' + run.id);
    });
  }

  #claim() {
    return this.#transaction(() => {
      if (this.#db.prepare("SELECT 1 FROM workspace_goal_runs WHERE status='running'").get()) return null;
      const now = this.#now();
      const goal = this.#db.prepare(`SELECT * FROM workspace_goals WHERE status='active' AND dueAt <= ?
        ORDER BY dueAt,rowid LIMIT 1`).get(now);
      if (!goal) return null;
      const id = randomUUID();
      const origin = this.#setting('goal-origin:' + goal.id) || goal.dueAt;
      this.#db.prepare('INSERT INTO workspace_goal_runs VALUES (?, ?, ?, NULL, ?, ?, ?, NULL)')
        .run(id, goal.id, now, 'running', process.pid, goal.dueAt);
      this.#db.prepare("UPDATE workspace_goals SET status='running',lastRunId=?,dueAt=?,updatedAt=? WHERE id=?")
        .run(id, nextDue(origin, this.#clock(), repeatPeriods[goal.repeat]), now, goal.id);
      const sessionId = goal.sourceSessionId || this.#setting('main');
      this.#db.prepare(`INSERT INTO workspace_activities
        (id,title,summary,status,kind,sourceSessionId,sourceMessageId,updatedAt) VALUES (?,?,?,?,'goal',?,?,?)`)
        .run('goal:' + id, goal.title, goal.condition, 'running', sessionId, goal.sourceMessageId, now);
      return { id, goalId: goal.id, goal, sessionId };
    });
  }

  async #runDueGoals() {
    const active = this.#db.prepare("SELECT id,goalId,ownerPid FROM workspace_goal_runs WHERE status='running'").get();
    if (active && !ownerAlive(active.ownerPid)) this.#finishRun(active, 'failed');
    if (this.#reconcileActivities()) this.notifyChanged();
    this.#batchIdeas();
    const observedVersion = this.#db.prepare('PRAGMA data_version').get().data_version;
    if (observedVersion !== this.#dataVersion) {
      this.#dataVersion = observedVersion;
      this.notifyChanged();
    }
    this.mainId();
    let count = 0;
    while (!this.#stop.signal.aborted && count < 20) {
      if (typeof this.#controller.canDispatchGoal === 'function' && !this.#controller.canDispatchGoal()) break;
      const run = this.#claim();
      if (!run) break;
      this.notifyChanged();
      const timeout = new AbortController();
      const signal = AbortSignal.any([this.#stop.signal, timeout.signal]);
      let resolveAbort;
      const abortResult = new Promise(resolve => { resolveAbort = resolve; });
      signal.addEventListener('abort', () => resolveAbort({
        status: timeout.signal.aborted ? 'timed_out' : 'stopped',
      }), { once: true });
      const timer = setTimeout(() => timeout.abort(), this.#goalRunTimeoutMs);
      try {
        const dispatched = this.#controller.dispatchGoal(run.sessionId, run.goal.condition, {
          title: run.goal.title,
          source: { type: 'schedule', id: run.goalId, reason: '执行工作区目标' },
          dispatchId: run.id,
          signal,
        });
        const outcome = await Promise.race([dispatched.then(result => ({ result })), abortResult]);
        this.#finishRun(run, outcome.status ?? (outcome.result?.status === 'completed' ? 'completed' :
          outcome.result?.status === 'stopped' ? 'stopped' : 'failed'),
          outcome.result?.runId || null);
      } catch {
        this.#finishRun(run, this.#stop.signal.aborted ? 'stopped' : timeout.signal.aborted ? 'timed_out' : 'failed');
      } finally {
        clearTimeout(timer);
      }
      this.notifyChanged();
      count++;
    }
    return count;
  }

  tick() {
    if (this.#closed || this.#stop.signal.aborted) return Promise.resolve(0);
    this.#tick ??= this.#runDueGoals().finally(() => { this.#tick = undefined; });
    return this.#tick;
  }

  stopScheduling() { this.#stop.abort(); }

  close() {
    if (this.#closing) return this.#closing;
    this.#closed = true;
    this.#controller.off('event', this.#onEvent);
    this.stopScheduling();
    this.#closing = (this.#tick || Promise.resolve()).finally(() => this.#db.close());
    return this.#closing;
  }
}
