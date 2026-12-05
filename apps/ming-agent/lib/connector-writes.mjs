import { createHash, randomUUID } from 'node:crypto';
import { connectorError, externalId } from './connector-feishu.mjs';

const writeMethodVersion = 1;
const previewLifetime = 5 * 60_000;
const upstreamTimeout = 12_000;
const claimLifetime = 60_000;
const maximumResponse = 128 * 1024;
const accountPattern = /^[A-Za-z0-9_-]{1,120}$/u;
const documentPattern = /^[A-Za-z0-9_-]{1,128}$/u;
const previewPattern = /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/u;

const origin = 'https://open.feishu.cn';
const tokenPath = '/open-apis/auth/v3/tenant_access_token/internal';
const createPath = '/open-apis/docx/v1/documents';

export const feishuCreateMethod = Object.freeze({
  connectorId: 'feishu',
  methodId: 'feishu.doc.create',
  title: '创建飞书文档',
  actionClass: 'write',
  risk: 'medium',
  scopes: Object.freeze(['docx:document']),
  idempotent: false,
  preview: '在所选飞书账号可写的目录中创建空白文档。',
  requiresConfirm: true,
  billing: 'none',
  rateLimit: Object.freeze({ max: 3, windowMs: 60_000 }),
});

export function validateConnectorMethod(method) {
  const safeText = (value, max) => typeof value === 'string' && value.trim() && value.length <= max &&
    !/[\x00-\x1f\x7f]/u.test(value);
  const writes = method?.actionClass === 'write';
  if (!method || !/^[a-z][a-z0-9_-]{0,31}$/u.test(method.connectorId ?? '') ||
      !safeText(method.methodId, 100) || !method.methodId.startsWith(method.connectorId + '.') ||
      !/^[a-z][a-z0-9_-]*(?:\.[a-z][a-z0-9_-]*)+$/u.test(method.methodId) ||
      !safeText(method.title, 160) || !safeText(method.preview, 1600) ||
      !['read', 'write'].includes(method.actionClass) || !['low', 'medium', 'high'].includes(method.risk) ||
      !Array.isArray(method.scopes) || (writes && method.scopes.length === 0) || method.scopes.length > 32 ||
      new Set(method.scopes).size !== method.scopes.length ||
      !method.scopes.every(scope => typeof scope === 'string' && /^[a-z][a-z0-9:_-]{0,99}$/u.test(scope)) ||
      typeof method.requiresConfirm !== 'boolean' || (writes && !method.requiresConfirm) ||
      typeof method.idempotent !== 'boolean' || !['none', 'metered', 'external'].includes(method.billing) ||
      !Number.isSafeInteger(method.rateLimit?.max) || method.rateLimit.max < 1 ||
      !Number.isSafeInteger(method.rateLimit?.windowMs) || method.rateLimit.windowMs < 1) {
    throw connectorError('invalid_method', '连接器方法声明无效。');
  }
  return method;
}

function onlyFields(input, fields) {
  if (!input || typeof input !== 'object' || Array.isArray(input) ||
      Object.keys(input).some(key => !fields.includes(key))) {
    throw connectorError('invalid_input', '连接器写入参数无效。');
  }
}

function createInput(input) {
  onlyFields(input, ['title', 'folderToken']);
  if (typeof input.title !== 'string' || !input.title.trim() || Buffer.byteLength(input.title.trim()) > 255 ||
      /[\x00-\x1f\x7f\u202a-\u202e\u2066-\u2069]/u.test(input.title) ||
      (input.folderToken !== undefined && !externalId(input.folderToken, documentPattern))) {
    throw connectorError('invalid_input', '请输入有效的飞书文档标题和文件夹标识。');
  }
  return { title: input.title.trim(), ...(input.folderToken ? { folderToken: input.folderToken } : {}) };
}

async function boundedResponse(response) {
  if (!response.body) throw new Error('Missing response body');
  const reader = response.body.getReader();
  const chunks = [];
  let size = 0;
  try {
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      size += value.byteLength;
      if (size > maximumResponse) {
        await reader.cancel();
        throw new Error('Response exceeds limit');
      }
      chunks.push(Buffer.from(value));
    }
    return JSON.parse(Buffer.concat(chunks).toString('utf8'));
  } finally {
    reader.releaseLock();
  }
}

