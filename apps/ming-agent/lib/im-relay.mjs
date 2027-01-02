import { assertAvailable, modelPolicy } from './model-policy.mjs';
import { EventEmitter } from 'node:events';
import { randomUUID, randomBytes, createHash } from 'node:crypto';
import { closeSync, createReadStream, openSync, lstatSync } from 'node:fs';
import { join } from 'node:path';
import { DatabaseSync } from 'node:sqlite';
import { desktopDirectory, desktopId } from './state.mjs';
import { isPrivateFile } from './private-path.mjs';
import { getAccount, getImSession } from './sca-account.mjs';
import { chatFileCount, normalizeChatFile } from './chat-files.mjs';

const remoteId = /^[A-Za-z0-9_-]{1,160}$/u;
const syncBudget = 1536 * 1024;
const workspaceBudget = 768 * 1024;

function boundedWorkspace(workspace) {
  const snapshot = {...workspace, feed: {...workspace.feed, editions: []}};
  let bytes = Buffer.byteLength(JSON.stringify(snapshot));
  for (const edition of workspace.feed.editions) {
    const size = Buffer.byteLength(JSON.stringify(edition)) + 1;
    if (bytes + size > workspaceBudget) {
      snapshot.feed.hasMore = true;
      break;
    }
    snapshot.feed.editions.push(edition);
    bytes += size;
  }
  return snapshot;
}

export class ImRelayStore {
  constructor({directory = desktopDirectory('desktop'), hostId = randomUUID()} = {}) {
    const path = join(directory, 'im-relay.sqlite3');
    try { closeSync(openSync(path, 'wx', 0o600)); }
    catch (error) { if (error.code !== 'EEXIST') throw error; }
    const stat = lstatSync(path);
    if (!isPrivateFile(stat, {singleLink: true})) throw new Error('远程会话存储权限无效。');
    this.db = new DatabaseSync(path);
    this.db.exec(`PRAGMA busy_timeout=5000; PRAGMA journal_mode=WAL;
      CREATE TABLE IF NOT EXISTS metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL);
      CREATE TABLE IF NOT EXISTS mappings (user_id TEXT NOT NULL,remote_id TEXT NOT NULL,
        local_id TEXT NOT NULL UNIQUE,cursor INTEGER NOT NULL DEFAULT 0,PRIMARY KEY(user_id,remote_id));
      CREATE TABLE IF NOT EXISTS commands (user_id TEXT NOT NULL,id TEXT NOT NULL,
        status TEXT NOT NULL,error TEXT,PRIMARY KEY(user_id,id));`);
    this.db.prepare('INSERT OR IGNORE INTO metadata VALUES(?,?)').run('host_id', hostId);
    this.db.prepare('INSERT OR IGNORE INTO metadata VALUES(?,?)').run('host_file_key', randomBytes(32).toString('hex'));
  }
  get(key) { return this.db.prepare('SELECT value FROM metadata WHERE key=?').get(key)?.value; }
  set(key, value) { this.db.prepare('INSERT INTO metadata VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value').run(key, value); }
  get hostId() { return this.get('host_id'); }
  get hostKey() { return this.get('host_file_key'); }
  owned(userId) { return this.db.prepare('SELECT * FROM mappings WHERE user_id=?').all(userId); }
  bind(userId, remote, local) {
    this.db.prepare('INSERT OR IGNORE INTO mappings(user_id,remote_id,local_id) VALUES(?,?,?)').run(userId, remote, local);
    return this.db.prepare('SELECT * FROM mappings WHERE user_id=? AND remote_id=?').get(userId, remote);
  }
  claim(userId, sessions, {mainSessionId} = {}) {
    // A local session is assigned once, so switching SCA accounts cannot publish another account's history.
    if (mainSessionId && desktopId.test(mainSessionId) && sessions.some(session => session.id === mainSessionId)) {
      const mainMapping = this.db.prepare('SELECT 1 FROM mappings WHERE user_id=? AND remote_id=?').get(userId, 'main');
      const localMapping = this.db.prepare('SELECT user_id,remote_id FROM mappings WHERE local_id=?').get(mainSessionId);
      if (!mainMapping && localMapping?.user_id === userId) {
        // Upgrade the existing desktop main mapping without resetting its history cursor.
        this.db.prepare('UPDATE mappings SET remote_id=? WHERE user_id=? AND local_id=?').run('main', userId, mainSessionId);
      } else if (!mainMapping && !localMapping) {
        this.bind(userId, 'main', mainSessionId);
      }
    }
    for (const session of sessions) {
      if (!this.db.prepare('SELECT 1 FROM mappings WHERE local_id=?').get(session.id)) this.bind(userId, session.id, session.id);
    }
  }
  cursor(userId, remote, seq) { this.db.prepare('UPDATE mappings SET cursor=MAX(cursor,?) WHERE user_id=? AND remote_id=?').run(seq, userId, remote); }
  command(userId, id) { return this.db.prepare('SELECT * FROM commands WHERE user_id=? AND id=?').get(userId, id); }
  begin(userId, id) { this.db.prepare("INSERT OR IGNORE INTO commands VALUES(?,?,'started',NULL)").run(userId, id); }
  finish(userId, id, error = null) { this.db.prepare("UPDATE commands SET status='done',error=? WHERE user_id=? AND id=?").run(error, userId, id); }
  close() { this.db.close(); }
}

