// 远程主对话：在 Electron main 进程内消费既有 Worker 协议（/api/history?session=main 与 /ws?session=main）。
// im:connect 票据、Hub 地址只留在本模块；推送给渲染层的只有经过裁剪的消息记录与状态。
import { randomUUID } from 'node:crypto';

const MAX_RECORDS = 5000;
const MAX_BODY = 16_000;
const idPattern = /^[A-Za-z0-9_-]{1,160}$/u;
const eventFields = ['kind', 'runId', 'text', 'status', 'toolName', 'title', 'messageId', 'toolCallId', 'taskId', 'clientMsgId'];

export function trustedHub(value) {
  const hub = new URL(value);
  if (hub.protocol !== 'https:' && !/^(localhost|127\.0\.0\.1|\[::1\])$/u.test(hub.hostname)) {
    throw new Error('主机服务地址不受信任。');
  }
  return hub;
}

const clip = (value, limit) => typeof value === 'string' ? value.slice(0, limit) : undefined;

// 将 Worker 的 publicMessage / runtime 信封裁剪为渲染层可见的最小记录。
export function publicRecord(value) {
  const seq = Number(value?.seq);
  if (!Number.isSafeInteger(seq) || seq < 1) return null;
  if (value.session_id !== undefined && value.session_id !== 'main') return null;
  const record = {seq, sender: value.sender?.kind === 'user' ? 'user' : 'assistant',
    at: Number.isSafeInteger(value.created_at) ? value.created_at : undefined};
  if (idPattern.test(value.client_msg_id ?? '')) record.clientMsgId = value.client_msg_id;
  const source = value.kind === 'runtime' ? value.body?.event ?? value.event : null;
  if (source && typeof source === 'object') {
    const event = {};
    for (const name of eventFields) {
      const field = name === 'clientMsgId' ? source.clientMsgId ?? source.client_msg_id : source[name];
      if (typeof field === 'string') event[name] = clip(field, name === 'text' ? 40_000 : 512);
    }
    if (!event.kind) return null;
    record.event = event;
  } else if (typeof value.body?.text === 'string') {
    record.text = clip(value.body.text, 40_000);
  } else return null;
  return record;
}

export class RemoteMain {
  #epoch = 0;
  #socket;
  #timer;
  #ticketTimer;
  #attempt = 0;
  #userId;
  #lastSeq = 0;
  #records = [];
  #seqs = new Set();
  #pending = new Map();
  #hub;
  #token;
  #expiresAt = 0;

  constructor({getSession, expectUser = () => undefined, accountEpoch = () => 0, emit = () => {},
    fetch = globalThis.fetch, WebSocket = globalThis.WebSocket, now = Date.now,
    setTimer = setTimeout, clearTimer = clearTimeout} = {}) {
    Object.assign(this, {getSession, expectUser, accountEpoch, emitter: emit, fetch, WebSocketImpl: WebSocket, now, setTimer, clearTimer});
    this.active = false;
    this.generation = 0;
    this.state = 'idle';
    this.message = '';
    this.hostOnline = false;
  }

