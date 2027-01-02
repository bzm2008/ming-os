import { EventEmitter } from 'node:events';
import { closeSync, lstatSync, openSync } from 'node:fs';
import { join } from 'node:path';
import { randomUUID } from 'node:crypto';
import { DatabaseSync } from 'node:sqlite';
import { desktopDirectory, desktopId } from './state.mjs';
import { isPrivateDirectory, isPrivateFile } from './private-path.mjs';

const reactions = new Set(['like', 'love', 'dislike']);
const origins = new Set(['generated', 'idea']);
const attachmentKinds = new Set(['none', 'hero_image', 'carousel', 'social_embed']);

function requiredText(value, limit, label) {
  if (typeof value !== 'string' || !value.trim() || value.includes('\0') || value.length > limit) {
    throw new Error(label);
  }
  return value.trim();
}

function secureUrl(value) {
  if (typeof value !== 'string') throw new Error('模型返回的资讯附件地址无效。');
  let url;
  try { url = new URL(value); } catch { throw new Error('模型返回的资讯附件地址无效。'); }
  if (url.protocol !== 'https:' || url.username || url.password) throw new Error('模型返回的资讯附件地址无效。');
  return url.href;
}

function normalizeSources(value) {
  if (value === undefined) return [];
  if (!Array.isArray(value) || value.length > 8) throw new Error('模型返回的资讯来源数量无效。');
  return value.map(source => {
    if (!source || typeof source !== 'object' || Array.isArray(source)) throw new Error('模型返回的资讯来源无效。');
    const publishedAt = source.publishedAt;
    if (publishedAt !== undefined && (typeof publishedAt !== 'string' || publishedAt.length > 80 ||
        !Number.isFinite(Date.parse(publishedAt)))) throw new Error('模型返回的资讯来源时间无效。');
    let url;
    try { url = secureUrl(source.url); } catch { throw new Error('模型返回的资讯来源地址无效。'); }
    return {title: requiredText(source.title, 240, '模型返回的资讯来源缺少标题。'), url,
      ...(publishedAt ? {publishedAt} : {})};
  });
}

function normalizeAttachment(value) {
  if (!value || typeof value !== 'object' || Array.isArray(value) || !attachmentKinds.has(value.kind)) {
    throw new Error('模型返回的资讯附件类型无效。');
  }
  if (value.kind === 'none') return {kind: 'none'};
  if (value.kind === 'hero_image') {
    return {kind: value.kind, heroImageUrl: secureUrl(value.heroImageUrl),
      ...(value.videoUrl ? {videoUrl: secureUrl(value.videoUrl)} : {}),
      ...(Number.isFinite(value.aspectRatio) && value.aspectRatio > 0 && value.aspectRatio < 10 ?
        {aspectRatio: value.aspectRatio} : {})};
  }
  if (value.kind === 'carousel') {
    const items = Array.isArray(value.mediaItems) ? value.mediaItems :
      Array.isArray(value.imageUrls) ? value.imageUrls.map(url => ({kind: 'image', url})) : [];
    if (items.length < 2 || items.length > 10) throw new Error('模型返回的资讯轮播附件数量无效。');
    return {kind: value.kind, mediaItems: items.map(item => {
      if (!item || typeof item !== 'object' || !['image', 'video'].includes(item.kind)) {
        throw new Error('模型返回的资讯轮播附件无效。');
      }
      return {kind: item.kind, url: secureUrl(item.url)};
    })};
  }
  return {kind: value.kind, socialEmbedUrl: secureUrl(value.socialEmbedUrl),
    ...(value.thumbnailUrl ? {thumbnailUrl: secureUrl(value.thumbnailUrl)} : {})};
}

