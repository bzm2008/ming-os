import {createRequire} from 'node:module';
import {createHash, randomUUID} from 'node:crypto';

const require = createRequire(import.meta.url);
const accounts = {
  feishu: 'https://accounts.feishu.cn',
  lark: 'https://accounts.larksuite.com',
};
const apiOrigins = {
  feishu: 'https://open.feishu.cn',
  lark: 'https://open.larksuite.com',
};
const openIdPattern = /^ou_[A-Za-z0-9_-]{1,120}$/u;
const appIdPattern = /^cli_[0-9a-fA-F]{16}$/u;
const secretPattern = /^[\x21-\x7e]{1,256}$/u;
const messageIdPattern = /^om_[A-Za-z0-9_-]{1,197}$/u;

export function feishuBotCredentials(value) {
  if (!appIdPattern.test(value?.appId ?? '') || !secretPattern.test(value?.appSecret ?? '') ||
      !openIdPattern.test(value?.openId ?? '') || !Object.hasOwn(accounts, value?.domain)) {
    throw new TypeError('飞书 PersonalAgent 授权信息无效。');
  }
  return {appId: value.appId, appSecret: value.appSecret, openId: value.openId, domain: value.domain};
}

function requestJson(result = value => value) {
  return async response => {
    let value;
    try { value = await response.json(); } catch { throw new Error('飞书返回了无效的授权响应。'); }
    if (!value || typeof value !== 'object' || Array.isArray(value)) throw new Error('飞书返回了无效的授权响应。');
    return result(value, response);
  };
}

function validateVerificationUrl(value) {
  let url;
  try { url = new URL(value); } catch { throw new Error('飞书没有返回可用的扫码链接。'); }
  if (url.protocol !== 'https:' || !Object.values(accounts).some(origin => new URL(origin).host === url.host) ||
      url.username || url.password || url.hash) throw new Error('飞书返回的扫码地址无效。');
  return url.href;
}

function boundedText(value) {
  if (typeof value !== 'string' || Buffer.byteLength(value) > 8000) return '';
  return value.replace(/[\u0000-\u0008\u000b\u000c\u000e-\u001f\u007f]/gu, '').trim();
}

export function normalizeFeishuBotMessage(event, credentials) {
  const sender = event?.sender;
  const message = event?.message;
  if (event?.event_type && event.event_type !== 'im.message.receive_v1' ||
      event?.app_id && event.app_id !== credentials.appId ||
      sender?.sender_type !== 'user' || sender?.tenant_key && event.tenant_key && sender.tenant_key !== event.tenant_key ||
      sender?.sender_id?.open_id !== credentials.openId || message?.chat_type !== 'p2p' ||
      message?.message_type !== 'text' || !messageIdPattern.test(message?.message_id ?? '')) return null;
  let content;
  try { content = typeof message.content === 'string' ? JSON.parse(message.content) : message.content; } catch { return null; }
  const text = boundedText(content?.text);
  return text ? {id: message.message_id, sender: credentials.openId, text} : null;
}