export class DesktopImRelay extends EventEmitter {
  constructor(controller, {store = new ImRelayStore(), ticket = getImSession, fetch = globalThis.fetch,
    workspaceSnapshot = () => ({feed: {editions: [], preferences: {prompt: ''}}, ideas: [], resources: []}),
    workspaceAction, account = getAccount, onIdentity = async () => {}, beforeSync, mainSessionId, interval = 1500} = {}) {
    super();
    Object.assign(this, {controller, store, ticket, fetch, workspaceSnapshot, workspaceAction, account, onIdentity,
      beforeSync, mainSessionId, interval});
    this.acks = [];
    this.closed = false;
    this.epoch = 0;
    this.fileReady = undefined;
  }

  start() {
    if (this.timer || this.closed) return;
    this.timer = setInterval(() => void this.tick(), this.interval);
    this.timer.unref();
    void this.tick();
  }

  verifiedOwner() { return !this.closed && this.session?.expiresAt > Date.now() ? this.session.userId : undefined; }

  registerLocalSession(userId, sessionId) {
    if (this.verifiedOwner() !== userId || !desktopId.test(sessionId)) throw new Error('SCA 会话归属无效。');
    const mapping = this.store.bind(userId, sessionId, sessionId);
    if (mapping?.local_id !== sessionId) throw new Error('此会话已归属其他账户。');
  }

