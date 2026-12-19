import { DurableObject } from 'cloudflare:workers';
import { constantTimeEqual, validId, parseJson, validateHello, validateMessage, envelopeError } from './protocol.mjs';
import { validateFeedEdition, validateRelayEnvelope } from './relay-contract.mjs';
import { attachmentIds, filePathPattern, ownsRelayHost, validHostKey, WorkspaceFiles } from './workspace-files.mjs';

const actions = new Set(['feed.prompt', 'feed.generate', 'feed.read', 'feed.react',
  'idea.accept', 'idea.dismiss', 'resource.pin', 'resource.save', 'goal.propose', 'goal.confirm', 'goal.dismiss', 'goal.step']);
const onlineWindow = 25_000;
const encoder = new TextEncoder();

function bounded(value, limit = 160) {
  if (typeof value !== 'string' || !value.trim() || value.length > limit) throw new Error('invalid_input');
  return value.trim();
}

export async function bodyJson(request, maxBytes = 2 * 1024 * 1024) {
  let size = 0;
  const chunks = [];
  for await (const chunk of request.body || []) {
    size += chunk.byteLength;
    if (size > maxBytes) throw new Error('too_large');
    chunks.push(chunk);
  }
  const bytes = new Uint8Array(size);
  let offset = 0;
  for (const chunk of chunks) { bytes.set(chunk, offset); offset += chunk.byteLength; }
  return JSON.parse(new TextDecoder().decode(bytes));
}

export class WorkspaceDO extends DurableObject {
  constructor(ctx, env) {
    super(ctx, env);
    ctx.storage.sql.exec(`
      CREATE TABLE IF NOT EXISTS sessions (id TEXT PRIMARY KEY, title TEXT NOT NULL, updated_at INTEGER NOT NULL, host_id TEXT);
      CREATE TABLE IF NOT EXISTS messages (seq INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT NOT NULL,
        msg_id TEXT UNIQUE NOT NULL, client_msg_id TEXT UNIQUE, sender_kind TEXT NOT NULL,
        kind TEXT NOT NULL, body TEXT NOT NULL, created_at INTEGER NOT NULL);
      CREATE INDEX IF NOT EXISTS messages_session_seq ON messages(session_id,seq);
      CREATE TABLE IF NOT EXISTS commands (id TEXT PRIMARY KEY, session_id TEXT, kind TEXT NOT NULL,
        payload TEXT NOT NULL, created_at INTEGER NOT NULL, done INTEGER NOT NULL DEFAULT 0);
      CREATE TABLE IF NOT EXISTS event_keys (id TEXT PRIMARY KEY);
      CREATE TABLE IF NOT EXISTS metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL);
      CREATE TABLE IF NOT EXISTS command_results (id TEXT PRIMARY KEY, error TEXT);
      CREATE TABLE IF NOT EXISTS relay_hosts (host_id TEXT PRIMARY KEY, seen_at INTEGER NOT NULL);
      CREATE INDEX IF NOT EXISTS relay_hosts_seen_at ON relay_hosts(seen_at);
      CREATE TABLE IF NOT EXISTS official_hosts (host_id TEXT PRIMARY KEY);
      CREATE TABLE IF NOT EXISTS command_hosts (command_id TEXT PRIMARY KEY, host_id TEXT NOT NULL);
      CREATE TABLE IF NOT EXISTS main_run_hosts (run_id TEXT PRIMARY KEY, host_id TEXT NOT NULL);
      CREATE TABLE IF NOT EXISTS problem_reports (id TEXT PRIMARY KEY, user_id TEXT NOT NULL, description TEXT NOT NULL,
        platform TEXT NOT NULL, app_version TEXT NOT NULL, session_id TEXT, diagnostics TEXT NOT NULL, created_at INTEGER NOT NULL);
      CREATE INDEX IF NOT EXISTS problem_reports_user_created ON problem_reports(user_id,created_at DESC);
    `);
    this.files = new WorkspaceFiles(ctx.storage.sql, env.FILES);
    const legacyHost = this.get('relay_host');
    const legacySeen = this.get('relay_seen', 0);
    if (validId(legacyHost) && Number.isFinite(legacySeen) && legacySeen > 0) {
      ctx.storage.sql.exec(`INSERT INTO relay_hosts(host_id,seen_at) VALUES(?,?)
        ON CONFLICT(host_id) DO UPDATE SET seen_at=MAX(relay_hosts.seen_at,excluded.seen_at)`, legacyHost, legacySeen);
    }
    if (!this.get('multi_host_migration_complete')) {
      ctx.storage.transactionSync(() => {
        const owner = ctx.storage.sql.exec("SELECT host_id FROM sessions WHERE id='main'").toArray()[0]?.host_id;
        if (owner) {
          ctx.storage.sql.exec(`INSERT OR IGNORE INTO command_hosts SELECT id,? FROM commands WHERE session_id='main'`, owner);
          ctx.storage.sql.exec(`INSERT OR IGNORE INTO main_run_hosts
            SELECT json_extract(body,'$.event.runId'),? FROM messages
            WHERE session_id='main' AND kind='runtime' AND json_type(body,'$.event.runId')='text'`, owner);
        }
        this.put('multi_host_migration_complete', true);
      });
    }
  }

