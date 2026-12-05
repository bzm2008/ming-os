import { storeConnectorSecret } from './connector-secrets.mjs';

// PersonalAgent device registration follows the Feishu CLI's public protocol.
// https://github.com/larksuite/cli/blob/main/internal/auth/app_registration.go
const registration = 'https://accounts.feishu.cn/oauth/v1/app/registration';
const appPattern = /^cli_[A-Za-z0-9_-]{1,52}$/u;
function verificationUrl(result) {
  const value = result.verification_uri_complete || result.verification_uri;
  const url = new URL(value);
  if (url.origin !== 'https://open.feishu.cn' || url.username || url.password) throw new Error('飞书授权地址无法验证。');
  return url.href;
}

export function createFeishuLink({ runtime, fetch: request = globalThis.fetch,
  store = storeConnectorSecret, now = Date.now } = {}) {
  let ticket;
  let pending;
  let operation;
  let closed = false;

  async function call(form) {
    const response = await request(registration, {
      method: 'POST', body: new URLSearchParams(form), redirect: 'error',
      headers: {'Content-Type':'application/x-www-form-urlencoded'}, signal: AbortSignal.timeout(15_000),
    });
    if (!response.body) throw new Error('飞书授权服务未返回数据。');
    let size = 0;
    const chunks = [];
    for await (const bytes of response.body) {
      size += bytes.byteLength;
      if (size > 64 * 1024) throw new Error('飞书授权响应过大。');
      chunks.push(bytes);
    }
    const result = JSON.parse(Buffer.concat(chunks).toString('utf8'));
    if (!result || typeof result !== 'object' || Array.isArray(result)) throw new Error('飞书授权响应无效。');
    if (!response.ok && !result.error) throw new Error('飞书授权服务暂时不可用。');
    return result;
  }

  async function begin() {
    if (closed) throw new Error('关联已关闭。');
    if (pending?.status === 'pending' && ticket.deadline > now()) return pending;
    const result = await call({action:'begin', archetype:'PersonalAgent', auth_method:'client_secret', request_user_info:'open_id tenant_brand'});
    if (closed) throw new Error('关联已关闭。');
    if (result.error || typeof result.device_code !== 'string' || !/^[\x21-\x7e]{1,4096}$/u.test(result.device_code) ||
      typeof result.user_code !== 'string' || !/^[A-Za-z0-9_-]{1,64}$/u.test(result.user_code)) {
      throw new Error('飞书暂时无法发起关联，请稍后重试。');
    }
    const interval = Math.max(1, Math.min(60, Number(result.interval) || 5)) * 1000;
    ticket = {code:result.device_code, interval, next:now() + interval,
      deadline:now() + Math.max(1,Math.min(900, Number(result.expire_in ?? result.expires_in) || 600)) * 1000};
    pending = {status:'pending', userCode:result.user_code,
      verificationUrl:verificationUrl(result),
      message:'在飞书官方页面确认创建并关联个人应用。文档需要向该应用开放访问权限。'};
    return pending;
  }

  async function poll() {
    if (!ticket || pending?.status !== 'pending' || closed) return pending ?? {status:'idle'};
    if (now() >= ticket.deadline) return (pending = {status:'expired',message:'飞书关联已过期，请重试。'});
    if (now() < ticket.next) return pending;
    ticket.next = now() + ticket.interval;
    const result = await call({action:'poll',device_code:ticket.code});
    if (closed) return {status:'idle'};
    if (result.user_info?.tenant_brand && result.user_info.tenant_brand !== 'feishu') {
      return (pending = {status:'failed',message:'请使用飞书账号关联。当前连接器使用飞书国内服务。'});
    }
    if (result.error === 'authorization_pending') return pending;
    if (result.error === 'slow_down') { ticket.interval = Math.min(60_000,ticket.interval + 5000); ticket.next = now() + ticket.interval; return pending; }
    if (['expired_token','invalid_grant'].includes(result.error)) return (pending = {status:'expired',message:'飞书关联已过期，请重试。'});
    if (result.error) return (pending = {status:'failed',message:result.error === 'access_denied' ? '飞书关联未获允许。' : '飞书关联失败，请重试。'});
    if (!appPattern.test(result.client_id ?? '') || typeof result.client_secret !== 'string' || !/^[\x21-\x7e]{1,256}$/u.test(result.client_secret)) return pending;
    const reference = 'feishu_' + result.client_id.slice(4);
    await store('feishu-doc',reference,Buffer.from(JSON.stringify({appId:result.client_id,appSecret:result.client_secret})));
    if (closed) return {status:'idle'};
    const inventory = await runtime.dispatch('connector.list');
    const old = inventory.accounts.find(account => account.connectorId === 'feishu' && account.credentialRef === reference);
    const account = await runtime.dispatch('connector.account.save', { ...(old && {id:old.id}),
      connectorId:'feishu',label:'飞书个人应用',credentialRef:reference,enabled:true });
    await runtime.dispatch('connector.method.set',{accountId:account.id,methodId:'feishu.doc.read',allowed:true});
    pending = {status:'connected',accountId:account.id,username:'飞书个人应用'};
    ticket = undefined;
    return pending;
  }

  function run(fn) {
    if (operation) return operation;
    operation = Promise.resolve().then(fn).finally(() => {operation = undefined;});
    return operation;
  }
  return {start:() => run(begin), status:() => run(poll),
    verificationUrl:() => pending?.status === 'pending' && ticket?.deadline > now() ? pending.verificationUrl : undefined,
    close() {closed = true; ticket = undefined; pending = undefined;},
  };
}
