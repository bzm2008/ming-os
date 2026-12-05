import { connectorError } from './connector-feishu.mjs';

const platforms = new Set(['wechat', 'wecom', 'qq', 'feishu']);
const identifier = /^[A-Za-z0-9_-]{1,160}$/u;

function invalid() { throw connectorError('invalid_input', '即时通讯绑定参数无效。'); }

export function initializeImBindings(db) {
  db.exec(`CREATE TABLE IF NOT EXISTS connector_im_bindings (
    id TEXT PRIMARY KEY, platform TEXT NOT NULL CHECK(platform IN ('wechat','wecom','qq','feishu')),
    workerId TEXT NOT NULL UNIQUE, status TEXT NOT NULL, qrUrl TEXT, expiresAt TEXT,
    accountLabel TEXT, providerRef TEXT, createdAt TEXT NOT NULL, updatedAt TEXT NOT NULL
  )`);
  const columns = db.prepare('PRAGMA table_info(connector_im_bindings)').all().map(row => row.name);
  for (const [name, type] of [['qrUrl', 'TEXT'], ['expiresAt', 'TEXT'], ['accountLabel', 'TEXT'], ['providerRef', 'TEXT'], ['ownerId', 'TEXT']]) {
    if (!columns.includes(name)) db.exec(`ALTER TABLE connector_im_bindings ADD COLUMN ${name} ${type}`);
  }
}

