import { createDecipheriv, randomBytes } from 'node:crypto';
import { connectorError } from './connector-feishu.mjs';

const qqApi = 'https://api.sgroup.qq.com';
const qqBind = 'https://q.qq.com';
const appIdPattern = /^[0-9]{1,24}$/u;
const tokenPattern = /^[\x21-\x7e]{1,4096}$/u;
const sidPattern = /^[\x21-\x7e]{1,384}$/u;

export function qqCredentials(value) {
  const appId = typeof value?.appId === 'number' && Number.isSafeInteger(value.appId) ? String(value.appId) : value?.appId;
  if (typeof appId !== 'string' || !appIdPattern.test(appId) || typeof value?.appSecret !== 'string' ||
      !/^[\x21-\x7e]{1,256}$/u.test(value.appSecret)) {
    throw connectorError('invalid_input', 'QQ 机器人授权信息无效。');
  }
  return {appId, appSecret: value.appSecret};
}

function decryptSecret(encrypted, key, appId) {
  try {
    if (!/^[A-Za-z0-9+/]{36,380}={0,2}$/u.test(encrypted ?? '')) throw new Error('invalid_payload');
    const payload = Buffer.from(encrypted, 'base64');
    if (payload.length <= 28) throw new Error('invalid_ciphertext');
    const decipher = createDecipheriv('aes-256-gcm', Buffer.from(key, 'base64'), payload.subarray(0, 12));
    decipher.setAuthTag(payload.subarray(-16));
    const secret = Buffer.concat([decipher.update(payload.subarray(12, -16)), decipher.final()]);
    try { return qqCredentials({appId, appSecret: new TextDecoder('utf-8', {fatal: true}).decode(secret)}); }
    finally { secret.fill(0); }
  } catch {
    throw connectorError('upstream_error', 'QQ 扫码授权校验失败，请重新扫码。');
  }
}

function safeGateway(value) {
  const url = new URL(value);
  if (url.protocol !== 'wss:' || url.hostname !== 'api.sgroup.qq.com' || url.port || url.username ||
      url.password || url.search || url.hash || !['/websocket', '/websocket/'].includes(url.pathname)) {
    throw new Error('invalid_gateway');
  }
  return url.href;
}

function normalizeMessage(event) {
  if (event.t !== 'C2C_MESSAGE_CREATE') return null;
  const {id, author, content} = event.d ?? {};
  if (typeof id !== 'string' || !sidPattern.test(id) || typeof author?.user_openid !== 'string' ||
      !sidPattern.test(author.user_openid) || typeof content !== 'string') return null;
  const text = content.trim();
  return text && Buffer.byteLength(text) <= 65_536 ? {id, peer: author.user_openid, text} : null;
}