  snapshot(extra = {}) {
    return {generation: this.generation, state: this.state, message: this.message, hostOnline: this.hostOnline,
      pending: [...this.#pending].map(([clientMsgId, text]) => ({clientMsgId, text})), ...extra};
  }

  open() {
    if (!this.active) {
      this.active = true;
      this.generation++;
      void this.#connect();
    }
    return this.snapshot({records: this.#records.slice()});
  }

  // silent=false：由 main 侧（退出、账号切换）发起，通知渲染层同步关闭。
  close({silent = true} = {}) {
    const wasActive = this.active;
    this.active = false;
    this.#epoch++;
    this.#teardown();
    this.#reset();
    this.#userId = undefined;
    this.#attempt = 0;
    this.state = 'idle';
    this.message = '';
    this.hostOnline = false;
    this.generation++;
    if (wasActive && !silent) this.emitter(this.snapshot({closed: true, records: []}));
  }

  send(text) {
    if (typeof text !== 'string' || !text.trim() || text.length > MAX_BODY) throw new Error('请输入 16000 字符以内的消息。');
    if (!this.active || this.state !== 'ready' || this.#socket?.readyState !== 1) throw new Error('远程主对话尚未连接，请稍后再试。');
    const clientMsgId = randomUUID().replaceAll('-', '');
    this.#pending.set(clientMsgId, text);
    this.#socket.send(JSON.stringify({type: 'msg', kind: 'text', client_msg_id: clientMsgId, body: text}));
    this.#emit();
    return {clientMsgId};
  }

  stop(runId) {
    if (runId !== undefined && !idPattern.test(runId)) throw new Error('任务标识无效。');
    if (!this.active || this.state !== 'ready' || this.#socket?.readyState !== 1) throw new Error('远程主对话尚未连接。');
    this.#socket.send(JSON.stringify({type: 'stop', client_msg_id: randomUUID().replaceAll('-', ''), ...(runId ? {run_id: runId} : {})}));
    return true;
  }

  #emit(extra = {}) { if (this.active) this.emitter(this.snapshot(extra)); }

  #setState(state, message = '') {
    this.state = state;
    this.message = message;
    this.#emit();
  }

  #reset() {
    this.#records = [];
    this.#seqs.clear();
    this.#pending.clear();
    this.#lastSeq = 0;
  }

  #teardown() {
    this.clearTimer(this.#timer);
    this.clearTimer(this.#ticketTimer);
    const socket = this.#socket;
    this.#socket = undefined;
    try { socket?.close(); } catch {}
    this.#token = undefined;
    this.#hub = undefined;
  }

  #retry(epoch, message) {
    if (epoch !== this.#epoch || !this.active) return;
    this.#teardown();
    const delay = Math.min(30_000, 1000 * 2 ** Math.min(this.#attempt++, 5));
    this.#timer = this.setTimer(() => { if (epoch === this.#epoch && this.active) void this.#connect(); }, delay);
    this.#setState('reconnecting', message);
  }

  #add(values) {
    const added = [];
    let unordered = false;
    for (const value of values) {
      const record = publicRecord(value);
      if (!record || this.#seqs.has(record.seq)) continue;
      this.#seqs.add(record.seq);
      this.#records.push(record);
      added.push(record);
      if (record.seq < this.#lastSeq) unordered = true;
      this.#lastSeq = Math.max(this.#lastSeq, record.seq);
      const echoed = record.clientMsgId ?? record.event?.clientMsgId;
      if (echoed) this.#pending.delete(echoed);
    }
    if (!added.length) return;
    if (unordered) this.#records.sort((left, right) => left.seq - right.seq);
    if (this.#records.length > MAX_RECORDS) {
      for (const record of this.#records.splice(0, this.#records.length - MAX_RECORDS)) this.#seqs.delete(record.seq);
    }
    this.#emit({records: added});
  }

  async #history(epoch) {
    let after = this.#lastSeq;
    for (let page = 0; page < 100; page++) {
      const url = new URL('/api/history', this.#hub);
      url.search = new URLSearchParams({session: 'main', after: String(after), limit: '200'}).toString();
      const response = await this.fetch(url, {headers: {Authorization: `Bearer ${this.#token}`, accept: 'application/json'},
        cache: 'no-store', redirect: 'error', signal: AbortSignal.timeout(10_000)});
      const value = await response.json().catch(() => ({}));
      if (epoch !== this.#epoch) return 'cancelled';
      if (response.status === 404 && value?.error === 'not_found') return 'unsupported';
      if (!response.ok) return response.status === 401 ? 'unauthorized' : 'failed';
      this.#add(Array.isArray(value.messages) ? value.messages : []);
      const next = Number(value.next_seq);
      if (!value.has_more || !Number.isSafeInteger(next) || next <= after) return 'ok';
      after = next;
    }
    return 'ok';
  }

  async #connect() {
    const epoch = ++this.#epoch;
    this.#teardown();
    this.#setState(this.#records.length ? 'reconnecting' : 'connecting', '正在连接远程主对话…');
    const accountEpoch = this.accountEpoch();
    let session;
    try { session = await this.getSession(); }
    catch { return this.#retry(epoch, '暂时无法取得云端会话票据，正在重试…'); }
    if (epoch !== this.#epoch || !this.active) return;
    const expected = this.expectUser();
    if (accountEpoch !== this.accountEpoch() || typeof session?.userId !== 'string' ||
        typeof session.token !== 'string' || expected && session.userId !== expected) {
      return this.#setState('error', 'SCA 登录已切换，请刷新运行主机后重试。');
    }
    if (this.#userId && this.#userId !== session.userId) {
      this.#reset();
      this.generation++;
      this.#emit({records: [], reset: true});
    }
    this.#userId = session.userId;
    try { this.#hub = trustedHub(session.hubUrl); }
    catch (error) { return this.#setState('error', error.message); }
    this.#token = session.token;
    this.#expiresAt = this.now() + Math.max(1, Number(session.expiresIn) || 60) * 1000;
    let loaded;
    try { loaded = await this.#history(epoch); }
    catch { loaded = 'failed'; }
    if (epoch !== this.#epoch || !this.active || loaded === 'cancelled') return;
    if (loaded === 'unsupported') return this.#setState('unsupported', '云端服务尚未提供远程主对话，请打开网页端继续。');
    if (loaded !== 'ok') return this.#retry(epoch, '读取远程主对话历史失败，正在重试…');
    this.#openSocket(epoch);
  }

  #openSocket(epoch) {
    const url = new URL('/ws', this.#hub);
    url.protocol = url.protocol === 'https:' ? 'wss:' : 'ws:';
    url.search = new URLSearchParams({session: 'main', token: this.#token}).toString();
    let socket;
    try { socket = new this.WebSocketImpl(url.toString()); }
    catch { return this.#retry(epoch, '无法连接远程主对话，正在重试…'); }
    this.#socket = socket;
    const token = this.#token;
    socket.onopen = () => {
      if (epoch !== this.#epoch) { try { socket.close(); } catch {} return; }
      socket.send(JSON.stringify({type: 'hello', token, since_seq: this.#lastSeq}));
    };
    socket.onmessage = message => {
      if (epoch !== this.#epoch || socket !== this.#socket) return;
      let value;
      try { value = JSON.parse(typeof message.data === 'string' ? message.data : String(message.data)); } catch { return; }
      this.#receive(epoch, socket, value);
    };
    socket.onclose = event => {
      if (epoch !== this.#epoch || socket !== this.#socket) return;
      this.#retry(epoch, event?.code === 4401 ? '云端票据已到期，正在续期…' : '远程主对话连接已断开，正在重连…');
    };
    socket.onerror = () => {};
  }

  #receive(epoch, socket, value) {
    if (value?.type === 'welcome') {
      this.#attempt = 0;
      this.hostOnline = value.relay_online === true;
      this.#setState('ready', this.hostOnline ? '' : '运行主机当前离线，发送会被云端拒绝。');
      for (const [clientMsgId, text] of this.#pending) {
        socket.send(JSON.stringify({type: 'msg', kind: 'text', client_msg_id: clientMsgId, body: text}));
      }
      const refreshIn = Math.max(1000, this.#expiresAt - this.now() - 15_000);
      this.#ticketTimer = this.setTimer(() => { if (epoch === this.#epoch && this.active) void this.#connect(); }, refreshIn);
      void this.#history(epoch).catch(() => {});
    } else if (value?.type === 'msg' || value?.type === 'runtime') {
      this.#add([value.type === 'runtime' ? {...value, kind: 'runtime', body: {event: value.event}} : value]);
      if (Number.isSafeInteger(value.seq)) socket.send(JSON.stringify({type: 'ack', last_seq: value.seq}));
    } else if (value?.type === 'hosts' || value?.type === 'presence') {
      if (Array.isArray(value.hosts)) {
        const host = value.hosts.find(item => item?.id === value.defaultHostId);
        if (host) this.hostOnline = host.online === true;
      }
      this.#emit({hosts: true});
    } else if (value?.type === 'error') {
      const notice = typeof value.message === 'string' ? value.message.slice(0, 300) : '远程主对话请求失败。';
      const text = this.#pending.get(value.client_msg_id);
      if (text !== undefined) this.#pending.delete(value.client_msg_id);
      if (value.code === 'host_unavailable') this.hostOnline = false;
      this.#emit({notice, ...(text !== undefined ? {rejected: {clientMsgId: value.client_msg_id, text}} : {}),
        ...(value.code === 'host_unavailable' ? {hosts: true} : {})});
      if (value.code === 'unauthorized') { try { socket.close(); } catch {} }
    }
  }
}
