import { timingSafeEqual } from 'node:crypto';

const origin = 'https://open.feishu.cn';
const tokenPath = '/open-apis/auth/v3/tenant_access_token/internal';
const documentPath = '/open-apis/docx/v1/documents/';
const maxResponse = 1024 * 1024;
const maxText = 24_000;
const maxEvent = 128 * 1024;
const limitWindow = 1000;
const readsPerWindow = 5;
const identifier = /^[A-Za-z0-9_-]{1,200}$/u;

export const feishuReadMethod = Object.freeze({
  connectorId: 'feishu',
  methodId: 'feishu.doc.read',
  title: '读取飞书文档纯文本',
  actionClass: 'read',
  risk: 'low',
  scopes: Object.freeze(['docx:document:readonly']),
  idempotent: true,
  preview: '用所选飞书账号读取指定文档的纯文本。',
  requiresConfirm: false,
  billing: 'none',
  rateLimit: Object.freeze({ max: readsPerWindow, windowMs: limitWindow }),
});

export function connectorError(code, message) {
  return Object.assign(new Error(message), { code });
}

export function externalId(value, pattern = identifier) {
  return typeof value === 'string' && pattern.test(value);
}

export function documentInput(value) {
  if (!externalId(value?.documentId, /^[A-Za-z0-9_-]{1,128}$/u)) {
    throw connectorError('invalid_input', '请输入飞书云文档 ID。');
  }
  return value.documentId;
}

async function readJson(response) {
  if (!response.body) throw connectorError('upstream_error', '飞书未返回可用的数据。');
  const chunks = [];
  let size = 0;
  const reader = response.body.getReader();
  try {
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      size += value.byteLength;
      if (size > maxResponse) {
        await reader.cancel();
        throw connectorError('response_too_large', '飞书响应超过读取上限。');
      }
      chunks.push(Buffer.from(value));
    }
    return JSON.parse(Buffer.concat(chunks).toString('utf8'));
  } finally {
    reader.releaseLock();
  }
}

export function createFeishuReader({ fetch: request, now, resolveSecret }) {
  const tokens = new Map();
  const schedules = new Map();

  async function call(path, init) {
    try {
      const response = await request(origin + path, {
        ...init, redirect: 'error', signal: AbortSignal.timeout(15_000),
      });
      if (response.status === 401 || response.status === 403) {
        await response.body?.cancel();
        throw connectorError('upstream_denied', '飞书拒绝访问，请检查应用权限和文档授权。');
      }
      if (response.status === 429) {
        await response.body?.cancel();
        throw connectorError('rate_limited', '飞书请求过于频繁，请稍后再试。');
      }
      if (response.status === 400) {
        const failure = await readJson(response);
        if (failure?.code === 99991400) throw connectorError('rate_limited', '飞书请求过于频繁，请稍后再试。');
        throw connectorError('upstream_denied', '飞书拒绝访问，请检查应用权限和文档 ID。');
      }
      if (!response.ok) {
        await response.body?.cancel();
        throw connectorError('upstream_error', '飞书暂时无法处理请求。');
      }
      return await readJson(response);
    } catch (error) {
      if (['upstream_denied', 'rate_limited', 'upstream_error', 'response_too_large'].includes(error.code)) throw error;
      throw connectorError('upstream_error', '暂时无法读取飞书，请稍后重试。');
    }
  }

  async function authorize(ref) {
    const secret = await resolveSecret('feishu-doc', ref);
    if (!externalId(secret?.appId, /^cli_[A-Za-z0-9_-]{1,120}$/u) ||
        typeof secret?.appSecret !== 'string' || !/^[\x21-\x7e]{1,256}$/u.test(secret.appSecret)) {
      throw connectorError('credentials_unavailable', '系统密钥环中没有可用的飞书应用凭据。');
    }
    const result = await call(tokenPath, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ app_id: secret.appId, app_secret: secret.appSecret }),
    });
    if (result?.code !== 0 || !/^[\x21-\x7e]{1,1024}$/u.test(result.tenant_access_token ?? '') ||
        !Number.isFinite(result.expire) || result.expire <= 0) {
      throw connectorError('credentials_unavailable', '飞书未签发可用的应用令牌。');
    }
    return {
      appId: secret.appId,
      token: result.tenant_access_token,
      expires: now() + Math.max(0, Math.min(result.expire, 7200) - 60) * 1000,
    };
  }

  async function accessToken(account) {
    const current = tokens.get(account.id);
    if (current?.ref === account.credentialRef && current.expires > now()) return current;
    if (current?.ref === account.credentialRef && current.pending) return current.pending;
    const next = { ref: account.credentialRef };
    tokens.set(account.id, next);
    next.pending = authorize(account.credentialRef).then(token => {
      Object.assign(next, token);
      return next;
    }).catch(error => {
      if (tokens.get(account.id) === next) tokens.delete(account.id);
      throw error;
    }).finally(() => { next.pending = undefined; });
    return next.pending;
  }

  function takeReadSlot(appId) {
    const at = now();
    for (const [key, slots] of schedules) {
      if (slots.at(-1) <= at - limitWindow) schedules.delete(key);
    }
    const slots = (schedules.get(appId) ?? []).filter(time => time > at - limitWindow);
    if (slots.length >= readsPerWindow) throw connectorError('rate_limited', '请求过于频繁，请稍后再试。');
    slots.push(at);
    schedules.set(appId, slots);
  }

  return {
    forget(id) { tokens.delete(id); },
    close() { tokens.clear(); schedules.clear(); },
    async read(account, documentId, validateGrant) {
      const access = await accessToken(account);
      validateGrant();
      takeReadSlot(access.appId);
      let result;
      try {
        result = await call(documentPath + documentId + '/raw_content', {
          method: 'GET', headers: { Authorization: 'Bearer ' + access.token },
        });
      } catch (error) {
        if (error.code === 'upstream_denied' && tokens.get(account.id) === access) tokens.delete(account.id);
        throw error;
      }
      validateGrant();
      if (result?.code !== 0 || typeof result?.data?.content !== 'string') {
        throw connectorError('upstream_denied', '飞书未返回文档内容，请检查文档 ID 和应用权限。');
      }
      const text = result.data.content;
      const cut = text.charCodeAt(maxText - 1);
      const end = text.length > maxText && cut >= 0xd800 && cut <= 0xdbff ? maxText - 1 : maxText;
      return { documentId, text: text.slice(0, end), truncated: text.length > maxText, trust: 'external' };
    },
  };
}

