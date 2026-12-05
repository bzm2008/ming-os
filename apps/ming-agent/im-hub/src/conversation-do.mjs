import { DurableObject } from 'cloudflare:workers';
import { envelopeError, parseJson, validateHello, validateMessage, validateRelayHello } from './protocol.mjs';
import { validateRelayEnvelope } from './relay-contract.mjs';

export class ConversationDO extends DurableObject {
  constructor(ctx, env) {
    super(ctx, env);
    this.ctx.blockConcurrencyWhile(async () => {
      this.ctx.storage.sql.exec(`CREATE TABLE IF NOT EXISTS messages (
        seq INTEGER PRIMARY KEY AUTOINCREMENT, msg_id TEXT NOT NULL UNIQUE,
        client_msg_id TEXT UNIQUE, sender_kind TEXT NOT NULL, sender_id TEXT NOT NULL,
        kind TEXT NOT NULL, body TEXT NOT NULL, created_at INTEGER NOT NULL
      ); CREATE TABLE IF NOT EXISTS members (
        member_id TEXT PRIMARY KEY, role TEXT NOT NULL, joined_at INTEGER NOT NULL
      ); CREATE TABLE IF NOT EXISTS acks (
        member_id TEXT PRIMARY KEY, last_seq INTEGER NOT NULL, updated_at INTEGER NOT NULL
      );`);
    });
  }

  async fetch(request) {
    if (request.headers.get('Upgrade') === 'websocket') return this.openSocket(request);
    if (request.method !== 'GET') return new Response('method not allowed', {status: 405});
    const url = new URL(request.url);
    const after = Math.max(0, Number(url.searchParams.get('after') || 0));
    const limit = Math.min(200, Math.max(1, Number(url.searchParams.get('limit') || 100)));
    const rows = this.ctx.storage.sql.exec('SELECT * FROM messages WHERE seq>? ORDER BY seq LIMIT ?', after, limit).toArray();
    return Response.json({messages: rows.map(row => this.publicMessage(row)), next_seq: rows.at(-1)?.seq ?? after});
  }

  async openSocket(request) {
    const pair = new WebSocketPair();
    const [client, server] = Object.values(pair);
    this.ctx.acceptWebSocket(server);
    server.serializeAttachment({memberId: null, authenticated: false,
      userId: request.headers.get('x-ming-authenticated-user') || '',
      role: request.headers.get('x-ming-role') || 'user'});
    server.send(JSON.stringify({type: 'ready'}));
    return new Response(null, {status: 101, webSocket: client});
  }

  async webSocketMessage(socket, raw) {
    try {
      const value = parseJson(typeof raw === 'string' ? raw : new TextDecoder().decode(raw));
      const attachment = socket.deserializeAttachment() || {authenticated: false};
      if (!attachment.authenticated) return await this.hello(socket, value);
      if (attachment.role === 'relay') return this.relayMessage(socket, value, attachment);
      if (value.type === 'ack') return this.ack(socket, value);
      if (value.type !== 'msg') throw new Error('invalid_message');
      return this.message(socket, value, attachment);
    } catch (error) {
      const code = error.message === 'unauthorized' ? 'unauthorized' : error.message === 'invalid_hello' ? 'invalid_hello' : 'invalid_message';
      socket.send(envelopeError(code, code === 'unauthorized' ? 'IM Hub 令牌无效。' : '消息格式无效。'));
    }
  }

  async hello(socket, value) {
    const identity = socket.deserializeAttachment();
    if (!identity?.userId) throw new Error('unauthorized');
    if (value?.role === 'relay' && identity.role !== 'relay') throw new Error('unauthorized');
    if (identity.role === 'relay') {
      const hello = validateRelayHello(value);
      socket.serializeAttachment({...identity, role: 'relay', relayId: hello.relayId, authenticated: true});
      socket.send(JSON.stringify({type: 'welcome', role: 'relay', last_seq: this.ctx.storage.sql.exec('SELECT COALESCE(MAX(seq),0) AS seq FROM messages').one().seq}));
      return;
    }
    const hello = validateHello(value);
    const memberId = crypto.randomUUID();
    const now = Date.now();
    socket.serializeAttachment({memberId, authenticated: true, userId: identity.userId});
    this.ctx.storage.sql.exec('INSERT OR REPLACE INTO members(member_id,role,joined_at) VALUES(?,?,?)', memberId, 'user', now);
    const last = this.ctx.storage.sql.exec('SELECT COALESCE(MAX(seq),0) AS seq FROM messages').one().seq;
    socket.send(JSON.stringify({type: 'welcome', last_seq: last, members: this.ctx.storage.sql.exec('SELECT member_id,role FROM members').toArray()}));
    if (hello.sinceSeq < last) {
      const rows = this.ctx.storage.sql.exec('SELECT * FROM messages WHERE seq>? ORDER BY seq LIMIT 200', hello.sinceSeq).toArray();
      for (const row of rows) socket.send(JSON.stringify({type: 'msg', ...this.publicMessage(row)}));
    }
    this.broadcast({type: 'presence', member_id: memberId, state: 'online'}, socket);
  }

