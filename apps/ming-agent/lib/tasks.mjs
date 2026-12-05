import { randomUUID } from 'node:crypto';
import { join } from 'node:path';
import { DatabaseSync } from 'node:sqlite';
import { stateDirectory } from './state.mjs';

const triggerSources = new Map([
  ['pi', 'manual'], ['mobile', 'manual'], ['rerun', 'resume'],
  ['manual', 'manual'], ['schedule', 'schedule'], ['event', 'event'], ['resume', 'resume'],
]);
const triggerSourceColumn = "trigger_source TEXT CHECK(trigger_source IN ('manual', 'schedule', 'event', 'resume'))";

const schema = `
CREATE TABLE IF NOT EXISTS tasks (
  job_id TEXT PRIMARY KEY, title TEXT NOT NULL, prompt TEXT NOT NULL,
  status TEXT NOT NULL CHECK(status IN ('pending', 'running', 'completed', 'failed')),
  created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS runs (
  run_id TEXT PRIMARY KEY, job_id TEXT NOT NULL REFERENCES tasks(job_id),
  started_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, finished_at TIMESTAMP,
  owner_pid INTEGER NOT NULL, status TEXT NOT NULL, source TEXT NOT NULL,
  ${triggerSourceColumn}, trigger_reason TEXT
);
CREATE TABLE IF NOT EXISTS activities (
  activity_id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT NOT NULL REFERENCES runs(run_id),
  tool TEXT NOT NULL, args TEXT NOT NULL, result TEXT,
  executed_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
  ${triggerSourceColumn}, trigger_reason TEXT
);
CREATE INDEX IF NOT EXISTS runs_by_job ON runs(job_id);
CREATE INDEX IF NOT EXISTS activities_by_run ON activities(run_id);
`;

function encode(value) {
  const json = JSON.stringify(value ?? null, (key, entry) => {
    if (/^(authorization|api[_-]?key|token|password|secret)$/i.test(key)) return '[redacted]';
    if (typeof entry === 'string' && entry.length > 16_384) return `${entry.slice(0, 16_384)}…`;
    return entry;
  });
  return json.length <= 65_536 ? json : JSON.stringify({ truncated: true, prefix: json.slice(0, 32_768) });
}

export class TaskStore {
  constructor(path = join(stateDirectory(), 'tasks.sqlite3')) {
    this.database = new DatabaseSync(path);
    this.database.exec('PRAGMA busy_timeout=5000; PRAGMA journal_mode=WAL; PRAGMA foreign_keys=ON;');
    this.transaction(() => this.migrate());
    this.recover();
  }

  migrate() {
    this.database.exec(schema);
    const runColumns = this.database.prepare('PRAGMA table_info(runs)').all().map(({ name }) => name);
    if (!runColumns.includes('trigger_source')) {
      this.database.exec(`ALTER TABLE runs ADD COLUMN ${triggerSourceColumn}`);
      const backfill = this.database.prepare('UPDATE runs SET trigger_source=? WHERE source=?');
      for (const [source, triggerSource] of triggerSources) backfill.run(triggerSource, source);
    }
    if (!runColumns.includes('trigger_reason')) this.database.exec('ALTER TABLE runs ADD COLUMN trigger_reason TEXT');
    if (!runColumns.includes('session_id')) this.database.exec('ALTER TABLE runs ADD COLUMN session_id TEXT');
    if (!runColumns.includes('parent_run_id')) this.database.exec('ALTER TABLE runs ADD COLUMN parent_run_id TEXT REFERENCES runs(run_id)');
    if (!runColumns.includes('parent_tool_call_id')) this.database.exec('ALTER TABLE runs ADD COLUMN parent_tool_call_id TEXT');

    const activityColumns = this.database.prepare('PRAGMA table_info(activities)').all().map(({ name }) => name);
    if (!activityColumns.includes('trigger_source')) {
      this.database.exec(`ALTER TABLE activities ADD COLUMN ${triggerSourceColumn}`);
      this.database.exec('UPDATE activities SET trigger_source=(SELECT runs.trigger_source FROM runs WHERE runs.run_id=activities.run_id)');
    }
    if (!activityColumns.includes('trigger_reason')) this.database.exec('ALTER TABLE activities ADD COLUMN trigger_reason TEXT');
  }

  transaction(action) {
    this.database.exec('BEGIN IMMEDIATE');
    try {
      const result = action();
      this.database.exec('COMMIT');
      return result;
    } catch (error) {
      this.database.exec('ROLLBACK');
      throw error;
    }
  }

