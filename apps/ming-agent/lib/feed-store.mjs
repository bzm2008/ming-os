import { EventEmitter } from 'node:events';
import { closeSync, lstatSync, openSync } from 'node:fs';
import { join } from 'node:path';
import { randomUUID } from 'node:crypto';
import { DatabaseSync } from 'node:sqlite';
import { desktopDirectory, desktopId } from './state.mjs';

const reactions = new Set(['love']);

function requiredText(value, limit, label) {
  if (typeof value !== 'string' || !value.trim() || value.includes('\0') || value.length > limit) {
    throw new Error(label);
  }
  return value.trim();
}

export function validateGeneratedEdition(value) {
  if (!value || typeof value !== 'object' || Array.isArray(value) || !Array.isArray(value.units) ||
      value.units.length < 1 || value.units.length > 8) throw new Error('模型返回的动态版次格式无效。');
  return {
    title: requiredText(value.title, 200, '模型返回的动态版次缺少标题。'),
    units: value.units.map(unit => ({
      title: requiredText(unit?.title, 200, '模型返回的内容卡片缺少标题。'),
      summary: requiredText(unit?.summary, 1000, '模型返回的内容卡片缺少摘要。'),
      content: requiredText(unit?.content, 20_000, '模型返回的内容卡片缺少正文。'),
    })),
  };
}

function alive(pid) {
  try { process.kill(pid, 0); return true; }
  catch (error) { return error.code !== 'ESRCH'; }
}

export class FeedStore extends EventEmitter {
  #db;
  #clock;
  #closed = false;

