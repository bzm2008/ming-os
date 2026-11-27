import { createServer } from 'node:http';
import { connectorError, externalId } from './connector-feishu.mjs';
import { parseConnectorSecret } from './connector-secrets.mjs';

const base = 'https://open.feishu.cn';
const tokenPath = '/open-apis/auth/v3/tenant_access_token/internal';
const maxCallback = 128 * 1024;
const maxUpstream = 128 * 1024;
const botRoute = /^\/feishu\/([A-Za-z0-9_-]{1,120})$/u;
const utf8 = new TextDecoder('utf-8', { fatal: true });
const messagePattern = /^om_[A-Za-z0-9_-]{1,197}$/u;
const tenantPattern = /^[A-Za-z0-9_-]{1,120}$/u;
const conversationPattern = /^(?:group:oc_|c2c:ou_)[A-Za-z0-9_-]{1,120}$/u;
const uuidPattern = /^[A-Za-z0-9_-]{1,50}$/u;
const upstreamLimits = new Set([230020, 99991400]);
const limiterByClient = new WeakMap();

function sendJson(response, status, body, headers = {}) {
  if (response.writableEnded || response.destroyed) return;
  const json = JSON.stringify(body);
  response.writeHead(status, {
    'Content-Type': 'application/json; charset=utf-8',
    'Content-Length': Buffer.byteLength(json),
    'Cache-Control': 'no-store',
    ...headers,
  }).end(json);
}

function httpError(response, status) {
  sendJson(response, status, {}, { Connection: 'close' });
}

function readCallback(request) {
  return new Promise((resolve, reject) => {
    const parts = [];
    let total = 0;
    let rejected = false;
    request.on('data', chunk => {
      if (rejected) return;
      total += chunk.length;
      if (total > maxCallback) {
        rejected = true;
        reject(connectorError('body_limit', '回调请求过大。'));
      } else parts.push(chunk);
    });
    request.once('end', () => resolve(Buffer.concat(parts)));
    request.once('aborted', () => reject(connectorError('invalid_event', '回调请求中断。')));
    request.once('error', reject);
  });
}