  get(key, fallback = null) {
    const row = this.ctx.storage.sql.exec('SELECT value FROM metadata WHERE key=?', key).toArray()[0];
    return row ? JSON.parse(row.value) : fallback;
  }

  put(key, value) {
    this.ctx.storage.sql.exec('INSERT INTO metadata VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value', key, JSON.stringify(value));
  }

  online() {
    return this.ctx.storage.sql.exec('SELECT 1 FROM relay_hosts WHERE seen_at>? LIMIT 1', Date.now() - onlineWindow).toArray().length > 0;
  }

  hostOnline(hostId) {
    if (!hostId) return false;
    const row = this.ctx.storage.sql.exec('SELECT seen_at FROM relay_hosts WHERE host_id=?', hostId).toArray()[0];
    return Boolean(row && Date.now() - row.seen_at < onlineWindow);
  }

  defaultHost() {
    const selected = this.get('default_host');
    if (selected) return selected;
    const legacy = this.ctx.storage.sql.exec("SELECT host_id FROM sessions WHERE id='main'").one().host_id;
    if (legacy) return legacy;
    return this.ctx.storage.sql.exec(`SELECT relay_hosts.host_id FROM relay_hosts
      LEFT JOIN official_hosts USING (host_id) WHERE official_hosts.host_id IS NULL
      ORDER BY relay_hosts.rowid LIMIT 1`).toArray()[0]?.host_id ?? null;
  }

  hosts() {
    const defaultHostId = this.defaultHost();
    const hosts = this.ctx.storage.sql.exec(`SELECT relay_hosts.host_id, relay_hosts.seen_at,
      official_hosts.host_id IS NOT NULL AS official FROM relay_hosts LEFT JOIN official_hosts USING (host_id)
      ORDER BY official, relay_hosts.rowid`).toArray().map(row => ({
      id: row.host_id, kind: row.official ? 'official-vps' : 'desktop',
      online: Date.now() - row.seen_at < onlineWindow,
      lastSeenAt: new Date(row.seen_at).toISOString(),
    }));
    return {defaultHostId, hosts};
  }

  sharedResources(defaultHost, primary) {
    const index = new Map();
    const include = (host, resources) => {
      for (const item of resources || []) {
        if (validId(item?.id) && !index.has(item.id)) index.set(item.id, {...item, hostId: host});
      }
    };
    include(defaultHost, primary);
    const otherHosts = this.ctx.storage.sql.exec('SELECT host_id FROM relay_hosts WHERE host_id IS NOT ? ORDER BY seen_at DESC LIMIT 15', defaultHost);
    for (const {host_id: host} of otherHosts) include(host, this.get('workspace_host:' + host)?.resources);
    return [...index.values()].sort((a, b) =>
      Number(Boolean(b.pinned)) - Number(Boolean(a.pinned)) || String(b.updatedAt || '').localeCompare(String(a.updatedAt || ''))).slice(0, 100);
  }

  workspace(defaultHost) {
    const legacyHost = this.get('workspace_legacy_host') ?? this.get('relay_host');
    const empty = {feed: {editions: [], preferences: {prompt: ''}}, ideas: [], resources: [], goals: []};
    const own = this.get('workspace_host:' + defaultHost, defaultHost === legacyHost || !defaultHost ? this.get('workspace', empty) : empty);
    const files = this.files.resources();
    const fileIds = new Set(files.map(item => item.id));
    const resources = this.sharedResources(defaultHost, own.resources).filter(item => !fileIds.has(item.id));
    resources.push(...files);
    return {...own, resources: resources.sort((a, b) =>
      Number(Boolean(b.pinned)) - Number(Boolean(a.pinned)) ||
      String(b.updatedAt || '').localeCompare(String(a.updatedAt || ''))).slice(0, 100),
      actions: this.actionHistory(), relayOnline: this.hostOnline(defaultHost)};
  }

  workspaceActionHost(action, payload) {
    const host = this.defaultHost();
    if (action === 'resource.pin') return this.workspace(host).resources.find(item => item.id === payload.id)?.hostId ?? host;
    if (action === 'resource.save' && validId(payload.sessionId) && validId(payload.messageId)) {
      const source = this.ctx.storage.sql.exec(`SELECT json_extract(body,'$.event.hostId') AS host_id
        FROM messages WHERE session_id=? AND kind='runtime' AND json_extract(body,'$.event.messageId')=?
        ORDER BY seq DESC LIMIT 1`, payload.sessionId, payload.messageId).toArray()[0];
      return source?.host_id ?? this.ctx.storage.sql.exec('SELECT host_id FROM sessions WHERE id=?', payload.sessionId)
        .toArray()[0]?.host_id ?? host;
    }
    return host;
  }

  actionStatus(row) {
    const {action, payload} = JSON.parse(row.payload);
    return {id: row.id, action, ...(validId(payload?.id) ? {targetId: payload.id} : {}),
      status: row.done ? (row.error ? 'failed' : 'completed') : 'queued',
      ...(row.error ? {error: row.error} : {}), createdAt: row.created_at};
  }

