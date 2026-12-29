import { accountModelId } from './sca-account.mjs';
import { modelPolicy } from './model-policy.mjs';
import { browserToolNames } from './ming-browser.mjs';
import { EventEmitter, once } from 'node:events';
import { spawn } from 'node:child_process';
import { randomUUID } from 'node:crypto';
import { closeSync, lstatSync, openSync } from 'node:fs';
import { join } from 'node:path';
import { createInterface } from 'node:readline';
import { DatabaseSync } from 'node:sqlite';
import { fileURLToPath } from 'node:url';
import { appApprovalSummary, openAppEditor, readApp } from './apps.mjs';
import { permissionDecision } from './permissions.mjs';
import { desktopDirectory, desktopId } from './state.mjs';
import { isPrivateFile } from './private-path.mjs';
import { TaskStore } from './tasks.mjs';
import { desktopFailureMessage } from './desktop-errors.mjs';
import { papyrusToolNames } from './papyrus.mjs';
import { officeTools } from './office-export.mjs';
import { ChatFiles, chatFileCount, normalizeChatFile } from './chat-files.mjs';

const launcher = fileURLToPath(new URL('../bin/pi', import.meta.url));
const windowsLauncher = fileURLToPath(new URL('../bin/launch.mjs', import.meta.url));
const terminalStatuses = ['completed', 'failed', 'stopped'];
const tools = new Set(['computer_use', 'create_app', 'delete_app', 'delegate_task', 'edit_app', 'get_task_status', 'list_apps', 'list_tasks',
  'preview_app', 'propose_goal', 'read', 'react_to_message', 'rerun_task', 'search_web']);
for (const name of [...Object.values(officeTools), ...papyrusToolNames, ...browserToolNames]) tools.add(name);
const toolCallPattern = /^[a-zA-Z0-9_.|:-]{1,512}$/;

function agentFields(agentId, agentDepth, parentAgentId) {
  const fields = {};
  if (typeof agentId === 'string' && desktopId.test(agentId)) fields.agentId = agentId;
  if (Number.isSafeInteger(agentDepth) && agentDepth >= 0) fields.agentDepth = agentDepth;
  if (typeof parentAgentId === 'string' && desktopId.test(parentAgentId)) fields.parentAgentId = parentAgentId;
  return fields;
}

export class DesktopController extends EventEmitter {
  #db;
  #active;
  #isClosing = false;
  #closing;
  #contextProvider = async () => '';
  #reactionHandler;
  #goalProposalHandler;
  #createComputer;
  #account;
  #retry;
  files = new ChatFiles();