  async tick() {
    if (this.busy || this.closed) return;
    this.busy = true;
    const epoch = this.epoch;
    const current = () => !this.closed && epoch === this.epoch;
    try {
      if (this.beforeSync) {
        await this.beforeSync();
        if (!current()) return;
      }
      if (!this.session || Date.now() >= this.session.expiresAt - 30_000) {
        const next = await this.ticket();
        if (!current()) return;
        const target = new URL(next.hubUrl);
        if (target.username || target.password || target.search || target.hash ||
            !['https:', 'http:'].includes(target.protocol) || target.protocol === 'http:' && !['127.0.0.1', 'localhost', '[::1]'].includes(target.hostname) ||
            typeof next.token !== 'string' || !next.token || !remoteId.test(String(next.userId)) ||
            !Number.isFinite(next.expiresIn) || next.expiresIn < 1) throw new Error('远程工作区地址无效。');
        if (this.session?.userId !== next.userId || this.session?.hubUrl !== next.hubUrl) {
          this.acks = [];
          this.fileReady = undefined;
        }
        this.session = {...next, expiresAt: Date.now() + Math.min(300, next.expiresIn) * 1000};
        await this.onIdentity(next.userId);
        if (!current()) return;
      }
      const {userId} = this.session;
      const mainSessionId = this.mainSessionId?.();
      const localSessions = this.controller.listSessions();
      this.store.claim(userId, localSessions, {mainSessionId});
      const mappings = this.store.owned(userId);
      const allSessions = new Map(localSessions.map(item => [item.id, item]));
      const published = mappings.filter(item => allSessions.has(item.local_id));
      const start = (this.sessionOffset || 0) % Math.max(published.length, 1);
      const batch = published.slice(start, start + 500);
      const sessions = batch.map(item => ({...allSessions.get(item.local_id), id: item.remote_id}));
      const remoteByLocal = new Map(mappings.map(item => [item.local_id, item.remote_id]));
      const ownedLocalIds = new Set(remoteByLocal.keys());
      const snapshot = await this.workspaceSnapshot({userId, ownedLocalIds});
      const remoteSource = item => ({...item, sourceSessionId: remoteByLocal.get(item.sourceSessionId) ?? item.sourceSessionId});
      const workspace = boundedWorkspace({...snapshot, ideas: snapshot.ideas.map(remoteSource),
        resources: snapshot.resources.map(remoteSource), goals: (snapshot.goals || []).map(remoteSource)});
      if (!current()) return;
      const sentAcks = this.acks.slice(0, 100);
      const events = [];
      this.requestAbort = new AbortController();
      const envelope = {hostId: this.store.hostId, hostKey: this.store.hostKey, sessions, events, workspace, acks: sentAcks};
      let bytes = Buffer.byteLength(JSON.stringify(envelope));
      const eventOffset = (this.eventOffset || 0) % Math.max(batch.length, 1);
      const eventOrder = [...batch.slice(eventOffset), ...batch.slice(0, eventOffset)];
      for (const item of eventOrder) {
        if (events.length >= 120) break;
        for (const event of this.controller.getEventsAfter(item.local_id, {after: item.cursor, limit: 120 - events.length})) {
          const remote = {...event, sessionId: item.remote_id};
          const eventBytes = Buffer.byteLength(JSON.stringify(remote)) + 1;
          if (bytes + eventBytes > syncBudget && events.length) break;
          if (event.kind === 'file' || event.attachments?.length) {
            if (!this.fileReady) {
              // Keep the cursor at the first file so an upgraded Hub can catch up.
              // Existing clients can still run remote commands and sync other sessions.
              break;
            }
            const files = event.kind === 'file' ? [event.attachment] : event.attachments;
            try {
              if (!event.clientMsgId) {
                for (const file of files) await this.uploadFile(item, file);
              }
            } catch {
              // Retry this event before advancing the session cursor. Heartbeats still continue.
              break;
            }
            if (!current()) return;
          }
          events.push(remote);
          bytes += eventBytes;
        }
      }
      const response = await this.fetch(new URL('/api/relay/sync', this.session.hubUrl), {
        method: 'POST', headers: {Authorization: `Bearer ${this.session.token}`, 'content-type': 'application/json'},
        body: JSON.stringify(envelope),
        signal: AbortSignal.any([this.requestAbort.signal, AbortSignal.timeout(15_000)]), redirect: 'error',
      });
      if (!response.ok) {
        await response.body?.cancel();
        if (response.status === 401 || response.status === 403) this.session = undefined;
        throw new Error(response.status === 409 ? '另一个桌面正在连接此账户。' : '远程工作区连接暂时中断。');
      }
      const result = await response.json();
      if (!current()) return;
      this.fileReady = result.attachmentStorage === true;
      this.sessionOffset = start + batch.length;
      this.eventOffset = eventOffset + 1;
      for (const event of events) this.store.cursor(userId, event.sessionId, event.seq);
      this.acks.splice(0, sentAcks.length);
      for (const command of result.commands || []) {
        if (!current()) return;
        const ack = await this.execute(userId, command);
        if (!current()) return;
        this.acks.push(ack);
      }
      this.emit('status', {online: true});
    } catch (error) {
      if (current()) this.emit('status', {online: false, message: error.message});
    } finally {
      this.requestAbort = undefined;
      this.busy = false;
    }
  }

  fileRequest(sessionId, id, {method = 'GET', headers = {}, body} = {}) {
    const url = new URL('/api/files/' + id, this.session.hubUrl);
    url.searchParams.set('session_id', sessionId);
    url.searchParams.set('host_id', this.store.hostId);
    const signals = [AbortSignal.timeout(120_000)];
    if (this.requestAbort) signals.push(this.requestAbort.signal);
    return this.fetch(url, {method, ...(body ? {body, duplex: 'half'} : {}),
      headers: {Authorization: `Bearer ${this.session.token}`, 'X-Ming-Host-Key': this.store.hostKey, ...headers},
      redirect: 'error', signal: AbortSignal.any(signals)});
  }

  async uploadFile(mapping, file) {
    const {metadata, path} = await this.controller.files.get(mapping.local_id, file.id);
    const response = await this.fileRequest(mapping.remote_id, metadata.id, {method: 'POST',
      headers: {'Content-Type': metadata.mimeType, 'Content-Length': String(metadata.size),
        'X-Ming-Filename': encodeURIComponent(metadata.name), 'X-Ming-File-Size': String(metadata.size)},
      body: createReadStream(path)});
    await response.body?.cancel();
    if (!response.ok) throw new Error('云端附件尚未同步。');
  }