  actionHistory() {
    return this.ctx.storage.sql.exec(`SELECT commands.*,command_results.error FROM commands
      LEFT JOIN command_results ON commands.id=command_results.id WHERE kind='workspace'
      ORDER BY created_at DESC,commands.rowid DESC LIMIT 32`).toArray().map(row => this.actionStatus(row));
  }

  sessions() {
    this.ensureMain();
    const defaultHost = this.defaultHost();
    // Read one consistent online snapshot, even when many sessions share one host.
    const hosts = this.ctx.storage.sql.exec('SELECT host_id FROM relay_hosts WHERE seen_at>?', Date.now() - onlineWindow);
    const online = new Set(Array.from(hosts, row => row.host_id));
    return this.ctx.storage.sql.exec("SELECT id, title, updated_at, host_id FROM sessions ORDER BY CASE WHEN id='main' THEN 0 ELSE 1 END, updated_at DESC,id").toArray()
      .map(row => ({id: row.id, title: row.title, updatedAt: new Date(row.updated_at).toISOString(),
        hostAvailable: row.id === 'main' ? online.has(defaultHost) :
          !row.host_id || !online.size || online.has(row.host_id)}));
  }

  ensureSession(sessionId, title = '新的对话', hostId = null) {
    if (!validId(sessionId)) throw new Error('invalid_session');
    this.ctx.storage.sql.exec('INSERT OR IGNORE INTO sessions VALUES(?,?,?,?)', sessionId, bounded(title), Date.now(), hostId);
  }

  ensureMain() { this.ensureSession('main', '主对话'); }

  sessionHost(sessionId) {
    return this.ctx.storage.sql.exec('SELECT host_id FROM sessions WHERE id=?', sessionId).toArray()[0]?.host_id;
  }

  isOfficial(hostId) {
    return Boolean(this.ctx.storage.sql.exec('SELECT 1 FROM official_hosts WHERE host_id=?', hostId).toArray().length);
  }

  requestFile(request, url, id) {
    const userId = request.headers.get('x-ming-authenticated-user');
    const role = request.headers.get('x-ming-role');
    const sessionId = url.searchParams.get('session_id');
    const requestedHost = url.searchParams.get('host_id');
    if (!validId(userId) || userId === 'legacy' || !['relay', 'user'].includes(role)) {
      return Response.json({error: 'unauthorized'}, {status: 401});
    }
    if (!validId(sessionId) || requestedHost !== null && !validId(requestedHost)) throw new Error('invalid_attachment');
    const isUpload = request.method === 'POST';
    const assigned = this.sessionHost(sessionId);
    const row = !isUpload ? this.files.row(id) : null;
    if (sessionId === 'main') this.ensureMain();
    if (role === 'relay') {
      if (!requestedHost || !ownsRelayHost({requestedHost, ticketHost: request.headers.get('x-ming-official-host'),
        official: this.isOfficial(requestedHost), registered: this.get('relay_file_key:' + requestedHost),
        key: request.headers.get('x-ming-host-key')}) ||
        sessionId !== 'main' && (this.isOfficial(requestedHost) || assigned && assigned !== requestedHost)) {
        return Response.json({error: 'forbidden'}, {status: 403});
      }
    } else if (isUpload) {
      // A user upload and the following command must target a registered execution host.
      const selected = sessionId === 'main' ? this.defaultHost() : assigned ??
        (this.ctx.storage.sql.exec('SELECT 1 FROM sessions WHERE id=?', sessionId).toArray().length ? this.defaultHost() : null);
      if (!selected || requestedHost && requestedHost !== selected || sessionId !== 'main' && this.isOfficial(selected)) {
        return Response.json({error: 'host_unavailable', message: '请先为这个会话关联桌面主机。'}, {status: 409});
      }
      return this.files.request(request, {id, sessionId, hostId: selected, userId, role});
    }
    const hostId = requestedHost ?? row?.host_id;
    if (!hostId) return Response.json({error: 'file_not_found'}, {status: 404});
    return this.files.request(request, {id, sessionId, hostId, userId, role});
  }