  constructor({createComputer, account} = {}) {
    super();
    this.#account = account;
    this.#createComputer = createComputer;
    const path = join(desktopDirectory('desktop'), 'events.sqlite3');
    try { closeSync(openSync(path, 'wx', 0o600)); }
    catch (error) { if (error.code !== 'EEXIST') throw error; }
    const info = lstatSync(path);
    if (!isPrivateFile(info)) {
      throw new Error('Desktop history must be private.');
    }
    this.#db = new DatabaseSync(path);
    this.#db.exec(`PRAGMA busy_timeout=5000; PRAGMA journal_mode=WAL; PRAGMA foreign_keys=ON;
      CREATE TABLE IF NOT EXISTS sessions (
        id TEXT PRIMARY KEY, title TEXT NOT NULL, updatedAt TEXT NOT NULL,
        seq INTEGER NOT NULL DEFAULT 0
      );
      CREATE TABLE IF NOT EXISTS active_run (
        slot INTEGER PRIMARY KEY CHECK(slot=1), session_id TEXT NOT NULL REFERENCES sessions(id),
        run_id TEXT NOT NULL, owner_pid INTEGER NOT NULL
      );
      CREATE TABLE IF NOT EXISTS events (
        session_id TEXT NOT NULL REFERENCES sessions(id), seq INTEGER NOT NULL,
        payload TEXT NOT NULL, PRIMARY KEY(session_id, seq)
      );
      CREATE INDEX IF NOT EXISTS events_by_run ON events(session_id, json_extract(payload, '$.runId'), seq DESC);
      CREATE TABLE IF NOT EXISTS tool_details (
        session_id TEXT NOT NULL REFERENCES sessions(id), run_id TEXT NOT NULL,
        call_id TEXT NOT NULL, result TEXT NOT NULL, PRIMARY KEY(session_id, run_id, call_id)
      );
      CREATE TABLE IF NOT EXISTS desktop_runs (
        id TEXT PRIMARY KEY, session_id TEXT NOT NULL REFERENCES sessions(id),
        kind TEXT NOT NULL, text TEXT NOT NULL, title TEXT NOT NULL, source TEXT,
        dispatch_id TEXT UNIQUE, message_id TEXT, status TEXT NOT NULL, queued INTEGER NOT NULL DEFAULT 0,
        reply_to_target TEXT
      );
      CREATE INDEX IF NOT EXISTS desktop_runs_status ON desktop_runs(status);
      CREATE TABLE IF NOT EXISTS notes (
        session_id TEXT NOT NULL REFERENCES sessions(id), source_session TEXT NOT NULL, source_message TEXT NOT NULL,
        seq INTEGER NOT NULL, PRIMARY KEY(session_id, source_session, source_message)
      );`);
    this.#db.exec("CREATE TABLE IF NOT EXISTS session_models (session_id TEXT PRIMARY KEY REFERENCES sessions(id), model_id TEXT NOT NULL)");
    for (const table of ['session_models', 'desktop_runs']) {
      if (!this.#db.prepare(`PRAGMA table_info(${table})`).all().some(column => column.name === 'model_policy')) {
        this.#db.exec(`ALTER TABLE ${table} ADD COLUMN model_policy TEXT`);
      }
    }
    if (!this.#db.prepare('PRAGMA table_info(desktop_runs)').all().some(column => column.name === 'model_id')) {
      this.#db.exec("ALTER TABLE desktop_runs ADD COLUMN model_id TEXT NOT NULL DEFAULT 'auto'");
    }
    if (!this.#db.prepare('PRAGMA table_info(desktop_runs)').all().some(column => column.name === 'reply_to_target')) {
      this.#db.exec('ALTER TABLE desktop_runs ADD COLUMN reply_to_target TEXT');
    }
    if (!this.#db.prepare('PRAGMA table_info(desktop_runs)').all().some(column => column.name === 'attachments')) {
      this.#db.exec("ALTER TABLE desktop_runs ADD COLUMN attachments TEXT NOT NULL DEFAULT '[]'");
    }
    this.#transaction(() => this.#recover());
    queueMicrotask(() => this.#drain());
  }

  #recover() {
    const active = this.#db.prepare('SELECT session_id, run_id, owner_pid FROM active_run').get();
    if (!active) return;
    try { process.kill(active.owner_pid, 0); }
    catch (error) {
      if (error.code !== 'ESRCH') throw error;
      const run = this.#db.prepare("UPDATE desktop_runs SET status='failed' WHERE id=? RETURNING *").get(active.run_id);
      const tasks = new Map();
      const events = this.#db.prepare(`SELECT payload FROM events WHERE session_id=? AND
        json_extract(payload, '$.runId')=? AND json_extract(payload, '$.taskGroup')='child' ORDER BY seq`)
        .all(active.session_id, active.run_id);
      for (const {payload} of events) {
        const {seq, sessionId, runId, ...task} = JSON.parse(payload);
        if (task.status === 'running') tasks.set(task.taskId, task);
        else tasks.delete(task.taskId);
      }
      for (const task of tasks.values()) {
        this.#insert(active.session_id, active.run_id, {...task,
          parentTaskId: task.parentTaskId ?? active.run_id, status: 'failed'});
      }
      if (run && (run.kind === 'goal' || run.queued)) this.#insert(active.session_id, active.run_id, this.#taskEvent(run, 'failed'));
      this.#insert(active.session_id, active.run_id, {kind: 'end', status: 'failed', detail: '上次运行意外结束。'});
      this.#db.exec('DELETE FROM active_run');
    }
  }

  setContextProvider(provider) {
    if (typeof provider !== 'function') throw new TypeError('Expected a context provider.');
    this.#contextProvider = provider;
  }

  setReactionHandler(handler) {
    if (typeof handler !== 'function') throw new TypeError('Expected a reaction handler.');
    this.#reactionHandler = handler;
  }

  setGoalProposalHandler(handler) {
    if (typeof handler !== 'function') throw new TypeError('Expected a goal proposal handler.');
    this.#goalProposalHandler = handler;
  }

  canDispatchGoal() {
    if (this.#isClosing) return false;
    return !this.#db.prepare("SELECT 1 FROM active_run UNION ALL SELECT 1 FROM desktop_runs WHERE status='queued' LIMIT 1").get();
  }

  getMessage(sessionId, id) {
    this.#session(sessionId);
    const seq = typeof id === 'number' ? id : typeof id === 'string' && id.startsWith(`${sessionId}:`) ? Number(id.slice(sessionId.length + 1)) : NaN;
    if (!Number.isSafeInteger(seq) || seq < 1 || (typeof id === 'string' && id !== `${sessionId}:${seq}`)) return null;
    const previousRow = this.#db.prepare('SELECT payload FROM events WHERE session_id=? AND seq=?').get(sessionId, seq - 1);
    const previous = previousRow && JSON.parse(previousRow.payload);
    const rows = this.#db.prepare('SELECT payload FROM events WHERE session_id=? AND seq>=? ORDER BY seq').iterate(sessionId, seq);
    let first;
    let text = '';
    for (const {payload} of rows) {
      const event = JSON.parse(payload);
      if (!first) {
        if (event.seq !== seq || !['user', 'text'].includes(event.kind) ||
            event.kind === 'text' && previous?.kind === 'text' && previous.runId === event.runId) return null;
        first = event;
      } else if (first.kind !== 'text' || event.kind !== 'text' || event.runId !== first.runId) break;
      text += event.text;
    }
    return first ? {role: first.kind === 'user' ? 'user' : 'assistant', text, runId: first.runId, seq} : null;
  }

  appendNote(sessionId, text, source) {
    this.#session(sessionId);
    this.#validateText(text);
    const linked = source && typeof source === 'object';
    if (linked) {
      const original = this.getMessage(source.sessionId, source.messageId);
      if (!original || source.sessionId === sessionId) throw new Error('无法定位此结论的来源消息。');
      source = {sessionId: source.sessionId, messageId: `${source.sessionId}:${original.seq}`};
    } else source = typeof source === 'string' ? source.slice(0, 300) : undefined;
    let inserted = false;
    const event = this.#transaction(() => {
      if (linked) {
        const existing = this.#db.prepare(`SELECT payload FROM notes JOIN events USING(session_id, seq)
          WHERE session_id=? AND source_session=? AND source_message=?`).get(sessionId, source.sessionId, source.messageId);
        if (existing) return JSON.parse(existing.payload);
      }
      inserted = true;
      const note = this.#insert(sessionId, randomUUID(), {kind: 'note', text, ...(source ? {source} : {})});
      if (linked) this.#db.prepare('INSERT INTO notes VALUES (?, ?, ?, ?)').run(sessionId, source.sessionId, source.messageId, note.seq);
      return note;
    });
    if (inserted) this.#publish(event);
    return event;
  }

  getRecentNotes(sessionId) {
    this.#session(sessionId);
    return this.#db.prepare(`SELECT payload FROM notes JOIN events USING(session_id, seq)
      WHERE session_id=? ORDER BY seq DESC LIMIT 24`).all(sessionId)
      .map(({payload}) => JSON.parse(payload));
  }

  getActivityState({ sourceSessionId, sourceMessageId, runId, kind }) {
    this.#ensureOpen();
    const session = sourceSessionId;
    if (typeof session !== 'string' || typeof runId !== 'string' || !desktopId.test(session) || !desktopId.test(runId)) return {};
    const terminal = this.#db.prepare(`SELECT json_extract(payload, '$.status') AS status FROM events
      WHERE session_id=? AND json_extract(payload, '$.runId')=? AND json_extract(payload, '$.kind')='end'
      ORDER BY seq DESC LIMIT 1`).get(session, runId)?.status ??
      this.#db.prepare('SELECT status FROM desktop_runs WHERE id=? AND session_id=?').get(runId, session)?.status;
    const eventKind = kind === 'goal-run' ? 'task' : kind;
    if (!['approval', 'task', 'tool'].includes(eventKind)) return { terminal };
    const seq = Number(sourceMessageId?.slice(session.length + 1));
    if (!Number.isSafeInteger(seq) || sourceMessageId !== `${session}:${seq}`) return { terminal };
    const source = this.#db.prepare('SELECT payload FROM events WHERE session_id=? AND seq=?').get(session, seq);
    if (!source) return { terminal };
    const { taskId, toolCallId } = JSON.parse(source.payload);
    const selector = eventKind === 'task' ? '$.taskId' : '$.toolCallId';
    const key = eventKind === 'task' ? taskId : toolCallId;
    if (!key) return { terminal };
    const latest = this.#db.prepare(`SELECT json_extract(payload, '$.status') AS status FROM events
      WHERE session_id=? AND json_extract(payload, '$.runId')=? AND json_extract(payload, '$.kind')=?
        AND json_extract(payload, ?)=? ORDER BY seq DESC LIMIT 1`).get(session, runId, eventKind, selector, key);
    return { terminal, latest: latest?.status };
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

  #insert(sessionId, runId, payload) {
    const {seq} = this.#db.prepare(`UPDATE sessions SET seq=seq+1, updatedAt=? WHERE id=? RETURNING seq`)
      .get(new Date().toISOString(), sessionId);
    const event = {sessionId, runId, seq, ...payload};
    if (['user', 'text', 'note'].includes(event.kind)) event.messageId = `${sessionId}:${seq}`;
    this.#db.prepare('INSERT INTO events VALUES (?, ?, ?)').run(sessionId, seq, JSON.stringify(event));
    return event;
  }

  #record(run, event, result) {
    const saved = this.#transaction(() => {
      if (typeof result === 'string') this.#db.prepare('INSERT OR REPLACE INTO tool_details VALUES (?, ?, ?, ?)')
        .run(run.sessionId, run.id, event.toolCallId, result);
      return this.#insert(run.sessionId, run.id, event);
    });
    this.#publish(saved);
  }

  #session(id) {
    this.#ensureOpen();
    const session = typeof id === 'string' && desktopId.test(id) &&
      this.#db.prepare('SELECT id, title, updatedAt FROM sessions WHERE id=?').get(id);
    if (!session) throw new Error('未找到此会话。');
    return session;
  }

  #ensureOpen() {
    if (this.#isClosing) throw new Error('Ming 助手已关闭。');
  }

  listSessions() {
    this.#ensureOpen();
    return this.#db.prepare('SELECT id, title, updatedAt FROM sessions ORDER BY updatedAt DESC, rowid DESC').all()
      .map((row) => ({...row}));
  }

  createSession({title = '新会话', id = randomUUID()} = {}) {
    this.#ensureOpen();
    if (!desktopId.test(id)) throw new Error('会话标识无效。');
    const session = {id, title: this.#title(title), updatedAt: new Date().toISOString()};
    this.#db.prepare('INSERT INTO sessions (id, title, updatedAt) VALUES (?, ?, ?)')
      .run(session.id, session.title, session.updatedAt);
    return session;
  }

  openSession(sessionId) {
    this.#session(sessionId);
    return this.#transaction(() => {
      const active = this.#db.prepare('SELECT run_id FROM active_run WHERE session_id=?').get(sessionId);
      const rows = this.#db.prepare('SELECT payload FROM events WHERE session_id=? ORDER BY seq').iterate(sessionId);
      const events = Array.from(rows, ({payload}) => {
        const event = JSON.parse(payload);
        if (['user', 'text', 'note'].includes(event.kind)) event.messageId ??= `${sessionId}:${event.seq}`;
        return event;
      });
      const queuedRunIds = this.#db.prepare("SELECT id FROM desktop_runs WHERE session_id=? AND status='queued' ORDER BY rowid")
        .all(sessionId).map(({id}) => id);
      return {sessionId, events, activeRunId: active?.run_id ?? null, ...(queuedRunIds.length ? {queuedRunIds} : {})};
    });
  }

  getEventsAfter(sessionId, {after = 0, limit = 120} = {}) {
    this.#session(sessionId);
    if (!Number.isSafeInteger(after) || after < 0 || !Number.isInteger(limit) || limit < 1 || limit > 200) {
      throw new Error('会话历史范围无效。');
    }
    return this.#db.prepare('SELECT payload FROM events WHERE session_id=? AND seq>? ORDER BY seq LIMIT ?')
      .all(sessionId, after, limit).map(({payload}) => JSON.parse(payload));
  }

  getDetail(sessionId, runId, toolCallId) {
    this.#session(sessionId);
    if (typeof runId !== 'string' || !desktopId.test(runId) ||
        typeof toolCallId !== 'string' || !toolCallPattern.test(toolCallId)) throw new Error('无效的工具记录。');
    return this.#db.prepare('SELECT result FROM tool_details WHERE session_id=? AND run_id=? AND call_id=?')
      .get(sessionId, runId, toolCallId)?.result ?? '';
  }

  getRunReply(sessionId, runId, {maxBytes = 12_000} = {}) {
    this.#session(sessionId);
    if (!desktopId.test(runId) || !Number.isSafeInteger(maxBytes) || maxBytes < 1 || maxBytes > 65_536) {
      throw new Error('无效的回复记录。');
    }
    const run = this.#db.prepare('SELECT status FROM desktop_runs WHERE session_id=? AND id=?').get(sessionId, runId);
    if (!terminalStatuses.includes(run?.status)) return null;
    const rows = this.#db.prepare(`SELECT payload FROM events WHERE session_id=?
      AND json_extract(payload, '$.runId')=? AND json_extract(payload, '$.kind')='text' ORDER BY seq`).iterate(sessionId, runId);
    let text = '';
    let bytes = 0;
    for (const {payload} of rows) {
      const delta = JSON.parse(payload).text;
      const buffer = Buffer.from(delta, 'utf8');
      if (bytes + buffer.length > maxBytes) {
        let end = maxBytes - bytes;
        while (end > 0 && (buffer[end] & 0xc0) === 0x80) end--;
        text += buffer.subarray(0, end).toString('utf8') + '\n\n回复较长，全文可在铭荼中查看。';
        break;
      }
      text += delta;
      bytes += buffer.length;
    }
    return {status: run.status, text};
  }

  #title(value) {
    if (typeof value !== 'string' || !value.trim()) throw new Error('标题不能为空。');
    return [...value.trim().split(/\r?\n/, 1)[0]].slice(0, 64).join('');
  }

  #validateText(text) {
    if (typeof text !== 'string' || !text.trim() || Buffer.byteLength(text) > 65_536) throw new Error('请输入有效的消息。');
  }

  #enqueue(sessionId, kind, text, {title, source, dispatchId, modelId, policy, replyToTarget, attachments = []} = {}) {
    const session = this.#session(sessionId);
    const replyTarget = replyToTarget ? JSON.stringify(replyToTarget) : null;
    const attachmentJson = JSON.stringify(attachments);
    const selection = policy !== undefined || modelId !== undefined
      ? modelPolicy(policy, modelId) : this.getModelPolicy(sessionId);
    const policyJson = JSON.stringify(selection);
    const events = [];
    const row = this.#transaction(() => {
      if (dispatchId) {
        const existing = this.#db.prepare('SELECT * FROM desktop_runs WHERE dispatch_id=?').get(dispatchId);
        if (existing) {
          if (existing.session_id !== sessionId) throw new Error('任务标识已用于其他会话。');
          if (existing.kind !== kind || existing.text !== text || existing.reply_to_target !== replyTarget || existing.attachments !== attachmentJson ||
              modelId !== undefined && existing.model_id !== modelId ||
              policy !== undefined && existing.model_policy !== policyJson) {
            throw new Error('任务标识已用于不同内容。');
          }
          return existing;
        }
      }
      const active = Boolean(this.#db.prepare('SELECT 1 FROM active_run').get());
      const id = randomUUID();
      let messageId = null;
      if (kind === 'prompt') {
        if (session.title === '新会话') this.#db.prepare('UPDATE sessions SET title=? WHERE id=?').run(this.#title(text), sessionId);
        const visibleText = replyToTarget
          ? `引用资讯（${replyToTarget.unitId}）\n${replyToTarget.text.trim()}\n\n${text}` : text;
        const user = this.#insert(sessionId, id, {kind: 'user', text: visibleText,
          ...(replyToTarget ? {replyToTarget} : {}),
          ...(attachments.length ? {attachments} : {}),
          ...(dispatchId ? {clientMsgId: dispatchId.split(':').at(-1)} : {}), ...(active ? {status: 'queued'} : {})});
        messageId = user.messageId;
        events.push(user);
      }
      const run = {id, session_id: sessionId, kind, text, title: title ?? '', source: source ? JSON.stringify(source) : null,
        dispatch_id: dispatchId ?? null, message_id: messageId, status: 'queued', queued: Number(active), reply_to_target: replyTarget};
      this.#db.prepare('INSERT INTO desktop_runs (id,session_id,kind,text,title,source,dispatch_id,message_id,status,queued,model_id,reply_to_target,attachments,model_policy) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)').run(
        run.id, run.session_id, run.kind, run.text, run.title, run.source, run.dispatch_id, run.message_id, run.status, run.queued,
        selection.main.model, run.reply_to_target, attachmentJson, policyJson);
      if (kind === 'goal' || active) events.push(this.#insert(sessionId, id, this.#taskEvent(run, 'queued')));
      return run;
    });
    for (const event of events) this.#publish(event);
    this.#drain();
    return row;
  }

  #taskEvent(run, status) {
    return {kind: 'task', taskGroup: run.kind === 'goal' ? 'goal' : 'queue', taskId: run.id,
      title: run.title || '排队消息', status, ...(run.source ? {source: JSON.parse(run.source)} : {})};
  }

  #drain() {
    if (this.#isClosing || this.#active) return;
    clearTimeout(this.#retry);
    const row = this.#transaction(() => {
      this.#recover();
      if (this.#db.prepare('SELECT 1 FROM active_run').get()) return null;
      const next = this.#db.prepare("SELECT * FROM desktop_runs WHERE status='queued' ORDER BY rowid LIMIT 1").get();
      if (!next) return undefined;
      this.#db.prepare('INSERT INTO active_run VALUES (1, ?, ?, ?)').run(next.session_id, next.id, process.pid);
      this.#db.prepare("UPDATE desktop_runs SET status='running' WHERE id=?").run(next.id);
      return next;
    });
    if (row === null) {
      this.#retry = setTimeout(() => this.#drain(), 500);
      this.#retry.unref();
      return;
    }
    if (!row) return;
    const run = {...row, sessionId: row.session_id, abort: new AbortController(), children: new Map()};
    this.#active = run;
    run.done = Promise.resolve().then(() => {
      if (row.kind === 'goal' || row.queued) this.#record(run, this.#taskEvent(row, 'running'));
      return row.kind === 'open' ? this.#openApp(run, row.text) : this.#runPi(run, row.text);
    });
  }

  #publish(event) {
    // The event is already committed. An unavailable integration must not interrupt
    // delivery to the chat window or prevent the next queued run from starting.
    const report = () => console.warn('铭荼事件订阅处理失败', event.kind, event.seq);
    for (const listener of this.rawListeners('event')) {
      try {
        const result = listener.call(this, event);
        if (result?.then) Promise.resolve(result).catch(report);
      } catch { report(); }
    }
  }

  #finish(run, status, detail) {
    const events = this.#transaction(() => {
      this.#db.prepare('DELETE FROM active_run WHERE run_id=?').run(run.id);
      this.#db.prepare('UPDATE desktop_runs SET status=? WHERE id=?').run(status, run.id);
      const pending = [];
      if (run.kind === 'goal' || run.queued) pending.push(this.#insert(run.sessionId, run.id, this.#taskEvent(run, status)));
      pending.push(this.#insert(run.sessionId, run.id, {kind: 'end', status, ...(detail ? {detail} : {})}));
      return pending;
    });
    if (this.#active?.id === run.id) this.#active = undefined;
    for (const event of events) this.#publish(event);
    queueMicrotask(() => this.#drain());
  }

  getModelPolicy(sessionId) {
    this.#session(sessionId);
    const row = this.#db.prepare('SELECT * FROM session_models WHERE session_id=?').get(sessionId);
    // Older clients stored the free account's automatic route as an explicit model.
    if (row?.model_policy) return modelPolicy(JSON.parse(row.model_policy));
    return modelPolicy(undefined, row?.model_id === 'free' ? 'auto' : row?.model_id);
  }

  setModelPolicy(sessionId, value) {
    this.#session(sessionId);
    const policy = modelPolicy(value);
    this.#db.prepare(`INSERT INTO session_models(session_id, model_id, model_policy) VALUES(?,?,?)
      ON CONFLICT(session_id) DO UPDATE SET model_id=excluded.model_id, model_policy=excluded.model_policy`)
      .run(sessionId, policy.main.model, JSON.stringify(policy));
    return {modelId: policy.main.model, policy};
  }

  getSessionModel(sessionId) {
    return this.getModelPolicy(sessionId).main.model;
  }

  #validateModel(modelId) {
    if (typeof modelId !== 'string' || !modelId.trim() || modelId.length > 256 || /[\x00-\x1f\x7f]/u.test(modelId)) {
      throw new Error('模型标识无效。');
    }
  }

  setSessionModel(sessionId, modelId) {
    this.#session(sessionId);
    this.#validateModel(modelId);
    const policy = this.getModelPolicy(sessionId);
    policy.main.model = modelId;
    this.setModelPolicy(sessionId, policy);
    return { modelId };
  }

  send(sessionId, text, {dispatchId, modelId, policy, replyToTarget, attachments = []} = {}) {
    this.#validateText(text);
    if (dispatchId !== undefined && (typeof dispatchId !== 'string' || !dispatchId || dispatchId.length > 300)) throw new Error('任务标识无效。');
    if (modelId !== undefined) this.#validateModel(modelId);
    if (replyToTarget !== undefined) {
      if (!replyToTarget || replyToTarget.type !== 'feed_unit' || typeof replyToTarget.unitId !== 'string' ||
          !/^[A-Za-z0-9_-]{1,160}$/u.test(replyToTarget.unitId) || typeof replyToTarget.text !== 'string' ||
          !replyToTarget.text.trim() || replyToTarget.text.length > 1000) throw new Error('资讯引用无效。');
      const envelope = `MING_USER_MESSAGE_V1\n${JSON.stringify({text, reply_to_target: replyToTarget})}`;
      if (Buffer.byteLength(envelope) > 65_536) throw new Error('资讯引用或消息内容过长。');
    }
    if (!Array.isArray(attachments) || attachments.length > chatFileCount ||
        new Set(attachments.map(file => file?.id)).size !== attachments.length) throw new Error('附件列表无效。');
    const run = this.#enqueue(sessionId, 'prompt', text, {title: this.#title(text), dispatchId, modelId, policy, replyToTarget,
      attachments: attachments.map(normalizeChatFile)});
    return {runId: run.id};
  }

  async dispatchGoal(sessionId, prompt, {title, source, dispatchId, signal} = {}) {
    this.#validateText(prompt);
    signal?.throwIfAborted();
    const kind = typeof source === 'object' && source ? source.type ?? source.kind : source;
    if (dispatchId != null && (typeof dispatchId !== 'string' || dispatchId.length > 300 || !dispatchId)) throw new Error('任务标识无效。');
    const normalize = (value) => typeof value === 'string' ? value.slice(0, 300) : undefined;
    const safeSource = {type: ['manual', 'schedule', 'event', 'resume'].includes(kind) ? kind : 'manual',
      id: normalize(source?.id ?? source?.goalId), reason: normalize(source?.reason)};
    const {id} = this.#enqueue(sessionId, 'goal', prompt, {title: this.#title(title ?? prompt), source: safeSource, dispatchId});
    const onAbort = () => { if (!this.#isClosing) this.stop(sessionId, id); };
    signal?.addEventListener('abort', onAbort, {once: true});
    try {
      if (signal?.aborted) onAbort();
      while (!this.#isClosing) {
        const row = this.#db.prepare('SELECT status FROM desktop_runs WHERE id=?').get(id);
        if (terminalStatuses.includes(row.status)) return {runId: id, status: row.status};
        await new Promise((resolve) => setTimeout(resolve, 100));
      }
      // Let a headless scheduler exit cleanly and resume the same durable occurrence next launch.
      return {runId: id, status: 'queued'};
    } finally {
      signal?.removeEventListener('abort', onAbort);
    }
  }

  async #runPi(run, text) {
    const signal = run.abort.signal;
    let state;
    let provider;
    let killTimer;
    let computer;
    try {
      signal.throwIfAborted();
      if (/^\s*!/.test(text)) {
        this.#record(run, {kind: 'text', text: '我无法执行命令。'});
        state = {status: 'completed'};
        return;
      }
      const {startScaProvider} = await import('./sca-provider.mjs');
      const goalId = run.kind === 'goal' && run.source ? JSON.parse(run.source).id : undefined;
      const context = await this.#contextProvider(run.sessionId, goalId);
      const attachments = await this.files.promptContext(run.sessionId, JSON.parse(run.attachments ?? '[]'));
      // Resolve once at execution time, including scheduled and relayed runs.
      // Keep the persisted Auto intent across plan changes and queue retries.
      const policy = modelPolicy(JSON.parse(run.model_policy ?? '{}'), run.model_id ?? 'auto');
      const account = await this.#account?.();
      if (account && Object.values(policy).some(row => row.model === 'auto')) {
        const automatic = accountModelId(account);
        for (const row of Object.values(policy)) if (row.model === 'auto') row.model = automatic;
      }
      // Keep every tool turn in this worker on the same local login revision.
      provider = await startScaProvider({revision: account?.revision});
      signal.throwIfAborted();
      const env = {...process.env, MING_AGENT_DESKTOP_SESSION: run.sessionId, MING_AGENT_DESKTOP_RUN: run.id,
        MING_SCA_SESSION_URL: provider.baseUrl, MING_SCA_SESSION_KEY: provider.apiKey,
        MING_SCA_POLICY: JSON.stringify(policy), MING_SCA_MODEL: policy.main.model};
      const interactive = this.#createComputer && run.kind === 'prompt' && !run.source && !run.dispatch_id && env.MING_AGENT_HOSTED !== '1';
      if (interactive) env.MING_COMPUTER_USE = '1';
      else delete env.MING_COMPUTER_USE;
      if (run.source) env.MING_AGENT_DESKTOP_SOURCE = run.source;
      else delete env.MING_AGENT_DESKTOP_SOURCE;
      for (const key of ['SILICONFLOW_API_KEY', 'MING_AGENT_MOBILE', 'MING_AGENT_MOBILE_TOKEN',
        'ELECTRON_RUN_AS_NODE', 'ELECTRON_DISABLE_SANDBOX']) delete env[key];
      const command = process.platform === 'win32' ? (process.env.MING_AGENT_BUNDLED_NODE || process.execPath) : launcher;
      const commandArgs = process.platform === 'win32' ? [windowsLauncher, '--desktop-worker'] : ['--desktop-worker'];
      const child = spawn(command, commandArgs, {cwd: desktopDirectory('workspace', run.sessionId), env,
        stdio: ['pipe', 'pipe', 'ignore']});
      child.stdin.on('error', () => {});
      const output = createInterface({input: child.stdout, crlfDelay: Infinity});
      const send = (message) => child.stdin.write(`${JSON.stringify(message)}\n`);
      const stop = () => {
        send({type: 'abort'});
        killTimer = setTimeout(() => child.kill('SIGKILL'), 5000);
        killTimer.unref();
      };
      signal.addEventListener('abort', stop, {once: true});
      let incoming = Promise.resolve();
      output.on('line', (line) => {
        try {
          const event = JSON.parse(line);
          if (event.kind === 'end') state ??= {status: event.status, detail: event.detail};
          else if (!state && !signal.aborted) {
            if (event.kind === 'reaction') {
              if (!run.message_id || event.messageId !== run.message_id) return;
              incoming = incoming.then(async () => {
                try { await this.#reactionHandler?.(run.sessionId, event); } catch { /* Invalid or stale target. */ }
              });
            } else if (event.kind === 'computer-request' && interactive && desktopId.test(event.requestId) &&
                typeof event.toolCallId === 'string' && toolCallPattern.test(event.toolCallId)) {
              incoming = incoming.then(async () => {
                if (signal.aborted || state) return;
                const reply = {type: 'computer-result', requestId: event.requestId};
                try {
                  computer ??= await this.#createComputer(signal);
                  const snapshot = await computer.execute(event.input, (status, detail) => {
                    this.#record(run, {kind: 'approval', toolName: 'computer_use', toolCallId: event.toolCallId, status, detail});
                  });
                  if (!signal.aborted) send({...reply, snapshot});
                } catch (error) {
                  if (!signal.aborted) send({...reply, error: String(error.message || '无法完成电脑操作。').slice(0, 240)});
                }
              });
            } else if (event.kind === 'goal-proposal-request') {
              incoming = incoming.then(() => this.#handleWorkerEvent(run, event, send));
            } else if (event.kind === 'file') {
              incoming = incoming.then(async () => {
                try {
                  const attachment = await this.files.importArtifact(run.sessionId, event.libraryPath);
                  this.#record(run, {kind: 'file', attachment});
                } catch {
                  this.#record(run, {kind: 'note', text: '生成的文件暂时无法在对话中打开，请查看资源库。'});
                }
              });
            } else this.#handleWorkerEvent(run, event, send);
          }
        } catch {
          child.kill('SIGKILL');
        }
      });
      try {
        send({type: 'prompt', text, ...(run.reply_to_target ? {replyToTarget: JSON.parse(run.reply_to_target)} : {}),
          context: typeof context === 'string' ? context.slice(0, 24_000) : '',
          attachments,
          messageId: run.message_id});
        const [code] = await once(child, 'close');
        computer?.close();
        await incoming;
        if (code !== 0 && !state) state = {status: 'failed', detail: '本地 Pi 启动失败，请检查安装文件后重试。'};
      } finally {
        output.close();
        signal.removeEventListener('abort', stop);
      }
    } catch (error) {
      state = {status: 'failed', detail: desktopFailureMessage(error)};
    } finally {
      clearTimeout(killTimer);
      computer?.close();
      try { await provider?.close(); } catch { /* The child has already exited. */ }
      const status = terminalStatuses.includes(state?.status) ? state.status : 'failed';
      for (const [id, task] of run.children) {
        this.#record(run, {...task, taskId: id, status: signal.aborted ? 'stopped' : 'failed'});
      }
      let detail = state?.detail ?? (status === 'failed' ? desktopFailureMessage() : undefined);
      if (status === 'failed' && run.savedProposal) {
        detail = `目标提案已保存，等待你确认。最后的回复未完成，请到「目标」查看，无需重复创建。${detail}`;
      }
      this.#finish(run, signal.aborted ? 'stopped' : status, signal.aborted ? undefined : detail);
    }
  }

  #handleWorkerEvent(run, event, send) {
    if (event.kind === 'goal-proposal-request' && typeof event.requestId === 'string' && desktopId.test(event.requestId)) {
      return Promise.resolve().then(async () => {
        try {
          if (!this.#goalProposalHandler || !run.message_id) throw new Error('无法保存目标提案。');
          const goal = await this.#goalProposalHandler({sessionId: run.sessionId, messageId: run.message_id,
            title: event.title, condition: event.condition, dueAt: event.dueAt, repeat: event.repeat, steps: event.steps});
          this.#record(run, {kind: 'goal-proposal', goalId: goal.id, title: goal.title, condition: goal.condition,
            dueAt: goal.dueAt, repeat: goal.repeat, steps: goal.steps, status: goal.status});
          run.savedProposal = {toolCallId: event.toolCallId, goalId: goal.id};
          send({type: 'goal-proposal-result', requestId: event.requestId,
            goal: {id: goal.id, title: goal.title, dueAt: goal.dueAt, repeat: goal.repeat,
              status: goal.status, message: '目标提案已保存，等待用户确认。'}});
        } catch (error) {
          send({type: 'goal-proposal-result', requestId: event.requestId,
            error: String(error?.message || '无法保存目标提案。').slice(0, 300)});
        }
      });
    }
    if (event.kind === 'text' && typeof event.text === 'string') {
      this.#record(run, {kind: 'text', text: event.text});
      return;
    }
    if (event.kind === 'task' && desktopId.test(event.taskId) && typeof event.title === 'string' &&
        ['running', ...terminalStatuses].includes(event.status)) {
      const parentAgentId = typeof event.parentAgentId === 'string' && desktopId.test(event.parentAgentId)
        ? event.parentAgentId : run.id;
      const parent = parentAgentId === run.id ? null : run.children.get(parentAgentId);
      const agentDepth = Number.isSafeInteger(event.agentDepth) ? event.agentDepth : (parent?.agentDepth ?? 0) + 1;
      if ((parentAgentId !== run.id && !parent) || agentDepth < 1 || agentDepth > 2 ||
          typeof event.parentToolCallId !== 'string' || !toolCallPattern.test(event.parentToolCallId)) return;
      const task = {kind: 'task', taskGroup: 'child', taskId: event.taskId, parentTaskId: parentAgentId,
        title: this.#title(event.title), status: event.status,
        agentId: typeof event.agentId === 'string' && desktopId.test(event.agentId) ? event.agentId : event.taskId,
        agentDepth, parentAgentId, parentToolCallId: event.parentToolCallId,
        purposeSummary: typeof event.purposeSummary === 'string' ? this.#title(event.purposeSummary) : this.#title(event.title)};
      if (event.status === 'running') run.children.set(event.taskId, task);
      else run.children.delete(event.taskId);
      this.#record(run, task);
      return;
    }
    const {kind, toolCallId, toolName, status, appId, result, detail, agentId, agentDepth, parentAgentId} = event;
    if (!tools.has(toolName) || typeof toolCallId !== 'string' || !toolCallPattern.test(toolCallId)) return;
    if (agentId && agentId !== run.id && !run.children.has(agentId)) return;
    if (kind === 'tool' && ['running', 'completed', 'failed'].includes(status)) {
      this.#record(run, {kind, toolCallId, toolName, status,
        ...(toolName === 'propose_goal' && status === 'completed' && run.savedProposal?.toolCallId === toolCallId &&
          {goalId: run.savedProposal.goalId}),
        ...agentFields(agentId ?? run.id, agentDepth ?? 0, parentAgentId ?? (agentId === run.id ? null : run.id))}, result);
    } else if (kind === 'approval' && ['waiting', 'allowed', 'denied', 'timeout'].includes(status)) {
      this.#record(run, {kind, toolCallId, toolName, status, ...(typeof detail === 'string' ? {detail: detail.slice(0, 120)} : {})});
    } else if (kind === 'artifact' && typeof appId === 'string') {
      this.#record(run, {kind, toolCallId, toolName, status: 'completed', appId});
    }
  }

  openApp(sessionId, appId) {
    this.#session(sessionId);
    readApp(appId);
    const run = this.#enqueue(sessionId, 'open', appId, {title: '打开小程序'});
    return {runId: run.id};
  }

  async #openApp(run, appId) {
    const tool = {toolCallId: randomUUID(), toolName: 'preview_app', appId};
    const signal = run.abort.signal;
    const args = {app_id: appId};
    let store;
    let activityId;
    let status = 'failed';
    let detail;
    try {
      signal.throwIfAborted();
      readApp(appId);
      store = new TaskStore();
      store.begin(`打开小程序 ${appId}`, 'manual', null, null, {sessionId: run.sessionId, runId: run.id});
      activityId = store.record(run.id, tool.toolName, args);
      this.#record(run, {kind: 'tool', ...tool, status: 'running'});
      const summary = appApprovalSummary(tool.toolName, args);
      this.#record(run, {kind: 'approval', ...tool, status: 'waiting', detail: summary});
      const decision = await permissionDecision(tool.toolName, args, desktopDirectory('workspace', run.sessionId), signal);
      this.#record(run, {kind: 'approval', ...tool, status: decision, detail: summary});
      signal.throwIfAborted();
      if (decision !== 'allowed') throw new Error(decision === 'timeout' ? '权限审批超时。' : '未获得 Sentinel 授权。');
      await openAppEditor(appId, signal);
      status = 'completed';
    } catch (error) {
      status = signal.aborted ? 'stopped' : 'failed';
      detail = signal.aborted ? undefined : error.message.slice(0, 500);
    } finally {
      if (store) {
        try {
          if (activityId !== undefined) store.result(activityId, {status, ...(detail ? {detail} : {})});
          store.finish(run.id, status !== 'completed');
        } catch {
          status = 'failed';
          detail = '无法保存小程序操作记录。';
        } finally {
          store.close();
        }
      }
      this.#record(run, {kind: 'tool', ...tool, status}, detail);
      this.#finish(run, status, detail);
    }
  }

  stop(sessionId, runId) {
    this.#session(sessionId);
    if (this.#active?.sessionId === sessionId && (runId === undefined || runId === this.#active.id)) {
      this.#active.abort.abort();
      return true;
    }
    if (runId === undefined) return false;
    const events = this.#transaction(() => {
      const run = this.#db.prepare("SELECT * FROM desktop_runs WHERE session_id=? AND id=? AND status='queued'").get(sessionId, runId);
      if (!run) return null;
      this.#db.prepare("UPDATE desktop_runs SET status='stopped' WHERE id=?").run(runId);
      return [this.#insert(sessionId, runId, this.#taskEvent(run, 'stopped')),
        this.#insert(sessionId, runId, {kind: 'end', status: 'stopped'})];
    });
    if (!events) return false;
    for (const event of events) this.#publish(event);
    return true;
  }

  stopCloudRuns() {
    const events = this.#transaction(() => {
      const queued = this.#db.prepare("SELECT * FROM desktop_runs WHERE kind IN ('prompt','goal') AND status='queued' ORDER BY rowid").all();
      if (!queued.length) return [];
      this.#db.prepare("UPDATE desktop_runs SET status='stopped' WHERE kind IN ('prompt','goal') AND status='queued'").run();
      return queued.flatMap(run => [
        this.#insert(run.session_id, run.id, this.#taskEvent(run, 'stopped')),
        this.#insert(run.session_id, run.id, {kind: 'end', status: 'stopped'}),
      ]);
    });
    if (['prompt', 'goal'].includes(this.#active?.kind)) this.#active.abort.abort();
    for (const event of events) this.#publish(event);
  }

  close() {
    this.#isClosing = true;
    clearTimeout(this.#retry);
    this.#closing ??= (async () => {
      const active = this.#active;
      active?.abort.abort();
      try { await active?.done; } finally { this.#db.close(); }
    })();
    return this.#closing;
  }
}
