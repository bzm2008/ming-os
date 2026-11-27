import { randomBytes } from 'node:crypto';
import { connectorError } from './connector-feishu.mjs';

export const ilinkOrigin = 'https://ilinkai.weixin.qq.com';
const domain = 'weixin.qq.com';
const version = '2.4.10';
const maxResponse = 4 * 1024 * 1024;
const accountId = /^[A-Za-z0-9_.@-]{1,160}$/u;
const token = /^[\x21-\x7e]{1,4096}$/u;

export function ilinkUrl(value) {
  const url = new URL(value);
  if (url.protocol !== 'https:' || url.port || url.username || url.password || url.search || url.hash ||
      url.pathname !== '/' || !(url.hostname === domain || url.hostname.endsWith('.' + domain)) ||
      !/^[a-z0-9.-]+$/u.test(url.hostname)) throw new TypeError('微信服务地址无效。');
  return url.origin;
}

export function wechatCredentials(value) {
  if (typeof value?.token !== 'string' || !token.test(value.token) ||
      typeof value.botId !== 'string' || !accountId.test(value.botId) || typeof value.userId !== 'string' || !accountId.test(value.userId)) {
    throw connectorError('invalid_input', '微信授权信息无效。');
  }
  try {
    return {token: value.token, botId: value.botId, userId: value.userId, origin: ilinkUrl(value.origin)};
  } catch {
    throw connectorError('invalid_input', '微信服务地址无效。');
  }
}

export function incomingWechatText(message, secret) {
  if (message?.message_type !== 1 || message.group_id || message.delete_time_ms ||
      message.from_user_id !== secret.userId || message.to_user_id && message.to_user_id !== secret.botId ||
      message.message_state === 1 || !token.test(message.context_token ?? '') || !Array.isArray(message.item_list)) return null;
  const id = /^[0-9]{1,20}$/u.test(message.message_id ?? '') && message.message_id !== '0'
    ? 'server:' + message.message_id : token.test(message.client_id ?? '') ? 'client:' + message.client_id : '';
  if (!id) return null;
  const text = message.item_list.filter(item => item?.type === 1 && typeof item.text_item?.text === 'string')
    .map(item => item.text_item.text).join('\n').trim();
  if (!text || Buffer.byteLength(text) > 65_536) return null;
  return {id, text, context: message.context_token};
}

export function createWechatIlink(fetch) {
  async function request(origin, path, {secret, body, signal, timeout = 15_000} = {}) {
    const headers = new Headers({'iLink-App-Id': 'bot', 'iLink-App-ClientVersion': String(0x02040a)});
    if (body) {
      headers.set('content-type', 'application/json');
      headers.set('AuthorizationType', 'ilink_bot_token');
      headers.set('X-WECHAT-UIN', Buffer.from(String(randomBytes(4).readUInt32BE())).toString('base64'));
    }
    if (secret) headers.set('authorization', 'Bearer ' + secret.token);
    const deadline = AbortSignal.timeout(timeout);
    const response = await fetch(new URL('/ilink/bot/' + path, ilinkUrl(origin)), {
      method: body ? 'POST' : 'GET', headers, redirect: 'error',
      ...(body ? {body: JSON.stringify(body)} : {}),
      signal: signal ? AbortSignal.any([signal, deadline]) : deadline,
    });
    if (!response.ok) {
      await response.body?.cancel();
      if (secret && [401, 403].includes(response.status)) return {errcode: -14};
      throw connectorError('upstream_error', '微信连接服务暂不可用。');
    }
    if (!response.body) throw connectorError('upstream_error', '微信服务返回空响应。');
    const reader = response.body.getReader();
    const decoder = new TextDecoder('utf-8', {fatal: true});
    let raw = '';
    let size = 0;
    try {
      for (;;) {
        const {done, value} = await reader.read();
        if (done) break;
        size += value.byteLength;
        if (size > maxResponse) {
          await reader.cancel();
          throw connectorError('response_too_large', '微信消息批次过大。');
        }
        raw += decoder.decode(value, {stream: true});
      }
    } finally {
      reader.releaseLock();
    }
    const result = JSON.parse(raw + decoder.decode(), (key, value, context) =>
      key === 'message_id' && typeof value === 'number' ? context.source : value);
    if (!result || typeof result !== 'object' || Array.isArray(result)) throw new Error('微信响应无效。');
    return result;
  }

  const base_info = {channel_version: version, bot_agent: 'MingTea/1.0'};

  return {
    async start(signal) {
      const result = await request(ilinkOrigin, 'get_bot_qrcode?bot_type=3', {body: {local_token_list: []}, signal});
      if (!token.test(result.qrcode ?? '') || typeof result.qrcode_img_content !== 'string' ||
          !result.qrcode_img_content || Buffer.byteLength(result.qrcode_img_content) > 2000) {
        throw connectorError('upstream_error', '微信服务没有返回可用二维码。');
      }
      const {default: QRCode} = await import('qrcode');
      return {code: result.qrcode, qrUrl: await QRCode.toDataURL(result.qrcode_img_content, {scale: 5, margin: 4})};
    },
    status(flow, code) {
      const query = new URLSearchParams({qrcode: flow.code});
      if (code) query.set('verify_code', code);
      return request(flow.origin, 'get_qrcode_status?' + query, {timeout: 35_000, signal: flow.abort.signal});
    },
    updates(secret, cursor, signal) {
      return request(secret.origin, 'getupdates', {secret, signal, timeout: 35_000,
        body: {base_info, get_updates_buf: cursor}});
    },
    reply(secret, dispatchId, context, text, signal) {
      return request(secret.origin, 'sendmessage', {secret, signal, body: {base_info, msg: {
        from_user_id: '', to_user_id: secret.userId, client_id: dispatchId, context_token: context,
        message_type: 2, message_state: 2, item_list: [{type: 1, text_item: {text}}],
      }}});
    },
  };
}