export function createImBinding({db, fetch = globalThis.fetch, imHubUrl, imHubToken, imSession, providers = {}, wechat, now = Date.now}) {
  const baseUrl = typeof imHubUrl === 'string' ? imHubUrl.replace(/\/$/u, '') : '';
  const time = () => new Date(now()).toISOString();
  providers = {...providers, ...(wechat ? {wechat} : {})};
  const localProviders = Object.values(providers);
  const providerFor = (userId, id) => userId && localProviders.find(provider => provider.find(userId, id));

  async function identity() {
    if (!imSession) {
      if (baseUrl) return {url: baseUrl, token: imHubToken, userId: null};
      throw connectorError('upstream_error', '即时通讯绑定服务尚未配置。');
    }
    try {
      const value = await imSession();
      const url = new URL(value.hubUrl);
      if (url.protocol !== 'https:' && !(url.protocol === 'http:' && ['127.0.0.1', 'localhost', '[::1]'].includes(url.hostname)) ||
          url.username || url.password || !identifier.test(value.userId || '') || !value.token) throw new Error('invalid_im_session');
      return {url: url.origin, token: value.token, userId: value.userId};
    } catch {
      throw connectorError('upstream_error', '请先登录 SCA 账户并确认 IM 服务可用。');
    }
  }

  async function request(url, init, account) {
    let response;
    try {
      const headers = new Headers(init?.headers || {});
      if (account.token) headers.set('authorization', 'Bearer ' + account.token);
      response = await fetch(new URL(url, account.url), {redirect: 'error', signal: AbortSignal.timeout(15_000), ...init, headers});
    }
    catch { throw connectorError('upstream_error', '即时通讯绑定服务暂不可用。'); }
    if (!response.ok) {
      if (response.status === 503) {
        await response.body?.cancel();
        throw connectorError('upstream_error', '此平台的扫码绑定暂不可用。');
      }
      await response.body?.cancel();
      throw connectorError('upstream_error', '即时通讯绑定服务请求失败。');
    }
    try { return await response.json(); }
    catch { throw connectorError('upstream_error', '即时通讯绑定服务返回无效数据。'); }
  }

  function binding(id, account) {
    if (typeof id !== 'string' || !identifier.test(id)) invalid();
    const row = db.prepare('SELECT * FROM connector_im_bindings WHERE id=? AND ownerId IS ?').get(id, account.userId);
    if (!row) throw connectorError('not_found', '找不到即时通讯绑定。');
    return row;
  }

  function publicResult(result, row) {
    const qrUrl = result.qrUrl ?? result.qr_url ?? row.qrUrl;
    const expiresAt = result.expiresAt ?? result.expires_at ?? row.expiresAt;
    const accountLabel = result.accountLabel ?? result.account_label ?? row.accountLabel;
    const providerRef = result.providerRef ?? result.provider_ref ?? row.providerRef;
    return {
      id: row.id, platform: row.platform, status: result.status ?? row.status,
      ...(typeof qrUrl === 'string' ? {qrUrl} : {}),
      ...(typeof expiresAt === 'string' ? {expiresAt} : {}),
      ...(typeof accountLabel === 'string' ? {accountLabel} : {}),
      ...(typeof providerRef === 'string' ? {providerRef} : {}),
      ...(typeof result.message === 'string' ? {message: result.message} : {}),
    };
  }

  async function start({platform}) {
    if (!platforms.has(platform)) invalid();
    const account = await identity();
    if (account.userId && providers[platform]) return providers[platform].start(account.userId);
    const result = await request('/api/im/bind/start', {
      method: 'POST', headers: {'content-type': 'application/json'},
      body: JSON.stringify({platform, client: 'desktop'}),
    }, account);
    const workerId = result?.id ?? result?.bindId ?? result?.bindingId;
    if (typeof workerId !== 'string' || !identifier.test(workerId)) {
      throw connectorError('upstream_error', '即时通讯绑定服务返回无效数据。');
    }
    const id = workerId;
    const timestamp = time();
    const status = typeof result.status === 'string' ? result.status : 'pending';
    const qrUrl = result.qrUrl ?? result.qr_url;
    const expiresAt = result.expiresAt ?? result.expires_at;
    const accountLabel = result.accountLabel ?? result.account_label;
    const providerRef = result.providerRef ?? result.provider_ref;
    db.prepare('INSERT INTO connector_im_bindings(id,platform,workerId,status,qrUrl,expiresAt,accountLabel,providerRef,createdAt,updatedAt,ownerId) VALUES(?,?,?,?,?,?,?,?,?,?,?)')
      .run(id, platform, workerId, status, qrUrl ?? null, expiresAt ?? null, accountLabel ?? null, providerRef ?? null, timestamp, timestamp, account.userId);
    const row = db.prepare('SELECT * FROM connector_im_bindings WHERE id=?').get(id);
    return publicResult(result, row);
  }

  async function status({id}) {
    if (typeof id !== 'string' || !identifier.test(id)) invalid();
    const account = await identity();
    const provider = providerFor(account.userId, id);
    if (provider) return provider.status(account.userId, id);
    const row = binding(id, account);
    const result = await request('/api/im/bind/' + encodeURIComponent(row.workerId), {method: 'GET'}, account);
    if (typeof result.status === 'string') db.prepare(`UPDATE connector_im_bindings SET status=?,qrUrl=?,expiresAt=?,accountLabel=?,providerRef=?,updatedAt=? WHERE id=?`)
      .run(result.status, result.qrUrl ?? result.qr_url ?? row.qrUrl, result.expiresAt ?? result.expires_at ?? row.expiresAt,
        result.accountLabel ?? result.account_label ?? row.accountLabel, result.providerRef ?? result.provider_ref ?? row.providerRef, time(), id);
    return publicResult(result, row);
  }

  async function finish({id}, operation) {
    if (typeof id !== 'string' || !identifier.test(id)) invalid();
    const account = await identity();
    const provider = providerFor(account.userId, id);
    if (provider) {
      return provider.finish(account.userId, id, operation === '/cancel' ? 'cancelled' : 'disconnected');
    }
    const row = binding(id, account);
    const result = await request('/api/im/bind/' + encodeURIComponent(row.workerId) + operation, {
      method: operation === '/cancel' ? 'POST' : 'DELETE',
    }, account);
    db.prepare('UPDATE connector_im_bindings SET status=?,updatedAt=? WHERE id=?')
      .run(operation === '/cancel' ? 'cancelled' : 'disconnected', time(), id);
    return publicResult({...(result && typeof result === 'object' ? result : {}),
      status: operation === '/cancel' ? 'cancelled' : 'disconnected'}, row);
  }

  async function list() {
    let account;
    try { account = await identity(); } catch { return []; }
    const rows = db.prepare('SELECT id,platform,status,qrUrl,expiresAt,accountLabel,providerRef,createdAt,updatedAt FROM connector_im_bindings WHERE ownerId IS ? ORDER BY rowid DESC')
      .all(account.userId).map(row => ({...row}));
    if (!account.userId) return rows;
    return [...(account.userId ? localProviders.flatMap(provider => provider.list(account.userId)) : []),
      ...rows.filter(row => !providers[row.platform] || !account.userId)];
  }

  async function verify({id, code}) {
    if (!providers.wechat || typeof id !== 'string' || !identifier.test(id) || typeof code !== 'string' || !/^\d{4,8}$/u.test(code)) invalid();
    const account = await identity();
    if (!account.userId) throw connectorError('authorization_required', '请先登录 SCA 账户。');
    return providers.wechat.status(account.userId, id, code);
  }

  return {start, status, verify, cancel: input => finish(input, '/cancel'), disconnect: input => finish(input, ''), list};
}