const messages = Object.freeze({
  account_changed: '账号或写入授权已改变。请重新生成预览。',
  denied: '飞书拒绝创建文档，请检查权限和目标目录。',
  rate_limited: '创建文档的请求过于频繁。请稍后重新生成预览。',
  expired: '此预览已过期。请重新生成预览。',
  revoked: '此预览已撤销。',
  unknown: '飞书可能已创建文档。请在飞书确认结果。',
  authorization_failed: '无法获取可用的飞书应用令牌。',
  in_progress: '创建请求正在处理。',
});

const schema = `
  CREATE TABLE IF NOT EXISTS connector_write_previews (
    id TEXT PRIMARY KEY, accountId TEXT NOT NULL, accountRevision INTEGER NOT NULL,
    methodId TEXT NOT NULL, methodVersion INTEGER NOT NULL, dedupKey TEXT NOT NULL, payload TEXT,
    status TEXT NOT NULL CHECK(status IN ('pending','in_progress','unknown','succeeded','failed','expired','revoked')),
    createdAt INTEGER NOT NULL, expiresAt INTEGER NOT NULL, confirmedAt INTEGER,
    sentAt INTEGER, finishedAt INTEGER, reason TEXT, documentId TEXT
  );
  CREATE INDEX IF NOT EXISTS connector_write_expiry ON connector_write_previews(status, expiresAt);
  CREATE INDEX IF NOT EXISTS connector_write_attempts ON connector_write_previews(accountId, methodId, sentAt);
  CREATE INDEX IF NOT EXISTS connector_write_dedup ON connector_write_previews(dedupKey)
    WHERE status IN ('pending','in_progress','unknown');
  CREATE TABLE IF NOT EXISTS connector_write_audit (
    id INTEGER PRIMARY KEY, previewId TEXT NOT NULL REFERENCES connector_write_previews(id),
    accountId TEXT NOT NULL, methodId TEXT NOT NULL, state TEXT NOT NULL, at INTEGER NOT NULL, reason TEXT
  );
`;