export function createQqBot({fetch = globalThis.fetch, socket = url => new WebSocket(url), now = Date.now} = {}) {
  async function request(url, {body, token, signal} = {}) {
    const headers = new Headers({accept: 'application/json'});
    if (body) headers.set('content-type', 'application/json');
    if (token) headers.set('authorization', 'QQBot ' + token);
    const timeout = AbortSignal.timeout(12_000);
    const response = await fetch(new URL(url), {
      method: body ? 'POST' : 'GET', headers, redirect: 'error',
      ...(body ? {body: JSON.stringify(body)} : {}),
      signal: signal ? AbortSignal.any([signal, timeout]) : timeout,
    });
    if (!response.ok) {
      await response.body?.cancel();
      if (response.status === 401 || response.status === 403) {
        throw connectorError('authorization_expired', 'QQ 机器人授权已过期，请重新绑定。');
      }
      throw connectorError('upstream_error', 'QQ 服务暂未接受此请求。');
    }
    const reader = response.body?.getReader();
    if (!reader) throw connectorError('upstream_error', 'QQ 服务返回空响应。');
    const chunks = [];
    let size = 0;
    try {
      for (;;) {
        const {done, value} = await reader.read();
        if (done) break;
        size += value.byteLength;
        if (size > 1_048_576) {
          await reader.cancel();
          throw connectorError('response_too_large', 'QQ 服务响应过大。');
        }
        chunks.push(value);
      }
      return JSON.parse(new TextDecoder('utf-8', {fatal: true}).decode(Buffer.concat(chunks)));
    } finally { reader.releaseLock(); }
  }

  async function getToken(credentials, signal) {
    const result = await request('https://bots.qq.com/app/getAppAccessToken', {
      body: {appId: credentials.appId, clientSecret: credentials.appSecret}, signal,
    });
    const seconds = Number(result?.expires_in);
    if (typeof result?.access_token !== 'string' || !tokenPattern.test(result.access_token) ||
        !Number.isSafeInteger(seconds) || seconds < 1) {
      throw connectorError('upstream_error', 'QQ 没有返回可用的机器人令牌。');
    }
    return {token: result.access_token, expiresAt: now() + seconds * 1000};
  }

  async function open(input, {onMessage, onError, onClose, resume, signal} = {}) {
    const credentials = qqCredentials(input);
    let access = await getToken(credentials, signal);
    const result = await request(qqApi + '/gateway', {token: access.token, signal});
    let url;
    try { url = safeGateway(result?.url); }
    catch { throw connectorError('upstream_error', 'QQ 服务返回了无效的网关地址。'); }
    signal?.throwIfAborted();
    const ws = socket(url);
    ws.binaryType = 'arraybuffer';
    const closing = new AbortController();
    let sequence = Number.isSafeInteger(resume?.sequence) && resume.sequence >= 0 ? resume.sequence : null;
    let sessionId = sequence !== null && sidPattern.test(resume?.sessionId ?? '') ? resume.sessionId : null;
    let ready = false;
    let closed = false;
    let heartbeat;
    let acknowledged = true;
    const handshake = setTimeout(() => close(), 20_000);
    handshake.unref?.();

    function close(code) {
      if (closed) return;
      closed = true;
      closing.abort();
      ready = false;
      clearTimeout(handshake);
      clearInterval(heartbeat);
      signal?.removeEventListener('abort', handleAbort);
      if (ws.readyState < 2) ws.close();
      if ([4004, 4006, 4007, 4009, 4914, 4915].includes(code)) {
        sessionId = null;
        sequence = null;
      }
      onClose?.(code);
    }
    function handleAbort() { close(); }
    function send(value) {
      if (!closed && ws.readyState === 1) ws.send(JSON.stringify(value));
    }
    function receive(event) {
      try {
        if ((typeof event.data === 'string' ? Buffer.byteLength(event.data) : event.data?.byteLength ?? Infinity) > 1_048_576) return;
        const value = JSON.parse(typeof event.data === 'string' ? event.data : new TextDecoder().decode(event.data));
        if (value?.op === 10) {
          const interval = Number(value.d?.heartbeat_interval);
          if (heartbeat || !Number.isSafeInteger(interval) || interval < 1000 || interval > 300_000) { close(); return; }
          const token = 'QQBot ' + access.token;
          send(sessionId ? {op: 6, d: {token, session_id: sessionId, seq: sequence}}
            : {op: 2, d: {token, intents: 1 << 25, shard: [0, 1]}});
          heartbeat = setInterval(() => {
            if (!acknowledged) { close(); return; }
            acknowledged = false;
            send({op: 1, d: sequence});
          }, interval);
          heartbeat.unref?.();
          return;
        }
        if (value?.op === 11) { acknowledged = true; return; }
        if (value?.op === 7 || value?.op === 9) {
          if (value.op === 9 && value.d !== true) { sessionId = null; sequence = null; }
          close();
          return;
        }
        if (value?.op !== 0 || !heartbeat) return;
        const next = Number.isSafeInteger(value.s) && value.s >= 0 ? value.s : null;
        if (value.t === 'READY' && sidPattern.test(value.d?.session_id ?? '')) {
          sessionId = value.d.session_id;
          sequence = next;
          ready = true;
          clearTimeout(handshake);
        } else if (value.t === 'RESUMED' && sessionId) {
          ready = true;
          clearTimeout(handshake);
        } else if (ready) {
          const message = normalizeMessage(value);
          if (message) onMessage?.(message);
        }
        if (next !== null && ready && (sequence === null || next > sequence)) sequence = next;
      } catch (error) {
        onError?.(error);
        close();
      }
    }

    ws.addEventListener('message', receive);
    ws.addEventListener('close', event => close(event.code));
    ws.addEventListener('error', () => close());
    signal?.addEventListener('abort', handleAbort, {once: true});
    if (signal?.aborted) close();

    return {
      get closed() { return closed; },
      resume: () => ({sessionId, sequence}),
      async reply(peer, messageId, value) {
        if (!sidPattern.test(peer) || !sidPattern.test(messageId) || !value.trim()) {
          throw connectorError('invalid_input', 'QQ 回复参数无效。');
        }
        if (closed) throw connectorError('upstream_error', 'QQ 连接暂不可用。');
        const signal = closing.signal;
        if (access.expiresAt <= now() + 30_000) access = await getToken(credentials, signal);
        const points = Array.from(value.trim());
        const content = points.length <= 4800 ? points.join('') : points.slice(0, 4800).join('') + '\n\n完整回复可在铭荼会话中查看。';
        const response = await request(qqApi + '/v2/users/' + encodeURIComponent(peer) + '/messages', {
          token: access.token, signal, body: {content, msg_type: 0, msg_id: messageId, msg_seq: 1},
        });
        if (typeof response?.id !== 'string' || !sidPattern.test(response.id)) {
          throw connectorError('upstream_error', 'QQ 未确认这条回复已送达。');
        }
      },
      close,
    };
  }

  async function start(signal) {
    const key = randomBytes(32).toString('base64');
    const result = await request(qqBind + '/lite/create_bind_task', {body: {key}, signal});
    const taskId = result?.data?.task_id;
    if (result?.retcode !== 0 || typeof taskId !== 'string' || !sidPattern.test(taskId)) {
      throw connectorError('upstream_error', 'QQ 暂时无法生成绑定二维码。');
    }
    const {default: QRCode} = await import('qrcode');
    const link = new URL('/qqbot/openclaw/connect.html', qqBind);
    link.searchParams.set('task_id', taskId);
    link.searchParams.set('_wv', '2');
    return {taskId, key, qrUrl: await QRCode.toDataURL(link.href, {scale: 5, margin: 4})};
  }

  async function poll(flow, signal) {
    const result = await request(qqBind + '/lite/poll_bind_result', {body: {task_id: flow.taskId}, signal});
    const status = result?.data?.status;
    if (result?.retcode !== 0 || ![0, 1, 2, 3].includes(status)) {
      throw connectorError('upstream_error', 'QQ 扫码授权状态无效。');
    }
    if (status !== 2) return {status};
    return {status, credentials: decryptSecret(result.data.bot_encrypt_secret, flow.key, result.data.bot_appid)};
  }

  return {start, poll, open};
}