  async fetch(request) {
    try {
      const url = new URL(request.url);
      const sessionId = url.searchParams.get('session');
      const file = filePathPattern.exec(url.pathname);
      if (file) return await this.requestFile(request, url, file[1]);
      if (url.pathname === '/ws') return this.openSocket(request, sessionId);
      if (url.pathname === '/api/hosts') {
        this.ensureMain();
        if (request.method === 'GET') return Response.json(this.hosts(), {headers: {'Cache-Control': 'no-store'}});
        if (request.method === 'PUT') {
          if (request.headers.get('x-ming-role') === 'relay') return Response.json({error: 'forbidden'}, {status: 403});
          const {hostId} = await bodyJson(request, 1024);
          if (!validId(hostId)) throw new Error('invalid_input');
          if (!this.ctx.storage.sql.exec('SELECT 1 FROM relay_hosts WHERE host_id=?', hostId).toArray().length) {
            return Response.json({error: 'host_not_found'}, {status: 404});
          }
          this.put('default_host', hostId);
          const hosts = this.hosts();
          this.broadcast({type: 'hosts', ...hosts});
          this.broadcast({type: 'sessions', items: this.sessions()});
          this.broadcast({type: 'workspace'});
          return Response.json(hosts, {headers: {'Cache-Control': 'no-store'}});
        }
      }
      if (url.pathname === '/api/sessions') {
        if (request.method === 'GET') {
          this.ensureMain();
          return Response.json({sessions: this.sessions(), relayOnline: this.hostOnline(this.defaultHost())});
        }
        if (request.method === 'POST') {
          const input = await bodyJson(request, 1024);
          const id = crypto.randomUUID();
          this.ensureSession(id, input.title || '新的对话');
          this.broadcast({type: 'sessions', items: this.sessions()});
          return Response.json(this.sessions().find(item => item.id === id), {status: 201});
        }
      }
      if (url.pathname === '/api/history' && request.method === 'GET') {
        if (!validId(sessionId)) throw new Error('invalid_session');
        if (sessionId === 'main') this.ensureMain();
        const after = Number(url.searchParams.get('after') || 0);
        const limit = Number(url.searchParams.get('limit') || 100);
        if (!Number.isSafeInteger(after) || after < 0 || !Number.isSafeInteger(limit) || limit < 1 || limit > 200) throw new Error('invalid_input');
        const messages = [];
        let bytes = 0;
        let hasMore = false;
        for (const row of this.ctx.storage.sql.exec('SELECT * FROM messages WHERE session_id=? AND seq>? ORDER BY seq LIMIT ?', sessionId, after, limit + 1)) {
          bytes += encoder.encode(row.body).byteLength;
          if (messages.length === limit || messages.length && bytes > 1024 * 1024) { hasMore = true; break; }
          messages.push(this.publicMessage(row));
        }
        return Response.json({messages, next_seq: messages.at(-1)?.seq ?? after, has_more: hasMore});
      }
      if (url.pathname === '/api/workspace' && request.method === 'GET') {
        this.ensureMain();
        return Response.json(this.workspace(this.defaultHost()));
      }
      if (url.pathname === '/api/feedback' && request.method === 'POST') {
        const value = await bodyJson(request, 12 * 1024);
        if (typeof value.description !== 'string' || !value.description.trim() || value.description.length > 4000 ||
            typeof value.platform !== 'string' || !['windows', 'darwin', 'linux', 'web', 'android'].includes(value.platform) ||
            typeof value.appVersion !== 'string' || value.appVersion.length > 80 ||
            value.sessionId !== undefined && value.sessionId !== null && !validId(value.sessionId) ||
            value.diagnostics !== undefined && (!value.diagnostics || typeof value.diagnostics !== 'object' || Array.isArray(value.diagnostics))) {
          throw new Error('invalid_input');
        }
        const allowedDiagnosticKeys = new Set(['hostOnline', 'appVersion', 'screen', 'locale', 'osVersion']);
        const diagnostics = Object.fromEntries(Object.entries(value.diagnostics || {}).filter(([key, item]) =>
          allowedDiagnosticKeys.has(key) && (typeof item === 'string' && item.length <= 120 || typeof item === 'boolean')));
        const id = crypto.randomUUID();
        const createdAt = Date.now();
        const userId = request.headers.get('x-ming-authenticated-user');
        if (!userId || userId === 'legacy') return Response.json({error: 'unauthorized'}, {status: 401});
        this.ctx.storage.sql.exec('INSERT INTO problem_reports VALUES(?,?,?,?,?,?,?,?)', id, userId, value.description.trim(),
          value.platform, value.appVersion, value.sessionId || null, JSON.stringify(diagnostics), createdAt);
        return Response.json({id, createdAt}, {status: 201, headers: {'Cache-Control': 'no-store'}});
      }
      if (url.pathname === '/api/workspace/action' && request.method === 'POST') {
        const value = await bodyJson(request, 16 * 1024);
        if (!actions.has(value.action) || !value.payload || typeof value.payload !== 'object' || Array.isArray(value.payload)) throw new Error('invalid_input');
        const commandId = value.client_msg_id || value.id || crypto.randomUUID();
        if (!validId(commandId)) throw new Error('invalid_input');
        this.ensureMain();
        const hostId = this.workspaceActionHost(value.action, value.payload);
        this.ctx.storage.transactionSync(() =>
          this.enqueue(commandId, null, 'workspace', {action: value.action, payload: value.payload}, hostId));
        const action = this.actionHistory().find(item => item.id === commandId) || {id: commandId, status: 'queued'};
        this.broadcast({type: 'workspace_action', ...action});
        return Response.json(action, {status: 202});
      }
      if (url.pathname === '/api/relay/sync' && request.method === 'POST') {
        if (request.headers.get('x-ming-role') !== 'relay') return Response.json({error: 'forbidden'}, {status: 403});
        const value = await bodyJson(request);
        return this.sync(value, request.headers.get('x-ming-official-host'));
      }
      return Response.json({error: 'not_found'}, {status: 404});
    } catch (error) {
      return Response.json({error: error.message === 'too_large' ? 'too_large' : 'invalid_input'}, {status: error.message === 'too_large' ? 413 : 400});
    }
  }