export function createConnectorWrites({ db, account, fetch: request = globalThis.fetch, resolveSecret, now = Date.now }) {
  validateConnectorMethod(feishuCreateMethod);
  db.exec(schema);
  const method = feishuCreateMethod;
  const getRow = db.prepare('SELECT * FROM connector_write_previews WHERE id=?');
  const active = new Set();

  function transaction(action) {
    db.exec('BEGIN IMMEDIATE');
    try {
      const result = action();
      db.exec('COMMIT');
      return result;
    } catch (error) {
      db.exec('ROLLBACK');
      throw error;
    }
  }

  function log(row, state, reason = null) {
    db.prepare(`INSERT INTO connector_write_audit (previewId,accountId,methodId,state,at,reason)
      VALUES (?,?,?,?,?,?)`).run(row.id, row.accountId, row.methodId, state, now(), reason);
  }

  function changed(row, status, reason = null, documentId = null) {
    db.prepare(`UPDATE connector_write_previews
      SET status=?, reason=?, documentId=?, payload=NULL, finishedAt=? WHERE id=?`)
      .run(status, reason, documentId, now(), row.id);
    log(row, status, reason);
    return getRow.get(row.id);
  }

  function allowed(accountId, revision) {
    let current;
    try { current = account(accountId); }
    catch (error) { if (error?.code !== 'not_found') throw error; }
    return current?.enabled && Number.isSafeInteger(current.revision) &&
      (revision === undefined || current.revision === revision) &&
      db.prepare('SELECT 1 FROM connector_grants WHERE accountId=? AND methodId=?').get(accountId, method.methodId)
      ? current : null;
  }

  function checkPending(row) {
    if (row.status !== 'pending') return row;
    if (row.expiresAt <= now()) return changed(row, 'expired', 'expired');
    if (row.methodVersion !== writeMethodVersion || !allowed(row.accountId, row.accountRevision)) {
      return changed(row, 'revoked', 'account_changed');
    }
    return row;
  }

  function resolve(row) {
    if (row.status === 'pending') return checkPending(row);
    if (row.status === 'in_progress' && row.confirmedAt + claimLifetime <= now()) {
      return row.sentAt === null ? changed(row, 'failed', 'authorization_failed') : changed(row, 'unknown', 'unknown');
    }
    return row;
  }

  function expirePending() {
    const expired = db.prepare(`SELECT * FROM connector_write_previews
      WHERE status='pending' AND expiresAt<=? ORDER BY expiresAt LIMIT 64`).all(now());
    for (const row of expired) changed(row, 'expired', 'expired');
  }

  function publicState(row, label = null) {
    const result = { previewId: row.id, accountId: row.accountId, methodId: row.methodId,
      status: row.status, expiresAt: row.expiresAt };
    if (row.reason) Object.assign(result, { reason: row.reason, message: messages[row.reason] });
    if (row.status === 'pending') Object.assign(result, {
      input: JSON.parse(row.payload), accountLabel: label, requiresConfirm: true,
      summary: method.preview, scopes: method.scopes, risk: method.risk, billing: method.billing,
    });
    if (row.documentId) result.documentId = row.documentId;
    return result;
  }

  function byId(id) {
    if (!externalId(id, previewPattern)) throw connectorError('invalid_input', '写入预览标识无效。');
    const row = getRow.get(id);
    if (!row) throw connectorError('not_found', '找不到这次写入预览。');
    return row;
  }

  function preview({ accountId, methodId, input }) {
    if (methodId !== method.methodId) throw connectorError('unsupported_method', '此连接器不支持该写入方法。');
    if (!externalId(accountId, accountPattern)) throw connectorError('invalid_input', '写入账号标识无效。');
    const normalized = createInput(input);
    const payload = JSON.stringify(normalized);
    return transaction(() => {
      expirePending();
      const current = allowed(accountId);
      if (!current) throw connectorError('permission_denied', '请启用账号并授权创建飞书文档。');
      const key = createHash('sha256').update(JSON.stringify([accountId, methodId, payload])).digest('hex');
      const previous = db.prepare(`SELECT * FROM connector_write_previews WHERE dedupKey=?
        AND status IN ('pending','in_progress','unknown') ORDER BY createdAt DESC LIMIT 1`).get(key);
      if (previous) {
        const row = resolve(previous);
        if (['pending', 'in_progress', 'unknown'].includes(row.status)) return publicState(row, current.label);
      }
      const id = randomUUID();
      const at = now();
      db.prepare(`INSERT INTO connector_write_previews
        (id,accountId,accountRevision,methodId,methodVersion,dedupKey,payload,status,createdAt,expiresAt)
        VALUES (?,?,?,?,?,?,?,'pending',?,?)`)
        .run(id, accountId, current.revision, methodId, writeMethodVersion, key, payload, at, at + previewLifetime);
      const row = getRow.get(id);
      log(row, 'pending');
      return publicState(row, current.label);
    });
  }

  function claim(id) {
    return transaction(() => {
      const row = resolve(byId(id));
      if (row.status !== 'pending') return { row };
      db.prepare(`UPDATE connector_write_previews SET status='in_progress', confirmedAt=?, payload=NULL WHERE id=?`)
        .run(now(), id);
      log(row, 'in_progress');
      return { row: getRow.get(id), input: JSON.parse(row.payload), ref: allowed(row.accountId, row.accountRevision)?.credentialRef };
    });
  }

  function authorizeSend(row) {
    return transaction(() => {
      const current = resolve(getRow.get(row.id));
      if (current.status !== 'in_progress') return current;
      if (current.expiresAt <= now()) return changed(current, 'expired', 'expired');
      if (!allowed(current.accountId, current.accountRevision)) return changed(current, 'revoked', 'account_changed');
      const used = db.prepare(`SELECT COUNT(*) AS n FROM connector_write_previews
        WHERE accountId=? AND methodId=? AND sentAt>?`)
        .get(row.accountId, row.methodId, now() - method.rateLimit.windowMs).n;
      if (used >= method.rateLimit.max) return changed(current, 'failed', 'rate_limited');
      db.prepare('UPDATE connector_write_previews SET sentAt=? WHERE id=?').run(now(), row.id);
      log(current, 'sent');
      return getRow.get(row.id);
    });
  }

  function finish(row, status, reason, documentId = null) {
    return transaction(() => {
      const current = getRow.get(row.id);
      // A known provider response may arrive after a stale claim was marked unknown.
      if (current.status !== 'in_progress' && !(current.status === 'unknown' && documentId)) return current;
      return changed(current, status, reason, documentId);
    });
  }

  function call(path, body, authorization) {
    return request(origin + path, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', ...(authorization ? { Authorization: 'Bearer ' + authorization } : {}) },
      body: JSON.stringify(body), redirect: 'error', signal: AbortSignal.timeout(upstreamTimeout),
    });
  }

  async function tokenFor(ref) {
    const secret = await resolveSecret('feishu-doc', ref);
    if (!externalId(secret?.appId, /^cli_[A-Za-z0-9_-]{1,120}$/u) ||
        typeof secret?.appSecret !== 'string' || !/^[\x21-\x7e]{1,256}$/u.test(secret.appSecret)) {
      throw new Error('Unavailable application credentials');
    }
    const response = await call(tokenPath, { app_id: secret.appId, app_secret: secret.appSecret });
    if (!response.ok) {
      await response.body?.cancel();
      throw new Error('Application authentication failed');
    }
    const result = await boundedResponse(response);
    if (result?.code !== 0 || typeof result.tenant_access_token !== 'string' ||
        !/^[\x21-\x7e]{1,1024}$/u.test(result.tenant_access_token)) throw new Error('Missing application token');
    return result.tenant_access_token;
  }

  async function createDocument(input, token) {
    let response;
    try {
      response = await call(createPath, { title: input.title, ...(input.folderToken ? { folder_token: input.folderToken } : {}) }, token);
      if ([400, 401, 403, 404, 422, 429].includes(response.status)) {
        await response.body?.cancel().catch(() => {});
        return { status: 'failed', reason: response.status === 429 ? 'rate_limited' : 'denied' };
      }
      if (!response.ok) {
        await response.body?.cancel().catch(() => {});
        return { status: 'unknown', reason: 'unknown' };
      }
      const received = await boundedResponse(response);
      const documentId = received?.data?.document?.document_id;
      if (received?.code === 0 && externalId(documentId, documentPattern)) return { status: 'succeeded', documentId };
      if (received?.code === 99991400) return { status: 'failed', reason: 'rate_limited' };
    } catch { /* A connection or response failure may follow a successful remote write. */ }
    return { status: 'unknown', reason: 'unknown' };
  }

  async function commit({ previewId, confirmed }) {
    if (confirmed !== true) throw connectorError('confirmation_required', '请在核对预览后确认创建。');
    let { row, input, ref } = claim(previewId);
    if (!input) return publicState(row);
    let token;
    try {
      token = await tokenFor(ref);
    } catch {
      return publicState(finish(row, 'failed', 'authorization_failed'));
    }
    row = authorizeSend(row);
    if (row.status !== 'in_progress') return publicState(row);
    const result = await createDocument(input, token);
    return publicState(finish(row, result.status, result.reason, result.documentId));
  }

  async function dispatch(action, payload = {}) {
    switch (action) {
      case 'connector.write.preview':
        onlyFields(payload, ['accountId', 'methodId', 'input']);
        return preview(payload);
      case 'connector.write.commit':
        onlyFields(payload, ['previewId', 'confirmed']);
        {
          const pending = commit(payload);
          active.add(pending);
          try { return await pending; }
          finally { active.delete(pending); }
        }
      case 'connector.write.status':
      case 'connector.write.revoke':
        onlyFields(payload, ['previewId']);
        return transaction(() => {
          const row = resolve(byId(payload.previewId));
          if (action.endsWith('.revoke') && (row.status === 'pending' ||
              (row.status === 'in_progress' && row.sentAt === null))) {
            return publicState(changed(row, 'revoked', 'revoked'));
          }
          return publicState(row, row.status === 'pending' ? allowed(row.accountId, row.accountRevision)?.label : null);
        });
      default: throw connectorError('unsupported_action', '此连接器操作不可用。');
    }
  }
  return { dispatch, drain: () => active.size ? Promise.allSettled(active) : null };
}