  async receiveFiles(mapping, files) {
    if (!Array.isArray(files) || files.length > chatFileCount) throw new Error('附件列表无效。');
    const received = [];
    for (const file of files) {
      const metadata = normalizeChatFile(file);
      received.push(await this.controller.files.receive(mapping.local_id, metadata, async () => {
        const response = await this.fileRequest(mapping.remote_id, metadata.id);
        const length = response.headers.get('content-length');
        if (!response.ok || !response.body || length !== null && Number(length) !== metadata.size) {
          await response.body?.cancel();
          throw new Error('无法从云端读取附件，请重新发送。');
        }
        return response.body;
      }, this.requestAbort?.signal));
    }
    return received;
  }

  async execute(userId, command) {
    if (!remoteId.test(command.id || '')) throw new Error('远程消息标识无效。');
    if (command.hostId !== undefined && command.hostId !== this.store.hostId) throw new Error('远程任务的运行主机不符。');
    const prior = this.store.command(userId, command.id);
    if (prior?.status === 'done') return {id: command.id, ...(prior.error ? {error: prior.error} : {})};
    this.store.begin(userId, command.id);
    try {
      if (command.kind === 'workspace') {
        if (prior?.status === 'started') throw new Error('上次工作区操作的结果待确认，请查看当前状态后重新操作。');
        if (!this.workspaceAction) throw new Error('工作区操作暂不可用。');
        const mappings = this.store.owned(userId);
        const ownedLocalIds = new Set(mappings.map(item => item.local_id));
        const payload = command.action === 'resource.save' ? {...command.payload,
          sessionId: mappings.find(item => item.remote_id === command.payload.sessionId)?.local_id} : command.payload;
        await this.workspaceAction(command.action, payload, {userId, ownedLocalIds});
      } else {
        if (!remoteId.test(command.sessionId || '')) throw new Error('远程会话无效。');
        let mapping = this.store.owned(userId).find(item => item.remote_id === command.sessionId);
        if (!mapping) {
          // Derive the id before insertion to recover the mapping if the process stops between writes.
          const hex = createHash('sha256').update(`${userId}:${command.sessionId}`).digest('hex');
          const localId = desktopId.test(command.sessionId) && !this.controller.listSessions().some(item => item.id === command.sessionId)
            ? command.sessionId : `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20, 32)}`;
          mapping = this.store.bind(userId, command.sessionId, localId);
        }
        if (!this.controller.listSessions().some(item => item.id === mapping.local_id)) this.controller.createSession({id: mapping.local_id});
        if (command.kind === 'send') {
          const identity = userId.length + command.id.length > 296 ? createHash('sha256').update(userId).digest('hex') : userId;
          const modelId = command.modelId;
          const policy = command.policy === undefined ? undefined : modelPolicy(command.policy, modelId);
          const requested = policy ?? modelPolicy(undefined, modelId);
          if (Object.values(requested).some(row => row.model !== 'auto')) {
            const account = await this.account();
            if (!account.loggedIn) throw new Error('请先登录 SCA 账户。');
            assertAvailable(requested, account);
          }
          const attachments = command.attachments ? await this.receiveFiles(mapping, command.attachments) : undefined;
          this.requestAbort?.signal.throwIfAborted();
          this.controller.send(mapping.local_id, command.text, {dispatchId: `im:${identity}:${command.id}`, modelId, ...(policy && {policy}), attachments});
        } else if (command.kind === 'stop') {
          this.controller.stop(mapping.local_id, command.runId);
        } else throw new Error('远程操作无效。');
      }
      this.store.finish(userId, command.id);
      return {id: command.id};
    } catch (error) {
      const message = error instanceof Error ? error.message.slice(0, 400) : '桌面执行失败，请重新发送。';
      this.store.finish(userId, command.id, message);
      return {id: command.id, error: message};
    }
  }

  invalidate() { this.epoch++; this.requestAbort?.abort(); this.session = undefined; this.acks = []; this.fileReady = undefined; }
  async close() {
    this.closed = true;
    this.invalidate();
    clearInterval(this.timer);
    this.requestAbort?.abort();
    while (this.busy) await new Promise(resolve => setTimeout(resolve, 10));
    this.store.close();
  }
}