  openSocket(request, sessionId) {
    if (sessionId === 'main') this.ensureMain();
    else this.ensureSession(sessionId);
    const [client, server] = Object.values(new WebSocketPair());
    this.ctx.acceptWebSocket(server);
    server.serializeAttachment({sessionId, authenticated: false,
      expiresAt: Number(request.headers.get('x-ming-expires-at')) || 0});
    server.send(JSON.stringify({type: 'ready'}));
    return new Response(null, {status: 101, webSocket: client});
  }

  async webSocketMessage(socket, raw) {
    let messageId;
    try {
      const attachment = socket.deserializeAttachment();
      if (!attachment || attachment.expiresAt && attachment.expiresAt * 1000 <= Date.now()) {
        socket.close(4401, 'session expired');
        return;
      }
      const value = parseJson(typeof raw === 'string' ? raw : new TextDecoder().decode(raw));
      if (!attachment.authenticated) {
        // A user-controlled hello can never upgrade the server-assigned role.
        if (value?.role) throw new Error('unauthorized');
        const hello = validateHello(value);
        socket.serializeAttachment({...attachment, authenticated: true});
        const last = this.ctx.storage.sql.exec('SELECT COALESCE(MAX(seq),0) AS seq FROM messages WHERE session_id=?', attachment.sessionId).one().seq;
        const selected = attachment.sessionId === 'main' ? this.defaultHost() : null;
        socket.send(JSON.stringify({type: 'welcome', last_seq: last, relay_online: attachment.sessionId === 'main' ?
          this.hostOnline(selected) : this.online(),
          ...(attachment.sessionId === 'main' ? this.hosts() : {})}));
        const rows = this.ctx.storage.sql.exec('SELECT * FROM messages WHERE session_id=? AND seq>? ORDER BY seq LIMIT 200', attachment.sessionId, hello.sinceSeq).toArray();
        for (const row of rows) this.deliver(socket, row);
        return;
      }
      if (value.type === 'ack') return;
      if (value.type === 'stop') {
        if (!validId(value.client_msg_id) || value.run_id !== undefined && !validId(value.run_id)) throw new Error('invalid_input');
        const hostId = attachment.sessionId === 'main' ? this.stopHost(value.run_id) : null;
        if (this.rejectWrongHost(socket, attachment.sessionId, value.client_msg_id, hostId)) return;
        this.ctx.storage.transactionSync(() =>
          this.enqueue(value.client_msg_id, attachment.sessionId, 'stop', {runId: value.run_id}, hostId));
        return;
      }
      const message = validateMessage(value);
      messageId = message.clientMsgId;
      const existing = this.ctx.storage.sql.exec('SELECT * FROM messages WHERE client_msg_id=?', message.clientMsgId).toArray()[0];
      const payload = {text: message.body, ...(message.policy && {policy: message.policy}), ...(message.modelId !== undefined && {modelId: message.modelId})};
      const ids = value.attachments === undefined ? [] : attachmentIds(value.attachments);
      if (existing) {
        if (ids.length) payload.attachments = this.files.resolve(ids, attachment.sessionId, null, 'user');
        if (existing.session_id !== attachment.sessionId || existing.body !== JSON.stringify(payload)) throw new Error('invalid_input');
        this.deliver(socket, existing);
        return;
      }
      let hostId = attachment.sessionId === 'main' ? this.defaultHost() : null;
      if (ids.length) {
        // Upload authorizes the destination. A later default-host switch cannot
        // redirect a queued file message to a different machine.
        hostId = this.files.resolve([ids[0]], attachment.sessionId, null, 'user')[0].hostId;
        const assignedHost = attachment.sessionId === 'main' ? null : this.sessionHost(attachment.sessionId);
        if (assignedHost && assignedHost !== hostId) throw new Error('invalid_attachment');
        payload.attachments = this.files.resolve(ids, attachment.sessionId, hostId, 'user');
      } else if (this.rejectWrongHost(socket, attachment.sessionId, message.clientMsgId, hostId)) return;
      if (value.expected_host_id !== undefined &&
          (!validId(value.expected_host_id) || value.expected_host_id !== hostId)) {
        socket.send(JSON.stringify({type: 'error', code: 'host_changed', client_msg_id: message.clientMsgId,
          message: '运行主机已变更，请切回原主机后重试。'}));
        return;
      }
      this.ctx.storage.transactionSync(() => {
        this.insertMessage(attachment.sessionId, 'user', 'text', payload, message.clientMsgId);
        this.enqueue(message.clientMsgId, attachment.sessionId, 'send', payload, hostId);
        if (payload.attachments) {
          this.files.publish(payload.attachments);
          if (attachment.sessionId !== 'main') this.ctx.storage.sql.exec(
            'UPDATE sessions SET host_id=? WHERE id=? AND host_id IS NULL', hostId, attachment.sessionId);
        }
        this.ctx.storage.sql.exec("UPDATE sessions SET title=CASE WHEN title IN ('新的对话','新会话') THEN ? ELSE title END, updated_at=? WHERE id=?",
          message.body.replace(/\s+/gu, ' ').slice(0, 64), Date.now(), attachment.sessionId);
      });
      const row = this.ctx.storage.sql.exec('SELECT * FROM messages WHERE client_msg_id=?', message.clientMsgId).one();
      this.broadcastRow(row);
      this.broadcast({type: 'sessions', items: this.sessions()});
      if (payload.attachments) this.broadcast({type: 'workspace'});
    } catch (error) {
      if (error.message === 'invalid_attachment') socket.send(JSON.stringify({type: 'error', code: 'invalid_attachment',
        client_msg_id: messageId, message: '附件尚未上传，或归属其他会话或主机。请切回原主机后重试。'}));
      else socket.send(envelopeError('invalid_message', '消息格式无效。'));
    }
  }