export function createFeishuBotTransport({fetch = globalThis.fetch, loadSdk = async () => {
  try { return await import('@larksuiteoapi/node-sdk'); }
  catch { return require('@larksuiteoapi/node-sdk'); }
}} = {}) {
  const clients = new Set();
  let closed = false;

  async function postRegistration(domain, values, signal) {
    const response = await fetch(accounts[domain] + '/oauth/v1/app/registration', {
      method: 'POST', redirect: 'error', signal: signal || AbortSignal.timeout(12_000),
      headers: {'content-type': 'application/x-www-form-urlencoded'},
      body: new URLSearchParams(values),
    });
    return requestJson((result, received) => {
      if (!received.ok && !result.error) throw new Error('飞书扫码授权暂不可用。');
      return result;
    })(response);
  }

  async function start(signal) {
    const initialized = await postRegistration('feishu', {action: 'init'}, signal);
    if (!Array.isArray(initialized.supported_auth_methods) || !initialized.supported_auth_methods.includes('client_secret')) {
      throw new Error('当前飞书账户不支持 PersonalAgent 客户端凭据授权。');
    }
    const result = await postRegistration('feishu', {
      action: 'begin', archetype: 'PersonalAgent', auth_method: 'client_secret', request_user_info: 'open_id',
    }, signal);
    if (typeof result.device_code !== 'string' || result.device_code.length > 2048) throw new Error('飞书没有返回有效的设备授权码。');
    const interval = Number(result.interval);
    const expiresIn = Number(result.expire_in);
    const verificationUrl = validateVerificationUrl(result.verification_uri_complete);
    const {default: QRCode} = await import('qrcode');
    return {
      domain: 'feishu', deviceCode: result.device_code, verificationUrl,
      qrUrl: await QRCode.toDataURL(verificationUrl, {scale: 5, margin: 4}),
      interval: Number.isInteger(interval) ? Math.max(1000, Math.min(interval, 60) * 1000) : 5000,
      expiresIn: Number.isInteger(expiresIn) ? Math.max(60, Math.min(expiresIn, 1800)) * 1000 : 600_000,
    };
  }

  async function status(flow, signal) {
    if (flow.nextPollAt > Date.now()) return {status: 'pending'};
    flow.nextPollAt = Date.now() + flow.interval;
    const result = await postRegistration(flow.domain, {action: 'poll', device_code: flow.deviceCode}, signal);
    if (result.user_info?.tenant_brand === 'lark' && flow.domain !== 'lark') {
      flow.domain = 'lark';
      return {status: 'pending'};
    }
    if (result.client_id && result.client_secret && result.user_info?.open_id) {
      const credentials = feishuBotCredentials({
        appId: result.client_id, appSecret: result.client_secret,
        openId: result.user_info.open_id, domain: flow.domain,
      });
      return {status: 'connected', credentials};
    }
    if (result.error === 'access_denied') return {status: 'denied', message: '已拒绝飞书授权。'};
    if (result.error === 'expired_token') return {status: 'expired', message: '飞书授权已过期，请重新扫码。'};
    if (result.error === 'slow_down') flow.interval = Math.min(flow.interval + 5000, 60_000);
    if (result.error && !['authorization_pending', 'slow_down'].includes(result.error)) {
      throw new Error('飞书授权失败。');
    }
    return {status: 'pending'};
  }

  async function connect(input, {onMessage, onClose = () => {}} = {}) {
    if (closed) throw new Error('飞书连接器已关闭。');
    const credentials = feishuBotCredentials(input);
    const sdk = await loadSdk();
    if (!sdk.WSClient || !sdk.EventDispatcher || !sdk.Domain) throw new Error('飞书长连接 SDK 不完整。');
    const dispatcher = new sdk.EventDispatcher({});
    const listeners = new Set();
    dispatcher.register({'im.message.receive_v1': async event => {
      const normalized = normalizeFeishuBotMessage(event, credentials);
      if (normalized) await onMessage(normalized);
    }});
    let isReady = false;
    let hasClosed = false;
    let resolveReady;
    let rejectReady;
    const ready = new Promise((resolve, reject) => { resolveReady = resolve; rejectReady = reject; });
    const client = new sdk.WSClient({
      appId: credentials.appId, appSecret: credentials.appSecret,
      domain: credentials.domain === 'lark' ? sdk.Domain.Lark : sdk.Domain.Feishu,
      autoReconnect: true, handshakeTimeoutMs: 15_000, source: 'MingTea',
      onReady: () => { isReady = true; resolveReady(); },
      onError: error => { if (!isReady) rejectReady(error); else onClose('disconnected'); },
      onReconnecting: () => { isReady = false; onClose('disconnected'); },
      onReconnected: () => { isReady = true; },
    });
    const handle = {
      get ready() { return isReady; },
      async start() { await client.start({eventDispatcher: dispatcher}); },
      async waitUntilReady() {
        const timer = AbortSignal.timeout(20_000);
        await Promise.race([ready, new Promise((_, reject) => timer.addEventListener('abort', () => reject(new Error('飞书长连接超时。')), {once: true}))]);
      },
      async sendMessage(event) {
        await dispatcher.invoke(event, {needCheck: false});
      },
      close() {
        if (hasClosed) return;
        hasClosed = true;
        isReady = false;
        clients.delete(client);
        client.close({force: true});
        onClose('disconnected');
      },
    };
    clients.add(client);
    return handle;
  }

  async function reply(input, {messageId, text, dispatchId}, signal) {
    const credentials = feishuBotCredentials(input);
    if (!messageIdPattern.test(messageId ?? '') || typeof text !== 'string' || !text.trim() ||
        Buffer.byteLength(text) > 8000 || !/^[A-Za-z0-9_-]{1,50}$/u.test(dispatchId ?? '')) {
      throw new Error('飞书私聊回复参数无效。');
    }
    const base = apiOrigins[credentials.domain];
    const tokenResponse = await fetch(base + '/open-apis/auth/v3/tenant_access_token/internal', {
      method: 'POST', redirect: 'error', signal: signal || AbortSignal.timeout(15_000),
      headers: {'content-type': 'application/json; charset=utf-8'},
      body: JSON.stringify({app_id: credentials.appId, app_secret: credentials.appSecret}),
    });
    const tokenResult = await requestJson()(tokenResponse);
    if (!tokenResponse.ok || tokenResult.code !== 0 || typeof tokenResult.tenant_access_token !== 'string') {
      throw new Error('飞书机器人授权无效。');
    }
    const response = await fetch(base + '/open-apis/im/v1/messages/' + encodeURIComponent(messageId) + '/reply', {
      method: 'POST', redirect: 'error', signal: signal || AbortSignal.timeout(15_000),
      headers: {authorization: 'Bearer ' + tokenResult.tenant_access_token, 'content-type': 'application/json; charset=utf-8'},
      body: JSON.stringify({msg_type: 'text', content: JSON.stringify({text: text.trim()}), uuid: dispatchId}),
    });
    const value = await requestJson()(response);
    if (!response.ok || value.code !== 0) {
      const error = new Error('飞书未能确认回复送达。');
      error.code = [230020, 230049].includes(value.code) ? 'delivery_unknown' : 'upstream_error';
      throw error;
    }
    return {status: 'sent'};
  }

  async function close() {
    closed = true;
    for (const client of clients) client.close({force: true});
    clients.clear();
  }
  return {start, status, connect, reply, close};
}