  recover() {
    const runs = this.database.prepare("SELECT run_id, owner_pid FROM runs WHERE status='running'").all();
    for (const run of runs) {
      try { process.kill(run.owner_pid, 0); }
      catch (error) {
        if (error.code === 'ESRCH') this.finish(run.run_id, true);
      }
    }
  }

  begin(prompt, source, jobId = null, triggerReason = null, desktop = {}) {
    const triggerSource = triggerSources.get(source);
    if (!triggerSource) throw new Error('Unknown task trigger source.');
    return this.transaction(() => {
      if (jobId === null) {
        jobId = randomUUID();
        this.database.prepare("INSERT INTO tasks(job_id, title, prompt, status) VALUES (?, ?, ?, 'pending')")
          .run(jobId, prompt.trim().split(/\r?\n/, 1)[0].slice(0, 100), prompt);
      }
      const update = this.database.prepare("UPDATE tasks SET status='running' WHERE job_id=? AND status!='running'").run(jobId);
      if (!update.changes) throw new Error('Task is already running or does not exist.');
      const runId = desktop.runId ?? randomUUID();
      this.database.prepare(`INSERT INTO runs(run_id, job_id, owner_pid, status, source, trigger_source, trigger_reason,
        session_id, parent_run_id, parent_tool_call_id) VALUES (?, ?, ?, 'running', ?, ?, ?, ?, ?, ?)`).run(runId, jobId,
        process.pid, source, triggerSource, triggerReason, desktop.sessionId ?? null, desktop.parentRunId ?? null,
        desktop.parentToolCallId ?? null);
      return { jobId, runId };
    });
  }

  finish(runId, failed = false) {
    const status = failed ? 'failed' : 'completed';
    this.transaction(() => {
      const run = this.database.prepare("UPDATE runs SET status=?, finished_at=CURRENT_TIMESTAMP WHERE run_id=? AND status='running' RETURNING job_id")
        .get(status, runId);
      if (!run) return;
      this.database.prepare('UPDATE activities SET result=? WHERE run_id=? AND result IS NULL')
        .run(encode({ isError: true, reason: 'Tool did not report a result.' }), runId);
      this.database.prepare('UPDATE tasks SET status=? WHERE job_id=?').run(status, run.job_id);
    });
  }

  record(runId, tool, args) {
    const inserted = this.database.prepare(`INSERT INTO activities(run_id, tool, args, trigger_source, trigger_reason)
      SELECT run_id, ?, ?, trigger_source, trigger_reason FROM runs WHERE run_id=?`).run(tool, encode(args), runId);
    if (!inserted.changes) throw new Error('Run not found for activity.');
    return inserted.lastInsertRowid;
  }

  result(activityId, result) {
    this.database.prepare('UPDATE activities SET result=? WHERE activity_id=?').run(encode(result), activityId);
  }

  list(status = null, sessionId = null) {
    return this.database.prepare(`SELECT tasks.job_id, tasks.title, tasks.status, tasks.created_at,
        runs.trigger_source, runs.trigger_reason FROM tasks
      LEFT JOIN runs ON runs.rowid=(SELECT rowid FROM runs WHERE job_id=tasks.job_id
        AND (? IS NULL OR session_id=?) ORDER BY rowid DESC LIMIT 1)
      WHERE (? IS NULL OR runs.rowid IS NOT NULL) AND (? IS NULL OR tasks.status=?)
      ORDER BY tasks.rowid DESC LIMIT 100`).all(sessionId, sessionId, sessionId, status, status);
  }

  task(jobId) {
    return this.database.prepare('SELECT * FROM tasks WHERE job_id=?').get(jobId);
  }

  status(jobId, sessionId = null) {
    const task = this.task(jobId);
    if (!task) return null;
    const runs = this.database.prepare(`SELECT run_id, started_at, finished_at, status, source, trigger_source, trigger_reason FROM runs
      WHERE job_id=? AND (? IS NULL OR session_id=?) ORDER BY rowid DESC LIMIT 100`).all(jobId, sessionId, sessionId);
    if (sessionId !== null && !runs.length) return null;
    const activities = this.database.prepare(`SELECT activity_id, tool, executed_at, trigger_source, trigger_reason
      FROM activities WHERE run_id=? ORDER BY activity_id DESC LIMIT 20`);
    return { ...task, runs: runs.map((run) => ({ ...run, activities: activities.all(run.run_id) })) };
  }

  close() { this.database.close(); }
}

export const toolResult = (details) => ({ content: [{ type: 'text', text: JSON.stringify(details) }], details });
export const objectSchema = (properties, required = Object.keys(properties)) =>
  ({ type: 'object', properties, required, additionalProperties: false });
export const taskStatuses = ['pending', 'running', 'completed', 'failed'];
