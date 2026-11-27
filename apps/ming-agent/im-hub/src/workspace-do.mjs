import { DurableObject } from 'cloudflare:workers';
import { validId, parseJson, validateHello, validateMessage, envelopeError } from './protocol.mjs';
import { validateRelayEnvelope } from './relay-contract.mjs';

const actions = new Set(['feed.prompt', 'feed.generate', 'feed.read', 'feed.react',
  'idea.accept', 'idea.dismiss', 'resource.pin', 'resource.save']);
const onlineWindow = 25_000;
const encoder = new TextEncoder();

function bounded(value, limit = 160) {
  if (typeof value !== 'string' || !value.trim() || value.length > limit) throw new Error('invalid_input');
  return value.trim();
}

async function bodyJson(request, maxBytes = 2 * 1024 * 1024) {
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
    `);
  }

  get(key, fallback = null) {
    const row = this.ctx.storage.sql.exec('SELECT value FROM metadata WHERE key=?', key).toArray()[0];
    return row ? JSON.parse(row.value) : fallback;
  }

  put(key, value) {
    this.ctx.storage.sql.exec('INSERT INTO metadata VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value', key, JSON.stringify(value));
  }

  online() { return Date.now() - this.get('relay_seen', 0) < onlineWindow; }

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
    const host = this.get('relay_host');
    return this.ctx.storage.sql.exec("SELECT * FROM sessions ORDER BY CASE WHEN id='main' THEN 0 ELSE 1 END, updated_at DESC,id").toArray()
      .map(row => ({id: row.id, title: row.title, updatedAt: new Date(row.updated_at).toISOString(),
        hostAvailable: !row.host_id || !host || row.host_id === host}));
  }

  ensureSession(sessionId, title = '新的对话', hostId = null) {
    if (!validId(sessionId)) throw new Error('invalid_session');
    this.ctx.storage.sql.exec('INSERT OR IGNORE INTO sessions VALUES(?,?,?,?)', sessionId, bounded(title), Date.now(), hostId);
  }

  ensureMain() { this.ensureSession('main', '主对话'); }

  async fetch(request) {
    try {
      const url = new URL(request.url);
      const sessionId = url.searchParams.get('session');
      if (url.pathname === '/ws') return this.openSocket(request, sessionId);
      if (url.pathname === '/api/sessions') {
        if (request.method === 'GET') {
          this.ensureMain();
          return Response.json({sessions: this.sessions(), relayOnline: this.online()});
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
        return Response.json({...this.get('workspace', {feed: {editions: [], preferences: {prompt: ''}}, ideas: [], resources: [], goals: []}),
          actions: this.actionHistory(), relayOnline: this.online()});
      }
      if (url.pathname === '/api/workspace/action' && request.method === 'POST') {
        const value = await bodyJson(request, 16 * 1024);
        if (!actions.has(value.action) || !value.payload || typeof value.payload !== 'object' || Array.isArray(value.payload)) throw new Error('invalid_input');
        const commandId = value.client_msg_id || value.id || crypto.randomUUID();
        if (!validId(commandId)) throw new Error('invalid_input');
        this.enqueue(commandId, null, 'workspace', {action: value.action, payload: value.payload});
        const action = this.actionHistory().find(item => item.id === commandId) || {id: commandId, status: 'queued'};
        this.broadcast({type: 'workspace_action', ...action});
        return Response.json(action, {status: 202});
      }
      if (url.pathname === '/api/relay/sync' && request.method === 'POST') {
        if (request.headers.get('x-ming-role') !== 'relay') return Response.json({error: 'forbidden'}, {status: 403});
        const value = await bodyJson(request);
        return this.sync(value);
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
        socket.send(JSON.stringify({type: 'welcome', last_seq: last, relay_online: this.online()}));
        const rows = this.ctx.storage.sql.exec('SELECT * FROM messages WHERE session_id=? AND seq>? ORDER BY seq LIMIT 200', attachment.sessionId, hello.sinceSeq).toArray();
        for (const row of rows) this.deliver(socket, row);
        return;
      }
      if (value.type === 'ack') return;
      if (value.type === 'stop') {
        if (!validId(value.client_msg_id) || value.run_id !== undefined && !validId(value.run_id)) throw new Error('invalid_input');
        if (this.rejectWrongHost(socket, attachment.sessionId, value.client_msg_id)) return;
        this.enqueue(value.client_msg_id, attachment.sessionId, 'stop', {runId: value.run_id});
        return;
      }
      const message = validateMessage(value);
      const existing = this.ctx.storage.sql.exec('SELECT * FROM messages WHERE client_msg_id=?', message.clientMsgId).toArray()[0];
      const payload = {text: message.body, ...(message.modelId !== undefined && {modelId: message.modelId})};
      if (existing) {
        if (existing.session_id !== attachment.sessionId || existing.body !== JSON.stringify(payload)) throw new Error('invalid_input');
        this.deliver(socket, existing);
        return;
      }
      if (this.rejectWrongHost(socket, attachment.sessionId, message.clientMsgId)) return;
      this.ctx.storage.transactionSync(() => {
        this.insertMessage(attachment.sessionId, 'user', 'text', payload, message.clientMsgId);
        this.enqueue(message.clientMsgId, attachment.sessionId, 'send', payload);
        this.ctx.storage.sql.exec("UPDATE sessions SET title=CASE WHEN title IN ('新的对话','新会话') THEN ? ELSE title END, updated_at=? WHERE id=?",
          message.body.replace(/\s+/gu, ' ').slice(0, 64), Date.now(), attachment.sessionId);
      });
      const row = this.ctx.storage.sql.exec('SELECT * FROM messages WHERE client_msg_id=?', message.clientMsgId).one();
      this.broadcastRow(row);
      this.broadcast({type: 'sessions', items: this.sessions()});
    } catch {
      socket.send(envelopeError('invalid_message', '消息格式无效。'));
    }
  }

  rejectWrongHost(socket, sessionId, clientMsgId) {
    const host = this.get('relay_host');
    const {host_id: assignedHost} = this.ctx.storage.sql.exec('SELECT host_id FROM sessions WHERE id=?', sessionId).one();
    if (!host || !assignedHost || host === assignedHost) return false;
    socket.send(JSON.stringify({type: 'error', code: 'host_unavailable', client_msg_id: clientMsgId,
      message: '此会话保存在另一台桌面。原主机连接后可以续聊。'}));
    return true;
  }

  enqueue(id, sessionId, kind, payload) {
    const existing = this.ctx.storage.sql.exec('SELECT * FROM commands WHERE id=?', id).toArray()[0];
    if (existing && (existing.session_id !== sessionId || existing.kind !== kind || existing.payload !== JSON.stringify(payload))) throw new Error('invalid_input');
    this.ctx.storage.sql.exec('INSERT OR IGNORE INTO commands(id,session_id,kind,payload,created_at) VALUES(?,?,?,?,?)', id, sessionId, kind, JSON.stringify(payload), Date.now());
  }

  insertMessage(sessionId, senderKind, kind, body, clientId = null) {
    const msgId = crypto.randomUUID();
    this.ctx.storage.sql.exec('INSERT INTO messages(session_id,msg_id,client_msg_id,sender_kind,kind,body,created_at) VALUES(?,?,?,?,?,?,?)',
      sessionId, msgId, clientId, senderKind, kind, JSON.stringify(body), Date.now());
    return this.ctx.storage.sql.exec('SELECT * FROM messages WHERE msg_id=?', msgId).one();
  }

  sync(value) {
    if (!validId(value.hostId) || !Array.isArray(value.events) || value.events.length > 200 || !Array.isArray(value.acks) || value.acks.length > 100) throw new Error('invalid_input');
    const sessions = validateRelayEnvelope({type: 'sessions', items: value.sessions}).items;
    const events = value.events.map(event => validateRelayEnvelope({type: 'event', event}).event);
    const host = this.get('relay_host');
    const wasOnline = this.online();
    if (host && host !== value.hostId && wasOnline) return Response.json({error: 'host_busy'}, {status: 409});
    const previousSessions = JSON.stringify(this.sessions());
    let workspaceChanged = false;
    const rows = [];
    const actionResults = [];
    let commands;
    this.ctx.storage.transactionSync(() => {
      this.put('relay_host', value.hostId);
      this.put('relay_seen', Date.now());
      for (const item of sessions) {
        const existing = this.ctx.storage.sql.exec('SELECT host_id FROM sessions WHERE id=?', item.id).toArray()[0];
        if (existing?.host_id && existing.host_id !== value.hostId) continue;
        this.ensureSession(item.id, item.title, value.hostId);
        this.ctx.storage.sql.exec('UPDATE sessions SET title=?, host_id=? WHERE id=?', item.title, value.hostId, item.id);
      }
      for (const event of events) {
        const session = this.ctx.storage.sql.exec('SELECT host_id FROM sessions WHERE id=?', event.sessionId).toArray()[0];
        if (!session || session.host_id && session.host_id !== value.hostId) throw new Error('invalid_input');
        const key = `${value.hostId}:${event.sessionId}:${event.seq}`;
        if (this.ctx.storage.sql.exec('SELECT 1 FROM event_keys WHERE id=?', key).toArray().length) continue;
        this.ctx.storage.sql.exec('INSERT INTO event_keys VALUES(?)', key);
        if (event.kind === 'user' && validId(event.clientMsgId) && this.ctx.storage.sql.exec('SELECT 1 FROM messages WHERE client_msg_id=?', event.clientMsgId).toArray().length) continue;
        const row = this.insertMessage(event.sessionId, event.kind === 'user' ? 'user' : 'assistant', 'runtime', {event});
        rows.push(row);
        this.ctx.storage.sql.exec('UPDATE sessions SET updated_at=? WHERE id=?', Date.now(), event.sessionId);
      }
      for (const ack of value.acks) {
        if (!validId(ack.id)) throw new Error('invalid_input');
        const command = this.ctx.storage.sql.exec('SELECT * FROM commands WHERE id=? AND done=0', ack.id).toArray()[0];
        if (!command) continue;
        if (command.session_id && this.ctx.storage.sql.exec('SELECT host_id FROM sessions WHERE id=?', command.session_id).one().host_id !== value.hostId) continue;
        this.ctx.storage.sql.exec('UPDATE commands SET done=1 WHERE id=?', ack.id);
        const error = ack.error ? String(ack.error).slice(0, 500) : null;
        this.ctx.storage.sql.exec('INSERT OR REPLACE INTO command_results VALUES(?,?)', ack.id, error);
        if (command.kind === 'workspace') actionResults.push(this.actionStatus({...command, done: 1, error}));
        if (ack.error && command.session_id) rows.push(this.insertMessage(command.session_id, 'assistant', 'text', {text: String(ack.error).slice(0, 500)}));
      }
      if (value.workspace) {
        if (!value.workspace.feed || !Array.isArray(value.workspace.feed.editions) || !Array.isArray(value.workspace.ideas) ||
            !Array.isArray(value.workspace.resources) || value.workspace.goals !== undefined && !Array.isArray(value.workspace.goals)) throw new Error('invalid_input');
        if (JSON.stringify(value.workspace) !== JSON.stringify(this.get('workspace'))) {
          this.put('workspace', value.workspace);
          workspaceChanged = true;
        }
      }
      commands = this.ctx.storage.sql.exec(`SELECT commands.* FROM commands LEFT JOIN sessions ON commands.session_id=sessions.id
        WHERE done=0 AND (commands.session_id IS NULL OR sessions.host_id IS NULL OR sessions.host_id=?)
        ORDER BY commands.created_at,commands.rowid LIMIT 32`, value.hostId).toArray();
      // Claim queued conversations before returning commands to a host. A lost reply can be retried on that host.
      for (const command of commands) if (command.session_id) this.ctx.storage.sql.exec(
        'UPDATE sessions SET host_id=? WHERE id=? AND host_id IS NULL', value.hostId, command.session_id);
    });
    for (const row of rows) this.broadcastRow(row);
    for (const action of actionResults) this.broadcast({type: 'workspace_action', ...action});
    if (!wasOnline) this.broadcast({type: 'presence', role: 'relay', state: 'online'});
    const currentSessions = this.sessions();
    if (JSON.stringify(currentSessions) !== previousSessions) this.broadcast({type: 'sessions', items: currentSessions});
    if (workspaceChanged) this.broadcast({type: 'workspace'});
    return Response.json({commands: commands.map(row => ({id: row.id, sessionId: row.session_id, kind: row.kind, ...JSON.parse(row.payload)}))});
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