  constructor({directory = desktopDirectory('desktop'), clock = Date.now} = {}) {
    super();
    this.#clock = clock;
    const directoryInfo = lstatSync(directory);
    if (!directoryInfo.isDirectory() || directoryInfo.uid !== process.getuid() || (directoryInfo.mode & 0o077)) {
      throw new Error('动态目录必须由当前用户独占。');
    }
    const path = join(directory, 'feed.sqlite3');
    try { closeSync(openSync(path, 'wx', 0o600)); }
    catch (error) { if (error.code !== 'EEXIST') throw error; }
    const info = lstatSync(path);
    if (!info.isFile() || info.nlink !== 1 || info.uid !== process.getuid() || (info.mode & 0o077)) {
      throw new Error('动态数据库必须由当前用户独占。');
    }
    this.#db = new DatabaseSync(path);
    this.#db.exec(`PRAGMA busy_timeout=5000; PRAGMA journal_mode=WAL; PRAGMA foreign_keys=ON;
      CREATE TABLE IF NOT EXISTS feed_preferences (
        id INTEGER PRIMARY KEY CHECK(id=1), prompt TEXT NOT NULL, prompt_id TEXT NOT NULL, updated_at TEXT NOT NULL
      );
      CREATE TABLE IF NOT EXISTS feed_editions (
        id TEXT PRIMARY KEY, title TEXT NOT NULL, prompt TEXT NOT NULL, prompt_id TEXT NOT NULL,
        status TEXT NOT NULL CHECK(status IN ('writing','completed','failed')), error TEXT,
        local_date TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL, owner_pid INTEGER NOT NULL
      );
      CREATE UNIQUE INDEX IF NOT EXISTS feed_single_writer ON feed_editions(status) WHERE status='writing';
      CREATE TABLE IF NOT EXISTS feed_units (
        id TEXT PRIMARY KEY, edition_id TEXT NOT NULL REFERENCES feed_editions(id), position INTEGER NOT NULL,
        title TEXT NOT NULL, summary TEXT NOT NULL, content TEXT NOT NULL, read_at TEXT, reaction TEXT,
        saved INTEGER NOT NULL DEFAULT 0 CHECK(saved IN (0,1)), UNIQUE(edition_id,position)
      );`);
    this.#db.exec(`UPDATE feed_units SET reaction=CASE WHEN reaction IN ('❤️','❤') THEN 'love' ELSE NULL END
      WHERE reaction IS NOT NULL AND reaction != 'love';`);
    this.#db.prepare('INSERT OR IGNORE INTO feed_preferences VALUES(1,?,?,?)').run('', randomUUID(), this.#now());
    for (const row of this.#db.prepare("SELECT id,owner_pid FROM feed_editions WHERE status='writing'").all()) {
      if (!alive(row.owner_pid)) this.fail(row.id, '上次写作已中断，可以重新生成一版。');
    }
  }

  #now() { return new Date(this.#clock()).toISOString(); }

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

  preferences() {
    const row = this.#db.prepare('SELECT prompt,prompt_id AS promptId,updated_at AS updatedAt FROM feed_preferences WHERE id=1').get();
    return {...row};
  }

  setPrompt({prompt}) {
    const normalized = requiredText(prompt, 2000, '请填写 2000 字符以内的动态主题。');
    if (this.preferences().prompt !== normalized) {
      this.#db.prepare('UPDATE feed_preferences SET prompt=?,prompt_id=?,updated_at=? WHERE id=1')
        .run(normalized, randomUUID(), this.#now());
      this.emit('changed');
    }
    return this.preferences();
  }

  #view(row) {
    if (!row) throw new Error('找不到这份动态版次。');
    const units = this.#db.prepare(`SELECT id,title,summary,content,read_at AS readAt,reaction,saved
      FROM feed_units WHERE edition_id=? ORDER BY position`).all(row.id).map(unit => ({
      ...unit, saved: Boolean(unit.saved), origin: 'generated', promptId: row.prompt_id,
    }));
    return {id: row.id, title: row.title, prompt: row.prompt, promptId: row.prompt_id, status: row.status,
      localDate: row.local_date, createdAt: row.created_at, updatedAt: row.updated_at, units,
      ...(row.error ? {error: row.error} : {})};
  }

  getEdition(editionId) {
    if (typeof editionId !== 'string' || !desktopId.test(editionId)) throw new Error('找不到这份动态版次。');
    return this.#view(this.#db.prepare('SELECT * FROM feed_editions WHERE id=?').get(editionId));
  }

  list({limit = 100, before} = {}) {
    const count = Number.isSafeInteger(limit) ? Math.max(1, Math.min(limit, 100)) : 100;
    let cursorDate = null;
    let cursorRow = Number.MAX_SAFE_INTEGER;
    if (before !== undefined && before !== null) {
      if (typeof before !== 'string') throw new Error('动态分页时间无效。');
      const [date, row] = before.split('|');
      if (!Number.isFinite(Date.parse(date)) || row !== undefined && (!/^[1-9]\d*$/u.test(row) || !Number.isSafeInteger(Number(row)))) {
        throw new Error('动态分页时间无效。');
      }
      cursorDate = date;
      if (row !== undefined) cursorRow = Number(row);
    }
    const editions = this.#db.prepare(`SELECT rowid AS cursor_row,* FROM feed_editions
      WHERE (? IS NULL OR created_at<? OR (created_at=? AND rowid<?))
      ORDER BY created_at DESC,rowid DESC LIMIT ?`).all(cursorDate, cursorDate, cursorDate, cursorRow, count + 1);
    const hasMore = editions.length > count;
    return {editions: editions.slice(0, count).map(row => this.#view(row)), hasMore,
      nextBefore: hasMore ? editions[count - 1].created_at + '|' + editions[count - 1].cursor_row : null};
  }

  snapshot(options) {
    const result = this.list(options);
    const days = [];
    for (const edition of result.editions) {
      let day = days.find(item => item.date === edition.localDate);
      if (!day) { day = {date: edition.localDate, editions: []}; days.push(day); }
      day.editions.push(edition);
    }
    return {preferences: this.preferences(), ...result, days};
  }

  startEdition() {
    const result = this.#transaction(() => {
      const existing = this.#db.prepare("SELECT * FROM feed_editions WHERE status='writing'").get();
      if (existing) return {edition: this.#view(existing), created: false};
      const {prompt, promptId} = this.preferences();
      if (!prompt) throw new Error('请先填写每版要覆盖的主题。');
      const now = this.#now();
      const localDate = new Intl.DateTimeFormat('sv-SE').format(new Date(now));
      const editionId = randomUUID();
      this.#db.prepare(`INSERT INTO feed_editions(id,title,prompt,prompt_id,status,local_date,created_at,updated_at,owner_pid)
        VALUES(?,?,?,?,'writing',?,?,?,?)`).run(editionId, '正在写新版次', prompt, promptId, localDate, now, now, process.pid);
      return {edition: this.getEdition(editionId), created: true};
    });
    if (result.created) this.emit('changed');
    return result;
  }

  complete(editionId, value) {
    const generated = validateGeneratedEdition(value);
    this.#transaction(() => {
      const edition = this.getEdition(editionId);
      if (edition.status !== 'writing') throw new Error('这份版次已结束写作。');
      const insert = this.#db.prepare('INSERT INTO feed_units(id,edition_id,position,title,summary,content) VALUES(?,?,?,?,?,?)');
      generated.units.forEach((unit, position) => insert.run(randomUUID(), editionId, position, unit.title, unit.summary, unit.content));
      this.#db.prepare("UPDATE feed_editions SET title=?,status='completed',error=NULL,updated_at=? WHERE id=?")
        .run(generated.title, this.#now(), editionId);
    });
    this.emit('changed');
    return this.getEdition(editionId);
  }

  fail(editionId, message) {
    this.#db.prepare("UPDATE feed_editions SET title='这份版次未能完成',status='failed',error=?,updated_at=? WHERE id=? AND status='writing'")
      .run(String(message).slice(0, 300), this.#now(), editionId);
    this.emit('changed');
    return this.getEdition(editionId);
  }

  #unit(editionId, unitId) {
    if (typeof editionId !== 'string' || !desktopId.test(editionId) || typeof unitId !== 'string' || !desktopId.test(unitId) ||
        !this.#db.prepare('SELECT 1 FROM feed_units WHERE id=? AND edition_id=?').get(unitId, editionId)) {
      throw new Error('找不到这条动态内容。');
    }
  }

  markRead({editionId, unitId}) {
    this.#unit(editionId, unitId);
    this.#db.prepare('UPDATE feed_units SET read_at=COALESCE(read_at,?) WHERE id=? AND edition_id=?').run(this.#now(), unitId, editionId);
    this.emit('changed');
    return this.getEdition(editionId);
  }

  react({editionId, unitId, reaction, saved}) {
    this.#unit(editionId, unitId);
    if (reaction !== undefined && reaction !== null && !reactions.has(reaction)) throw new Error('动态反应无效。');
    if (saved !== undefined && typeof saved !== 'boolean') throw new Error('动态收藏状态无效。');
    if (reaction === undefined && saved === undefined) throw new Error('请选择反应或收藏状态。');
    if (reaction !== undefined) this.#db.prepare('UPDATE feed_units SET reaction=? WHERE id=? AND edition_id=?').run(reaction, unitId, editionId);
    if (saved !== undefined) this.#db.prepare('UPDATE feed_units SET saved=? WHERE id=? AND edition_id=?').run(Number(saved), unitId, editionId);
    this.emit('changed');
    return this.getEdition(editionId);
  }

  close() {
    if (this.#closed) return;
    this.#closed = true;
    this.#db.close();
  }
}
