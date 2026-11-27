import {randomBytes, randomUUID} from 'node:crypto';
import {createRequire} from 'node:module';

const require = createRequire(import.meta.url);

export const wecomQrOrigin = 'https://work.weixin.qq.com';
export const wecomSocketUrl = 'wss://openws.work.weixin.qq.com';
const tokenPattern = /^[\x21-\x7e]{1,4096}$/u;
const identifierPattern = /^[A-Za-z0-9_.@-]{1,160}$/u;

export function wecomCredentials(value) {
  if (!identifierPattern.test(value?.botId ?? '') || !tokenPattern.test(value?.secret ?? '')) {
    throw new TypeError('企业微信机器人凭据无效。');
  }
  return {botId: value.botId, secret: value.secret};
}

function responseJson(value) {
  return async response => {
    if (!response.ok || response.redirected) {
      await response.body?.cancel();
      throw new Error('企业微信扫码暂不可用。');
    }
    const result = await response.json();
    if (!result || typeof result !== 'object' || Array.isArray(result)) throw new Error('企业微信响应无效。');
    return value ? value(result) : result;
  };
}

function cleanText(value) {
  return typeof value === 'string' && Buffer.byteLength(value) <= 65_536 ? value : '';
}

export function createWecomTransport({fetch = globalThis.fetch, platform = process.platform,
  createSocket = url => new (require('ws'))(url)} = {}) {
  const sockets = new Set();
  let closed = false;

  async function get(url, signal) {
    const response = await fetch(url, {redirect: 'error', signal: signal || AbortSignal.timeout(15_000)});
    return responseJson()(response);
  }

  async function start(signal) {
    const plat = platform === 'darwin' ? 1 : platform === 'win32' ? 2 : platform === 'linux' ? 3 : 0;
    const url = new URL('/ai/qc/generate', wecomQrOrigin);
    url.search = new URLSearchParams({source: 'wecom-cli', plat: String(plat)}).toString();
    const result = await responseJson(value => {
      if (!value.data?.scode || typeof value.data.auth_url !== 'string') throw new Error('企业微信没有返回扫码授权。');
      return value.data;
    })(await fetch(url, {redirect: 'error', signal: signal || AbortSignal.timeout(15_000)}));
    const {default: QRCode} = await import('qrcode');
    return {code: result.scode, qrUrl: await QRCode.toDataURL(result.auth_url, {scale: 5, margin: 4})};
  }

  async function status(code, signal) {
    const url = new URL('/ai/qc/query_result', wecomQrOrigin);
    url.search = new URLSearchParams({scode: code}).toString();
    return responseJson(value => {
      if (value.data?.status === 'success') {
        return {status: 'success', credentials: wecomCredentials({
          botId: value.data.bot_info?.botid, secret: value.data.bot_info?.secret})};
      }
      return {status: value.data?.status === 'expired' ? 'expired' : 'pending'};
    })(await fetch(url, {redirect: 'error', signal: signal || AbortSignal.timeout(15_000)}));
  }

  function connect(input, {onMessage, onClose = () => {}}) {
    if (closed) throw new Error('企业微信连接器已关闭。');
    const secret = wecomCredentials(input);
    const ws = createSocket(wecomSocketUrl);
    const pending = new Map();
    let disconnectReason = 'disconnected';
    const handle = {
      ready: false,
      async send(sender, text) {
        if (!handle.ready || ws.readyState !== 1) throw new Error('企业微信机器人当前离线。');
        const reqId = 'aibot_send_msg_' + randomUUID();
        await new Promise((resolve, reject) => {
          const timer = setTimeout(() => { pending.delete(reqId); reject(new Error('企业微信回复确认超时。')); }, 15_000);
          pending.set(reqId, {resolve, reject, timer});
          ws.send(JSON.stringify({cmd: 'aibot_send_msg', headers: {req_id: reqId},
            body: {chatid: sender, msgtype: 'markdown', markdown: {content: text}}}));
        });
      },
      close() {
        handle.ready = false;
        sockets.delete(ws);
        ws.close();
      },
    };
    ws.on('open', () => ws.send(JSON.stringify({cmd: 'aibot_subscribe', headers: {req_id: 'aibot_subscribe_' + randomUUID()},
      body: {bot_id: secret.botId, secret: secret.secret}})));
    ws.on('message', raw => {
      let frame;
      try { frame = JSON.parse(Buffer.isBuffer(raw) ? raw.toString('utf8') : String(raw)); } catch { return; }
      const requestId = frame.headers?.req_id;
      if (requestId?.startsWith('aibot_subscribe_')) {
        handle.ready = frame.errcode === 0;
        return;
      }
      const reply = pending.get(requestId);
      if (reply) {
        clearTimeout(reply.timer);
        pending.delete(requestId);
        if (frame.errcode === 0) reply.resolve();
        else reply.reject(new Error('企业微信未能确认消息送达。'));
        return;
      }
      if (frame.cmd === 'aibot_event_callback' && frame.body?.event?.eventtype === 'disconnected_event') {
        handle.ready = false;
        disconnectReason = 'replaced';
        ws.close();
        return;
      }
      if (frame.cmd !== 'aibot_msg_callback') return;
      const body = frame.body;
      const sender = body?.from?.userid;
      if (body?.aibotid !== secret.botId || body.chattype !== 'single' || !identifierPattern.test(sender ?? '') ||
          body.msgtype !== 'text' || typeof body.msgid !== 'string' || !/^[A-Za-z0-9_.@-]{1,160}$/u.test(body.msgid)) return;
      const text = cleanText(body.text?.content);
      if (text) onMessage({id: body.msgid, sender, text});
    });
    ws.on('close', () => {
      handle.ready = false;
      sockets.delete(ws);
      for (const reply of pending.values()) {
        clearTimeout(reply.timer);
        reply.reject(new Error('企业微信连接已断开。'));
      }
      pending.clear();
      onClose(disconnectReason);
    });
    ws.on('error', () => {});
    sockets.add(ws);
    return handle;
  }

  async function close() {
    closed = true;
    for (const ws of sockets) ws.close();
    sockets.clear();
  }
  return {start, status, connect, close};
}