  stopHost(runId) {
    if (runId) {
      const run = this.ctx.storage.sql.exec('SELECT host_id FROM main_run_hosts WHERE run_id=?', runId).toArray()[0];
      if (run) return run.host_id;
    }
    const latest = this.ctx.storage.sql.exec(`SELECT host_id FROM commands JOIN command_hosts ON command_id=id
      WHERE session_id='main' AND kind='send' ORDER BY created_at DESC,commands.rowid DESC LIMIT 1`).toArray()[0];
    return latest?.host_id ?? this.defaultHost();
  }

  rejectWrongHost(socket, sessionId, clientMsgId, hostId) {
    const {host_id: assignedHost} = this.ctx.storage.sql.exec('SELECT host_id FROM sessions WHERE id=?', sessionId).one();
    if (sessionId === 'main' ? this.hostOnline(hostId) :
      !assignedHost || !this.online() || this.hostOnline(assignedHost)) return false;
    socket.send(JSON.stringify({type: 'error', code: 'host_unavailable', client_msg_id: clientMsgId,
      message: sessionId === 'main' ? '运行主机离线。请连接该主机，或选择另一台在线主机后发送。' :
        '此会话保存在另一台桌面。原主机连接后可以续聊。'}));
    return true;
  }

  enqueue(id, sessionId, kind, payload, hostId) {
    const existing = this.ctx.storage.sql.exec('SELECT * FROM commands WHERE id=?', id).toArray()[0];
    if (existing && (existing.session_id !== sessionId || existing.kind !== kind || existing.payload !== JSON.stringify(payload))) throw new Error('invalid_input');
    this.ctx.storage.sql.exec('INSERT OR IGNORE INTO commands(id,session_id,kind,payload,created_at) VALUES(?,?,?,?,?)', id, sessionId, kind, JSON.stringify(payload), Date.now());
    if (hostId && !existing) this.ctx.storage.sql.exec('INSERT INTO command_hosts VALUES(?,?)', id, hostId);
  }

  insertMessage(sessionId, senderKind, kind, body, clientId = null) {
    const msgId = crypto.randomUUID();
    this.ctx.storage.sql.exec('INSERT INTO messages(session_id,msg_id,client_msg_id,sender_kind,kind,body,created_at) VALUES(?,?,?,?,?,?,?)',
      sessionId, msgId, clientId, senderKind, kind, JSON.stringify(body), Date.now());
    return this.ctx.storage.sql.exec('SELECT * FROM messages WHERE msg_id=?', msgId).one();
  }