export function validateGeneratedEdition(value) {
  if (!value || typeof value !== 'object' || Array.isArray(value) || !Array.isArray(value.units) ||
      value.units.length < 1 || value.units.length > 8) throw new Error('模型返回的资讯版次格式无效。');
  return {
    title: requiredText(value.title, 200, '模型返回的资讯版次缺少标题。'),
    units: value.units.map(unit => {
      const content = requiredText(unit?.content ?? unit?.bodyMd, 20_000, '模型返回的内容卡片缺少正文。');
      const origin = origins.has(unit?.origin) ? unit.origin : 'generated';
      const ideaAction = unit?.ideaAction;
      if (ideaAction !== undefined && (origin !== 'idea' || typeof ideaAction !== 'object' ||
          !ideaAction || Array.isArray(ideaAction) || typeof ideaAction.ideaId !== 'string' ||
          !ideaAction.ideaId.trim() || !['built', 'available'].includes(ideaAction.state))) {
        throw new Error('模型返回的资讯点子状态无效。');
      }
      const stats = unit?.stats ?? [];
      if (!Array.isArray(stats) || stats.length > 20) throw new Error('模型返回的资讯指标无效。');
      const normalizedStats = stats.map(item => {
        if (!item || typeof item !== 'object' || Array.isArray(item)) throw new Error('模型返回的资讯指标无效。');
        return {label: requiredText(item.label, 80, '模型返回的资讯指标无效。'),
          value: String(item.value ?? '').slice(0, 120)};
      });
      const attachment = normalizeAttachment(unit?.attachment ?? {kind: 'none'});
      return {
        title: requiredText(unit?.title, 200, '模型返回的内容卡片缺少标题。'),
        summary: requiredText(unit?.summary ?? content.slice(0, 240), 1000, '模型返回的内容卡片缺少摘要。'),
        content,
        kicker: typeof unit?.kicker === 'string' ? unit.kicker.slice(0, 100) : '',
        bodyMd: typeof unit?.bodyMd === 'string' ? unit.bodyMd.slice(0, 20_000) : content,
        whyDidISeeThis: typeof unit?.whyDidISeeThis === 'string' ? unit.whyDidISeeThis.slice(0, 1000) : null,
        emoji: typeof unit?.emoji === 'string' ? unit.emoji.slice(0, 32) : null,
        category: typeof unit?.category === 'string' ? unit.category.slice(0, 100) : '',
        connectorAttribution: typeof unit?.connectorAttribution === 'string' ? unit.connectorAttribution.slice(0, 160) : null,
        isReflective: unit?.isReflective === true,
        stats: normalizedStats,
        sources: normalizeSources(unit?.sources),
        attachment,
        origin,
        ideaAction: ideaAction ? {ideaId: ideaAction.ideaId.slice(0, 200), state: ideaAction.state} : null,
      };
    }),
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
    if (!isPrivateDirectory(directoryInfo)) {
      throw new Error('资讯目录必须由当前用户独占。');
    }
    const path = join(directory, 'feed.sqlite3');
    try { closeSync(openSync(path, 'wx', 0o600)); }
    catch (error) { if (error.code !== 'EEXIST') throw error; }
    const info = lstatSync(path);
    if (!isPrivateFile(info, {singleLink: true})) {
      throw new Error('资讯数据库必须由当前用户独占。');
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
    const existingColumns = new Set(this.#db.prepare('PRAGMA table_info(feed_units)').all().map(column => column.name));
    const addedColumns = [
      ['kicker', "TEXT NOT NULL DEFAULT ''"], ['body_md', "TEXT NOT NULL DEFAULT ''"],
      ['why_did_i_see_this', 'TEXT'], ['emoji', 'TEXT'], ['category', "TEXT NOT NULL DEFAULT ''"],
      ['connector_attribution', 'TEXT'], ['is_reflective', 'INTEGER NOT NULL DEFAULT 0'],
      ['stats_json', "TEXT NOT NULL DEFAULT '[]'"], ['attachment_json', "TEXT NOT NULL DEFAULT '{\"kind\":\"none\"}'"],
      ['origin', "TEXT NOT NULL DEFAULT 'generated'"], ['idea_action_json', 'TEXT'],
      ['sources_json', "TEXT NOT NULL DEFAULT '[]'"],
    ];
    for (const [name, definition] of addedColumns) {
      if (!existingColumns.has(name)) this.#db.exec(`ALTER TABLE feed_units ADD COLUMN ${name} ${definition}`);
    }
    this.#db.exec(`CREATE TABLE IF NOT EXISTS feed_unit_seen (
        unit_id TEXT NOT NULL REFERENCES feed_units(id) ON DELETE CASCADE, seen_at_ms INTEGER NOT NULL,
        timespent_ms INTEGER NOT NULL, PRIMARY KEY(unit_id,seen_at_ms)
      );
      CREATE TABLE IF NOT EXISTS feed_unit_taps (
        id TEXT PRIMARY KEY, unit_id TEXT NOT NULL REFERENCES feed_units(id) ON DELETE CASCADE,
        kind TEXT NOT NULL, created_at TEXT NOT NULL
      );
      UPDATE feed_units SET reaction=CASE WHEN reaction IN ('❤️','❤') THEN 'love' ELSE NULL END
        WHERE reaction IS NOT NULL AND reaction NOT IN ('like','love','dislike');
      UPDATE feed_units SET body_md=content WHERE body_md='';`);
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
    const normalized = requiredText(prompt, 2000, '请填写 2000 字符以内的资讯主题。');
    if (this.preferences().prompt !== normalized) {
      this.#db.prepare('UPDATE feed_preferences SET prompt=?,prompt_id=?,updated_at=? WHERE id=1')
        .run(normalized, randomUUID(), this.#now());
      this.emit('changed');
    }
    return this.preferences();
  }

  #view(row) {
    if (!row) throw new Error('找不到这份资讯版次。');
    const units = this.#db.prepare(`SELECT id,title,summary,content,read_at AS readAt,reaction,saved,
        kicker,body_md AS bodyMd,why_did_i_see_this AS whyDidISeeThis,emoji,category,
        connector_attribution AS connectorAttribution,is_reflective AS isReflective,
        stats_json AS statsJson,attachment_json AS attachmentJson,origin,idea_action_json AS ideaActionJson,
        sources_json AS sourcesJson,
        (SELECT MAX(seen_at_ms) FROM feed_unit_seen WHERE unit_id=feed_units.id) AS seenAtMs,
        COALESCE((SELECT SUM(timespent_ms) FROM feed_unit_seen WHERE unit_id=feed_units.id),0) AS timespentMs,
        (SELECT COUNT(*) FROM feed_unit_taps WHERE unit_id=feed_units.id) AS tapCount
      FROM feed_units WHERE edition_id=? ORDER BY position`).all(row.id).map(unit => ({
      id: unit.id, title: unit.title, summary: unit.summary, content: unit.content, readAt: unit.readAt,
      reaction: unit.reaction, saved: Boolean(unit.saved), kicker: unit.kicker, bodyMd: unit.bodyMd,
      whyDidISeeThis: unit.whyDidISeeThis, emoji: unit.emoji, category: unit.category,
      connectorAttribution: unit.connectorAttribution, isReflective: Boolean(unit.isReflective),
      stats: JSON.parse(unit.statsJson), attachment: JSON.parse(unit.attachmentJson), origin: unit.origin,
      sources: JSON.parse(unit.sourcesJson),
      ...(unit.ideaActionJson ? {ideaAction: JSON.parse(unit.ideaActionJson)} : {}),
      seenAtMs: unit.seenAtMs, timespentMs: unit.timespentMs, tapCount: unit.tapCount, promptId: row.prompt_id,
    }));
    return {id: row.id, title: row.title, prompt: row.prompt, promptId: row.prompt_id, status: row.status,
      localDate: row.local_date, createdAt: row.created_at, updatedAt: row.updated_at, units,
      ...(row.error ? {error: row.error} : {})};
  }

  getEdition(editionId) {
    if (typeof editionId !== 'string' || !desktopId.test(editionId)) throw new Error('找不到这份资讯版次。');
    return this.#view(this.#db.prepare('SELECT * FROM feed_editions WHERE id=?').get(editionId));
  }

  list({limit = 100, before} = {}) {
    const count = Number.isSafeInteger(limit) ? Math.max(1, Math.min(limit, 100)) : 100;
    let cursorDate = null;
    let cursorRow = Number.MAX_SAFE_INTEGER;
    if (before !== undefined && before !== null) {
      if (typeof before !== 'string') throw new Error('资讯分页时间无效。');
      const [date, row] = before.split('|');
      if (!Number.isFinite(Date.parse(date)) || row !== undefined && (!/^[1-9]\d*$/u.test(row) || !Number.isSafeInteger(Number(row)))) {
        throw new Error('资讯分页时间无效。');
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

  hasEditionForDate(date) {
    if (typeof date !== 'string' || !/^\d{4}-\d{2}-\d{2}$/u.test(date)) throw new Error('资讯日期无效。');
    return Boolean(this.#db.prepare('SELECT 1 FROM feed_editions WHERE local_date=? LIMIT 1').get(date));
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
      const insert = this.#db.prepare(`INSERT INTO feed_units(id,edition_id,position,title,summary,content,kicker,body_md,
        why_did_i_see_this,emoji,category,connector_attribution,is_reflective,stats_json,attachment_json,origin,idea_action_json,sources_json)
        VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)`);
      generated.units.forEach((unit, position) => insert.run(randomUUID(), editionId, position, unit.title, unit.summary,
        unit.content, unit.kicker, unit.bodyMd, unit.whyDidISeeThis, unit.emoji, unit.category, unit.connectorAttribution,
        Number(unit.isReflective), JSON.stringify(unit.stats), JSON.stringify(unit.attachment), unit.origin,
        unit.ideaAction ? JSON.stringify(unit.ideaAction) : null, JSON.stringify(unit.sources)));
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
      throw new Error('找不到这条资讯内容。');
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
    if (reaction !== undefined && reaction !== null && !reactions.has(reaction)) throw new Error('资讯反应无效。');
    if (saved !== undefined && typeof saved !== 'boolean') throw new Error('资讯收藏状态无效。');
    if (reaction === undefined && saved === undefined) throw new Error('请选择反应或收藏状态。');
    if (reaction !== undefined) this.#db.prepare('UPDATE feed_units SET reaction=? WHERE id=? AND edition_id=?').run(reaction, unitId, editionId);
    if (saved !== undefined) this.#db.prepare('UPDATE feed_units SET saved=? WHERE id=? AND edition_id=?').run(Number(saved), unitId, editionId);
    this.emit('changed');
    return this.getEdition(editionId);
  }

  recordSeen({views}) {
    if (!Array.isArray(views) || views.length < 1 || views.length > 100) throw new Error('资讯曝光数据无效。');
    const insert = this.#db.prepare('INSERT OR IGNORE INTO feed_unit_seen(unit_id,seen_at_ms,timespent_ms) VALUES(?,?,?)');
    this.#transaction(() => {
      for (const view of views) {
        if (!view || typeof view !== 'object' || Array.isArray(view) || !desktopId.test(view.unitId) ||
            !Number.isSafeInteger(view.seenAtMs) || view.seenAtMs < 0 || !Number.isSafeInteger(view.timespentMs) ||
            view.timespentMs < 0 || view.timespentMs > 86_400_000) throw new Error('资讯曝光数据无效。');
        if (!this.#db.prepare('SELECT 1 FROM feed_units WHERE id=?').get(view.unitId)) throw new Error('找不到这条资讯内容。');
        insert.run(view.unitId, view.seenAtMs, view.timespentMs);
      }
    });
    this.emit('changed');
    return true;
  }

  recordTap({unitId, kind}) {
    if (typeof unitId !== 'string' || !desktopId.test(unitId) || typeof kind !== 'string' || !kind.trim() || kind.length > 100) {
      throw new Error('资讯点击数据无效。');
    }
    this.#unitForEvent(unitId);
    this.#db.prepare('INSERT INTO feed_unit_taps(id,unit_id,kind,created_at) VALUES(?,?,?,?)')
      .run(randomUUID(), unitId, kind.trim(), this.#now());
    this.emit('changed');
    return true;
  }

  #unitForEvent(unitId) {
    if (!this.#db.prepare('SELECT 1 FROM feed_units WHERE id=?').get(unitId)) throw new Error('找不到这条资讯内容。');
  }

  close() {
    if (this.#closed) return;
    this.#closed = true;
    this.#db.close();
  }
}