  relayMessage(socket, raw, attachment) {
    const value = validateRelayEnvelope(raw);
    if (value.type === 'sessions' || value.type === 'event' || value.type === 'ready') {
      this.broadcast(value, socket);
      return;
    }
    if (value.type !== 'command') throw new Error('invalid_message');
    const existing = this.ctx.storage.sql.exec('SELECT * FROM messages WHERE client_msg_id=?', value.clientMsgId).toArray()[0];
    if (existing) {
      socket.send(JSON.stringify({type: 'msg', ...this.publicMessage(existing)}));
      return;
    }
    const msgId = crypto.randomUUID();
    this.ctx.storage.sql.exec('INSERT INTO messages(msg_id,client_msg_id,sender_kind,sender_id,kind,body,created_at) VALUES(?,?,?,?,?,?,?)',
      msgId, value.clientMsgId, 'user', attachment.relayId, 'text', JSON.stringify({text: value.text, sessionId: value.sessionId}), Date.now());
    const row = this.ctx.storage.sql.exec('SELECT * FROM messages WHERE msg_id=?', msgId).one();
    this.broadcast({type: 'msg', ...this.publicMessage(row)});
  }

  message(socket, value, attachment) {
    const message = validateMessage(value);
    const existing = this.ctx.storage.sql.exec('SELECT * FROM messages WHERE client_msg_id=?', message.clientMsgId).toArray()[0];
    if (existing) {
      socket.send(JSON.stringify({type: 'msg', ...this.publicMessage(existing)}));
      return;
    }
    const msgId = crypto.randomUUID();
    this.ctx.storage.sql.exec('INSERT INTO messages(msg_id,client_msg_id,sender_kind,sender_id,kind,body,created_at) VALUES(?,?,?,?,?,?,?)',
      msgId, message.clientMsgId, 'user', attachment.memberId, message.kind, JSON.stringify({text: message.body}), Date.now());
    const row = this.ctx.storage.sql.exec('SELECT * FROM messages WHERE msg_id=?', msgId).one();
    this.broadcast({type: 'msg', ...this.publicMessage(row)});
  }

  ack(socket, value) {
    const attachment = socket.deserializeAttachment();
    if (!Number.isSafeInteger(value.last_seq) || value.last_seq < 0 || !attachment?.memberId) throw new Error('invalid_message');
    this.ctx.storage.sql.exec('INSERT OR REPLACE INTO acks(member_id,last_seq,updated_at) VALUES(?,?,?)', attachment.memberId, value.last_seq, Date.now());
    socket.send(JSON.stringify({type: 'ack', member_id: attachment.memberId, last_seq: value.last_seq}));
  }

  webSocketClose(socket) {
    const attachment = socket.deserializeAttachment();
    if (attachment?.memberId) this.broadcast({type: 'presence', member_id: attachment.memberId, state: 'offline'}, socket);
  }

  broadcast(value, excluded) {
    const raw = JSON.stringify(value);
    for (const socket of this.ctx.getWebSockets()) if (socket !== excluded) {
      try { socket.send(raw); } catch { socket.close(1011, 'delivery failed'); }
    }
  }

  publicMessage(row) {
    return {seq: row.seq, msg_id: row.msg_id, client_msg_id: row.client_msg_id,
      sender: {kind: row.sender_kind, id: row.sender_id}, kind: row.kind,
      body: JSON.parse(row.body), created_at: row.created_at};
  }
}