  sync(value, officialHost) {
    if (!validId(value.hostId) || !Array.isArray(value.events) || value.events.length > 200 || !Array.isArray(value.acks) || value.acks.length > 100) throw new Error('invalid_input');
    if (officialHost && officialHost !== value.hostId || !officialHost &&
      this.ctx.storage.sql.exec('SELECT 1 FROM official_hosts WHERE host_id=?', value.hostId).toArray().length) {
      return Response.json({error: 'forbidden'}, {status: 403});
    }
    const fileKey = 'relay_file_key:' + value.hostId;
    const registeredFileKey = this.get(fileKey);
    if (value.hostKey !== undefined && !validHostKey(value.hostKey)) throw new Error('invalid_input');
    if (!officialHost && registeredFileKey && !constantTimeEqual(registeredFileKey, value.hostKey)) {
      return Response.json({error: 'forbidden'}, {status: 403});
    }
    const sessions = validateRelayEnvelope({type: 'sessions', items: value.sessions}).items;
    const events = value.events.map(event => validateRelayEnvelope({type: 'event', event}).event);
    if (officialHost && (sessions.some(item => item.id !== 'main') || events.some(event => event.sessionId !== 'main'))) {
      return Response.json({error: 'forbidden'}, {status: 403});
    }
    const wasOnline = this.online();
    const previousSessions = JSON.stringify(this.sessions());
    const previousHosts = this.hosts();
    const syncTime = Date.now();
    let workspaceChanged = false;
    const rows = [];
    const actionResults = [];
    let commands;
    this.ctx.storage.transactionSync(() => {
      if (officialHost) this.ctx.storage.sql.exec('INSERT OR IGNORE INTO official_hosts VALUES(?)', officialHost);
      else if (value.hostKey && !registeredFileKey) this.put(fileKey, value.hostKey);
      this.ctx.storage.sql.exec(`INSERT INTO relay_hosts(host_id,seen_at) VALUES(?,?)
        ON CONFLICT(host_id) DO UPDATE SET seen_at=excluded.seen_at`, value.hostId, syncTime);
      for (const item of sessions) {
        if (item.id === 'main') continue;
        const existing = this.ctx.storage.sql.exec('SELECT host_id FROM sessions WHERE id=?', item.id).toArray()[0];
        if (existing?.host_id && existing.host_id !== value.hostId) continue;
        this.ensureSession(item.id, item.title, value.hostId);
        this.ctx.storage.sql.exec('UPDATE sessions SET title=?, host_id=? WHERE id=?', item.title, value.hostId, item.id);
      }
      for (const event of events) {
        const session = this.ctx.storage.sql.exec('SELECT host_id FROM sessions WHERE id=?', event.sessionId).toArray()[0];
        if (event.sessionId === 'main') {
          const existing = this.ctx.storage.sql.exec('SELECT host_id FROM main_run_hosts WHERE run_id=?', event.runId).toArray()[0];
          const target = event.kind === 'user' && validId(event.clientMsgId) ?
            this.ctx.storage.sql.exec('SELECT host_id FROM command_hosts WHERE command_id=?', event.clientMsgId).toArray()[0] : null;
          if (existing && existing.host_id !== value.hostId || target && target.host_id !== value.hostId) throw new Error('invalid_input');
          this.ctx.storage.sql.exec('INSERT OR IGNORE INTO main_run_hosts VALUES(?,?)', event.runId, value.hostId);
        } else {
          if (!session || session.host_id && session.host_id !== value.hostId) throw new Error('invalid_input');
          if (!session.host_id) this.ctx.storage.sql.exec('UPDATE sessions SET host_id=? WHERE id=? AND host_id IS NULL', value.hostId, event.sessionId);
        }
        const key = `${value.hostId}:${event.sessionId}:${event.seq}`;
        if (this.ctx.storage.sql.exec('SELECT 1 FROM event_keys WHERE id=?', key).toArray().length) continue;
        this.ctx.storage.sql.exec('INSERT INTO event_keys VALUES(?)', key);
        if (event.kind === 'user' && validId(event.clientMsgId) && this.ctx.storage.sql.exec(
          'SELECT 1 FROM messages WHERE session_id=? AND client_msg_id=?', event.sessionId, event.clientMsgId).toArray().length) {
          // The chat bubble already exists. Keep the host's run ID so clients can
          // show progress and stop the run before the first model token arrives.
          const start = {kind: 'start', sessionId: event.sessionId, seq: event.seq, runId: event.runId,
            hostId: value.hostId, clientMsgId: event.clientMsgId, hasFiles: Boolean(event.attachments?.length),
            ...(event.status === 'queued' && {status: 'queued'})};
          rows.push(this.insertMessage(event.sessionId, 'assistant', 'runtime', {event: start}));
          continue;
        }
        const publicEvent = event.sessionId === 'main' ? {...event, hostId: value.hostId} : {...event};
        if (event.kind === 'file') {
          const files = this.files.resolve([event.attachment?.id], event.sessionId, value.hostId, 'relay');
          publicEvent.attachment = files[0];
          this.files.publish(files, syncTime);
          workspaceChanged = true;
        } else if (event.kind === 'user' && event.attachments !== undefined) {
          if (!Array.isArray(event.attachments)) throw new Error('invalid_attachment');
          publicEvent.attachments = this.files.resolve(event.attachments.map(item => item?.id), event.sessionId, value.hostId);
          this.files.publish(publicEvent.attachments, syncTime);
          workspaceChanged = true;
        }
        const row = this.insertMessage(event.sessionId, event.kind === 'user' ? 'user' : 'assistant', 'runtime', {event: publicEvent});
        rows.push(row);
        this.ctx.storage.sql.exec('UPDATE sessions SET updated_at=? WHERE id=?', Date.now(), event.sessionId);
      }
      for (const ack of value.acks) {
        if (!validId(ack.id)) throw new Error('invalid_input');
        const command = this.ctx.storage.sql.exec('SELECT * FROM commands WHERE id=? AND done=0', ack.id).toArray()[0];
        if (!command) continue;
        const pinned = this.ctx.storage.sql.exec('SELECT host_id FROM command_hosts WHERE command_id=?', ack.id).toArray()[0]?.host_id;
        if (pinned) {
          if (pinned !== value.hostId) continue;
        } else if (command.session_id === 'main' || command.session_id === null) {
          continue;
        } else {
          const session = this.ctx.storage.sql.exec('SELECT host_id FROM sessions WHERE id=?', command.session_id).toArray()[0];
          if (!session || session.host_id && session.host_id !== value.hostId) continue;
          if (!session.host_id) this.ctx.storage.sql.exec('UPDATE sessions SET host_id=? WHERE id=? AND host_id IS NULL', value.hostId, command.session_id);
        }
        this.ctx.storage.sql.exec('UPDATE commands SET done=1 WHERE id=?', ack.id);
        const error = ack.error ? String(ack.error).slice(0, 500) : null;
        this.ctx.storage.sql.exec('INSERT OR REPLACE INTO command_results VALUES(?,?)', ack.id, error);
        if (command.kind === 'workspace') actionResults.push(this.actionStatus({...command, done: 1, error}));
        if (ack.error && command.session_id) rows.push(this.insertMessage(command.session_id, 'assistant', 'text', {text: String(ack.error).slice(0, 500)}));
      }
      if (value.workspace) {
        if (!value.workspace.feed || !Array.isArray(value.workspace.feed.editions) || !Array.isArray(value.workspace.ideas) ||
            !Array.isArray(value.workspace.resources) || value.workspace.goals !== undefined && !Array.isArray(value.workspace.goals)) throw new Error('invalid_input');
        if (value.workspace.feed.editions.length > 100) throw new Error('invalid_feed');
        for (const edition of value.workspace.feed.editions) validateFeedEdition(edition);
        const key = 'workspace_host:' + value.hostId;
        if (JSON.stringify(value.workspace) !== JSON.stringify(this.get(key))) {
          this.put(key, value.workspace);
          workspaceChanged = true;
        }
      }
      const defaultHost = this.defaultHost();
      if (defaultHost && this.get('workspace') && !this.get('workspace_legacy_host')) this.put('workspace_legacy_host', defaultHost);
      commands = this.ctx.storage.sql.exec(`SELECT commands.*, command_hosts.host_id AS pinned_host FROM commands
        LEFT JOIN sessions ON commands.session_id=sessions.id
        LEFT JOIN command_hosts ON command_hosts.command_id=commands.id
        WHERE done=0 AND (
          command_hosts.host_id=? OR (command_hosts.host_id IS NULL AND (
            (?=0 AND commands.session_id IS NOT NULL AND commands.session_id!='main' AND (sessions.host_id IS NULL OR sessions.host_id=?)) OR
            ((commands.session_id='main' OR commands.session_id IS NULL) AND ?=?)
          ))
        ) ORDER BY commands.created_at,commands.rowid LIMIT 32`, value.hostId, Number(Boolean(officialHost)),
      value.hostId, value.hostId, defaultHost).toArray();
      for (const command of commands) {
        if (command.pinned_host) continue;
        if (command.session_id === 'main' || command.session_id === null) {
          this.ctx.storage.sql.exec('INSERT INTO command_hosts VALUES(?,?)', command.id, value.hostId);
        } else {
          this.ctx.storage.sql.exec('UPDATE sessions SET host_id=? WHERE id=? AND host_id IS NULL', value.hostId, command.session_id);
        }
      }
    });
    for (const row of rows) this.broadcastRow(row);
    for (const action of actionResults) this.broadcast({type: 'workspace_action', ...action});
    if (!wasOnline) this.broadcast({type: 'presence', role: 'relay', state: 'online'});
    const currentSessions = this.sessions();
    if (JSON.stringify(currentSessions) !== previousSessions) this.broadcast({type: 'sessions', items: currentSessions});
    const hosts = this.hosts();
    const presence = value => JSON.stringify([value.defaultHostId, value.hosts.map(({id, kind, online}) => [id, kind, online])]);
    if (presence(hosts) !== presence(previousHosts)) this.broadcast({type: 'hosts', ...hosts});
    if (workspaceChanged) this.broadcast({type: 'workspace'});
    return Response.json({attachmentStorage: Boolean(this.files.bucket), commands: commands.map(row => ({id: row.id, sessionId: row.session_id, kind: row.kind,
      ...JSON.parse(row.payload), ...((row.pinned_host || row.session_id === 'main') && {hostId: value.hostId})}))});
  }