async function handleCallback(request, response, runtime, onAccepted) {
  const target = botRoute.exec(request.url);
  if (!target) {
    httpError(response, 404);
    return;
  }
  if (request.method !== 'POST') {
    sendJson(response, 405, {}, { Allow: 'POST', Connection: 'close' });
    return;
  }
  const type = request.headers['content-type'] ?? '';
  if (!/^application\/json(?:\s*;\s*charset\s*=\s*["']?utf-8["']?)?\s*$/iu.test(type) ||
      (request.headers['content-encoding'] ?? 'identity').toLowerCase() !== 'identity') {
    httpError(response, 415);
    return;
  }
  const declared = request.headers['content-length'];
  if (declared !== undefined && Number(declared) > maxCallback) {
    httpError(response, 413);
    return;
  }
  const botId = target[1];
  const deadline = setTimeout(() => httpError(response, 408), 2500);
  let body;
  try {
    body = utf8.decode(await readCallback(request));
  } catch (error) {
    httpError(response, error.code === 'body_limit' ? 413 : 400);
    return;
  } finally {
    clearTimeout(deadline);
  }
  if (response.writableEnded || response.destroyed) return;

  try {
    const result = await runtime.receiveFeishu(botId, body);
    if (typeof result?.challenge === 'string') {
      sendJson(response, 200, { challenge: result.challenge });
    } else if (['accepted', 'duplicate', 'ignored'].includes(result?.status)) {
      if (result.status === 'accepted' && onAccepted) {
        response.once('finish', () => {
          setImmediate(() => { void Promise.resolve().then(() => onAccepted({ ...result, botId })).catch(() => {}); });
        });
      }
      sendJson(response, 200, {});
    } else {
      httpError(response, result?.status === 'disabled' ? 404 : 503);
    }
  } catch (error) {
    const statuses = { not_found: 404, verification_failed: 403, invalid_event: 400, credentials_unavailable: 503 };
    httpError(response, statuses[error?.code] ?? 503);
  }
}

export async function startFeishuListener({ runtime, port, host = '127.0.0.1', onAccepted } = {}) {
  if (typeof runtime?.receiveFeishu !== 'function' || !Number.isInteger(port) || port < 0 || port > 65535 ||
      !['127.0.0.1', '::1'].includes(host) || (onAccepted !== undefined && typeof onAccepted !== 'function')) {
    throw connectorError('invalid_input', '飞书回调须绑定有效的本地回环地址和端口。');
  }
  const server = createServer({
    maxHeaderSize: 8192, headersTimeout: 3000, requestTimeout: 6000, keepAliveTimeout: 1000,
  }, (request, response) => {
    void handleCallback(request, response, runtime, onAccepted).catch(() => httpError(response, 503));
  });
  server.maxConnections = 32;
  await new Promise((resolve, reject) => {
    server.once('error', reject);
    server.listen(port, host, () => {
      server.removeListener('error', reject);
      resolve();
    });
  });
  return server;
}

function deliveryError(code, retryable, retryAfterMs) {
  const messages = {
    credentials_unavailable: '飞书机器人回复凭据不可用。',
    invalid_source: '待回复消息与飞书机器人来源不一致。',
    invalid_input: '飞书回复内容或幂等标识无效。',
    rate_limited: '飞书消息操作频率受限，请稍后重试。',
    upstream_denied: '飞书拒绝了该回复。',
    upstream_error: '暂时无法取得飞书机器人令牌。',
    delivery_unknown: '尚无法确认飞书是否收到回复。',
  };
  return Object.assign(connectorError(code, messages[code]), {
    retryable, ...(retryAfterMs === undefined ? {} : { retryAfterMs }),
  });
}

function retryAfter(headers) {
  const value = headers.get('retry-after');
  if (!value) return undefined;
  const seconds = Number(value);
  const remaining = Number.isFinite(seconds) ? seconds * 1000 : Date.parse(value) - Date.now();
  return Number.isFinite(remaining) ? Math.min(300_000, Math.max(0, remaining)) : undefined;
}

async function readUpstream(response) {
  if (!response.body) return null;
  const reader = response.body.getReader();
  const chunks = [];
  let size = 0;
  try {
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      size += value.byteLength;
      if (size > maxUpstream) {
        await reader.cancel();
        return null;
      }
      chunks.push(Buffer.from(value));
    }
    try { return JSON.parse(Buffer.concat(chunks).toString('utf8')); }
    catch { return null; }
  } finally {
    reader.releaseLock();
  }
}

function validateSource(bot, source, messageId) {
  if (bot?.enabled !== true || !externalId(bot.id, tenantPattern) ||
      !externalId(bot.appId, /^cli_[A-Za-z0-9_-]{1,120}$/u) || !externalId(bot.tenantKey, tenantPattern) ||
      source?.botId !== bot.id || source.appId !== bot.appId || source.tenantKey !== bot.tenantKey ||
      !externalId(messageId, messagePattern) || source.messageId !== messageId ||
      !externalId(source.conversationKey, conversationPattern)) throw deliveryError('invalid_source', false);
}

function validateCredential(bot, value) {
  let credential;
  try { credential = parseConnectorSecret('feishu-im', value); }
  catch { throw deliveryError('credentials_unavailable', false); }
  if (credential.appId !== bot.appId || !credential.appSecret ||
      (credential.tenantKey !== undefined && credential.tenantKey !== bot.tenantKey)) {
    throw deliveryError('credentials_unavailable', false);
  }
  return credential;
}

function takeReplySlot(client, bot, source) {
  let windows = limiterByClient.get(client);
  if (!windows) {
    windows = new Map();
    limiterByClient.set(client, windows);
  }
  const now = Date.now();
  for (const [key, window] of windows) {
    if (window.entries.at(-1) <= now - window.span) windows.delete(key);
  }
  const identity = bot.tenantKey + ':' + bot.appId;
  const recipient = source.conversationKey.startsWith('group:') ? bot.tenantKey : identity;
  const limits = [
    [recipient + ':' + source.conversationKey, 5, 1000],
    ['second:' + identity, 50, 1000],
    ['minute:' + identity, 1000, 60_000],
  ].map(([key, max, span]) => ({
    key, max, span, entries: (windows.get(key)?.entries ?? []).filter(time => time > now - span),
  }));
  const full = limits.filter(window => window.entries.length >= window.max);
  if (full.length) throw deliveryError('rate_limited', true,
    Math.max(...full.map(window => window.entries[0] + window.span - now)));
  for (const window of limits) {
    window.entries.push(now);
    windows.set(window.key, window);
  }
}

async function fetchToken(client, credential, signal) {
  let response;
  let result;
  try {
    response = await client(base + tokenPath, {
      method: 'POST', redirect: 'error', signal, headers: { 'Content-Type': 'application/json; charset=utf-8' },
      body: JSON.stringify({ app_id: credential.appId, app_secret: credential.appSecret }),
    });
    result = await readUpstream(response);
  } catch {
    throw deliveryError('upstream_error', true);
  }
  if (response.status === 429 || upstreamLimits.has(result?.code)) {
    throw deliveryError('rate_limited', true, retryAfter(response.headers));
  }
  if (response.status >= 500 || !result) throw deliveryError('upstream_error', true);
  if (!response.ok || result.code !== 0 || typeof result.tenant_access_token !== 'string' ||
      !/^[\x21-\x7e]{1,1024}$/u.test(result.tenant_access_token)) throw deliveryError('credentials_unavailable', false);
  return result.tenant_access_token;
}

export async function sendFeishuReply({
  bot, credential, source, messageId, text, uuid, fetch: client = globalThis.fetch, signal, checkCurrent,
} = {}) {
  validateSource(bot, source, messageId);
  const config = validateCredential(bot, credential);
  if (typeof text !== 'string' || !text.trim() || !externalId(uuid, uuidPattern)) throw deliveryError('invalid_input', false);
  const body = JSON.stringify({ msg_type: 'text', content: JSON.stringify({ text }), uuid });
  if (Buffer.byteLength(body) > 150_000) throw deliveryError('invalid_input', false);

  const timeout = AbortSignal.timeout(15_000);
  const abort = signal ? AbortSignal.any([signal, timeout]) : timeout;
  abort.throwIfAborted();
  const token = await fetchToken(client, config, abort);
  abort.throwIfAborted();
  await checkCurrent?.();
  abort.throwIfAborted();
  takeReplySlot(client, bot, source);

  let response;
  let result;
  try {
    response = await client(base + '/open-apis/im/v1/messages/' + messageId + '/reply', {
      method: 'POST', redirect: 'error', signal: abort, body,
      headers: { Authorization: 'Bearer ' + token, 'Content-Type': 'application/json; charset=utf-8' },
    });
    if (response.status === 401 || response.status === 403) {
      await response.body?.cancel();
      throw deliveryError('upstream_denied', false);
    }
    result = await readUpstream(response);
  } catch (error) {
    if (error.code === 'upstream_denied') throw error;
    throw deliveryError('delivery_unknown', true);
  }

  if (response.status === 429 || upstreamLimits.has(result?.code)) {
    throw deliveryError('rate_limited', true, retryAfter(response.headers));
  }
  // Feishu can still be processing a reply with this UUID.
  if (result?.code === 230049) throw deliveryError('delivery_unknown', true, retryAfter(response.headers));
  if (response.status >= 400 && response.status < 500 && response.status !== 408 && response.status !== 409 ||
      response.ok && Number.isInteger(result?.code) && result.code !== 0) {
    throw deliveryError('upstream_denied', false);
  }

  const sent = result?.data;
  if (!response.ok || result?.code !== 0 || !externalId(sent?.message_id, messagePattern) ||
      (sent.parent_id && !sent.thread_id && sent.parent_id !== messageId) ||
      (sent.sender?.id && sent.sender.id !== bot.appId) ||
      (sent.sender?.tenant_key && sent.sender.tenant_key !== bot.tenantKey)) {
    throw deliveryError('delivery_unknown', true);
  }
  return { status: 'sent', messageId: sent.message_id };
}