function parseEvent(raw) {
  if (!(typeof raw === 'string' || Buffer.isBuffer(raw)) || Buffer.byteLength(raw) > maxEvent) {
    throw connectorError('invalid_event', '飞书事件格式或大小无效。');
  }
  try {
    const event = JSON.parse(String(raw));
    if (event && typeof event === 'object' && !Array.isArray(event) && !Object.hasOwn(event, 'encrypt')) return event;
  } catch { /* Return the same error for every malformed body. */ }
  throw connectorError('invalid_event', '飞书事件格式无效或使用了加密回调。');
}

function verifyToken(expected, presented) {
  if (typeof expected !== 'string' || !expected.length || Buffer.byteLength(expected) > 256) {
    throw connectorError('credentials_unavailable', '系统密钥环中没有可用的飞书回调凭据。');
  }
  if (typeof presented !== 'string' || Buffer.byteLength(presented) > 256) return false;
  const left = Buffer.from(expected);
  const right = Buffer.from(presented);
  return left.length === right.length && timingSafeEqual(left, right);
}

export function verifyFeishuEvent(raw, verificationToken) {
  const payload = parseEvent(raw);
  const token = payload.type === 'url_verification' ? payload.token : payload.header?.token;
  if (!verifyToken(verificationToken, token)) throw connectorError('verification_failed', '飞书事件验证失败。');
  if (payload.type === 'url_verification') {
    if (typeof payload.challenge !== 'string' || !payload.challenge.length || payload.challenge.length > 512) {
      throw connectorError('invalid_event', '飞书校验请求格式无效。');
    }
    return { challenge: payload.challenge };
  }
  return { payload };
}

export function normalizeFeishuMessage(payload, bot) {
  const { header, event } = payload;
  if (payload.schema !== '2.0' || header?.app_id !== bot.appId || header?.tenant_key !== bot.tenantKey) {
    throw connectorError('verification_failed', '飞书事件验证失败。');
  }
  if (header.event_type !== 'im.message.receive_v1') return null;
  const { message, sender } = event ?? {};
  const senderId = sender?.sender_id?.open_id;
  if (sender?.sender_type !== 'user' || sender.tenant_key && sender.tenant_key !== bot.tenantKey ||
      message?.message_type !== 'text' || !externalId(senderId) || !externalId(header.event_id) ||
      !externalId(message.message_id) || !externalId(message.chat_id)) return null;
  const group = message.chat_type === 'group';
  if (!group && message.chat_type !== 'p2p') return null;
  if (!group && !bot.directAllowlist.includes(senderId) ||
      group && !bot.groupAllowlist.includes(message.chat_id)) return null;
  const mention = Array.isArray(message.mentions) ?
    message.mentions.find(item => item?.id?.open_id === bot.botOpenId &&
      typeof item?.key === 'string' && /^@_user_[0-9]+$/u.test(item.key)) : null;
  if (group && !mention) return null;
  let text;
  try {
    text = typeof message.content === 'string' ? JSON.parse(message.content)?.text : undefined;
  } catch { return null; }
  if (typeof text !== 'string' || text.length > 8000) return null;
  if (mention) text = text.replaceAll(mention.key, '');
  text = text.replace(/[\u0000-\u0008\u000b\u000c\u000e-\u001f\u007f]/gu, '').trim();
  if (!text) return null;
  return {
    eventId: header.event_id, messageId: message.message_id,
    conversationKey: group ? 'group:' + message.chat_id : 'c2c:' + senderId,
    senderId, text,
  };
}