  publicMessage(row) {
    return {seq: row.seq, session_id: row.session_id, msg_id: row.msg_id, client_msg_id: row.client_msg_id,
      sender: {kind: row.sender_kind, id: row.sender_kind}, kind: row.kind, body: JSON.parse(row.body), created_at: row.created_at};
  }

  deliver(socket, row) {
    const message = this.publicMessage(row);
    if (message.kind === 'runtime') socket.send(JSON.stringify({type: 'runtime', ...message, event: message.body.event}));
    else socket.send(JSON.stringify({type: 'msg', ...message}));
  }

  broadcastRow(row) {
    for (const socket of this.sockets(row.session_id)) { try { this.deliver(socket, row); } catch { socket.close(1011); } }
  }

  sockets(sessionId) {
    return this.ctx.getWebSockets().filter(socket => {
      const attachment = socket.deserializeAttachment();
      if (!attachment?.authenticated) return false;
      if (attachment.expiresAt && attachment.expiresAt * 1000 <= Date.now()) { socket.close(4401, 'session expired'); return false; }
      return !sessionId || attachment.sessionId === sessionId;
    });
  }

  broadcast(value) {
    for (const socket of this.sockets()) { try { socket.send(JSON.stringify(value)); } catch { socket.close(1011); } }
  }
}
