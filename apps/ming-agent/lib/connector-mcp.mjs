import { randomUUID } from 'node:crypto';
import { McpClient, StreamableHttpTransport } from '@earendil-works/pi-mcp';
import { connectorError } from './connector-feishu.mjs';
import { secretKey } from './connector-secrets.mjs';
import { connectorCatalog } from './connector-catalog.mjs';
import { createMcpOAuth } from './connector-mcp-oauth.mjs';

const deadline = 20_000;
const previewLifetime = 300_000;
const maxResponse = 256 * 1024;

function invalid() {
  throw connectorError('invalid_input', '请检查 MCP 地址、工具和参数。');
}

function endpoint(value, catalogId) {
  let url;
  try { url = new URL(value); } catch { invalid(); }
  const pinned = connectorCatalog.find(item => item.id === catalogId && item.url === url.href);
  if (url.href.length > 2048 || url.username || url.password || url.hash || url.search && !pinned ||
      (url.protocol !== 'https:' && !(url.protocol === 'http:' &&
        ['127.0.0.1', '[::1]', 'localhost'].includes(url.hostname)))) invalid();
  return url.href;
}

function redact(value, token) {
  return token ? value.replaceAll(token, '[已隐藏]') : value;
}

function publicServer(row) {
  return { id: row.id, label: row.label, url: row.url, credentialRef: row.credentialRef,
    enabled: !!row.enabled, ...(row.catalogId ? { catalogId: row.catalogId, auth: row.auth } : {}) };
}

function publicCall(row) {
  return { previewId: row.id, id: row.serverId, label: row.label, url: row.url, tool: row.tool,
    args: row.args ? JSON.parse(row.args) : undefined, status: row.status, expiresAt: row.expiresAt,
    text: row.text ?? undefined, trust: 'external' };
}

export function createConnectorMcp({ db, transaction, fetch, resolveSecret, storeSecret, openExternal, now }) {
  db.exec(`
    CREATE TABLE IF NOT EXISTS connector_mcp_servers (
      id TEXT PRIMARY KEY, label TEXT NOT NULL, url TEXT NOT NULL, credentialRef TEXT,
      enabled INTEGER NOT NULL, revision INTEGER NOT NULL DEFAULT 1
    );
    CREATE TABLE IF NOT EXISTS connector_mcp_calls (
      id TEXT PRIMARY KEY, serverId TEXT NOT NULL, revision INTEGER NOT NULL, label TEXT NOT NULL,
      url TEXT NOT NULL, tool TEXT NOT NULL, args TEXT, status TEXT NOT NULL, expiresAt INTEGER NOT NULL,
      startedAt INTEGER, text TEXT
    );
    CREATE INDEX IF NOT EXISTS connector_mcp_expiry ON connector_mcp_calls(status, expiresAt);
    CREATE INDEX IF NOT EXISTS connector_mcp_history ON connector_mcp_calls(serverId);
  `);
  for (const [name, definition] of [['catalogId', 'TEXT'], ['auth', "TEXT NOT NULL DEFAULT 'static'"], ['toolCount', 'INTEGER']]) {
    if (!db.prepare('PRAGMA table_info(connector_mcp_servers)').all().some(column => column.name === name)) {
      db.exec(`ALTER TABLE connector_mcp_servers ADD COLUMN ${name} ${definition}`);
    }
  }
  const active = new Set();
  const find = db.prepare('SELECT * FROM connector_mcp_servers WHERE id=?');
  const findCall = db.prepare('SELECT * FROM connector_mcp_calls WHERE id=?');
  const setStatus = db.prepare('UPDATE connector_mcp_calls SET status=?,args=NULL,text=? WHERE id=? AND status=?');
  const update = (row, status, text = null) => setStatus.run(status, text, row.id, row.status);
  function server(id) {
    const row = typeof id === 'string' && find.get(id);
    if (!row) throw connectorError('not_found', '没有找到这个 MCP 服务器。');
    return row;
  }

  function check(row, requireEnabled = true) {
    const current = find.get(row.id);
    if (!current || requireEnabled && !current.enabled || current.revision !== row.revision) {
      throw connectorError('permission_denied', 'MCP 服务器已停用或配置已改变。');
    }
  }

  function save({ id, url, label, credentialRef = null, enabled = false }) {
    if (id !== undefined && server(id).catalogId) throw connectorError('permission_denied', '目录服务请通过关联或断开管理。');
    if (typeof label !== 'string' || !label.trim() || label.length > 120 ||
        /[\x00-\x1f\x7f]/u.test(label) || typeof enabled !== 'boolean') invalid();
    const address = endpoint(url);
    if (credentialRef !== null) secretKey('mcp', credentialRef);
    if (id === undefined) {
      id = randomUUID();
      db.prepare('INSERT INTO connector_mcp_servers(id,label,url,credentialRef,enabled,revision) VALUES(?,?,?,?,?,1)')
        .run(id, label.trim(), address, credentialRef, Number(enabled));
    } else {
      const prior = server(id);
      const ref = prior.url !== address && prior.credentialRef === credentialRef ? null : credentialRef;
      db.prepare('UPDATE connector_mcp_servers SET label=?,url=?,credentialRef=?,enabled=?,revision=revision+1 WHERE id=?')
        .run(label.trim(), address, ref, Number(enabled), id);
    }
    return publicServer(server(id));
  }

  async function connect(row, action) {
    check(row);
    const signal = AbortSignal.timeout(deadline);
    const headers = {};
    let authProvider;
    if (row.auth === 'oauth') {
      authProvider = { token: () => oauth.token(row), onUnauthorized: context => oauth.unauthorized(row, context) };
    } else if (row.credentialRef) {
      const secret = await resolveSecret('mcp', row.credentialRef);
      if (typeof secret?.token !== 'string' || !/^[A-Za-z0-9._~+\/=-]{1,1024}$/u.test(secret.token)) invalid();
      headers.Authorization = 'Bearer ' + secret.token;
    }
    const client = new McpClient({ name: 'Ming Assistant', version: '1.0.0', requestTimeoutMs: deadline });
    const transport = new StreamableHttpTransport({ url: row.url, headers, ...(authProvider ? { authProvider } : {}), openGetStream: false,
      reconnect: { maxRetries: 0 }, maxMessageBytes: maxResponse,
      fetch: async (url, init) => {
        if (String(url) !== row.url) invalid();
        if (init.method === 'POST') check(row);
        const response = await fetch(url, { ...init, redirect: 'error',
          signal: AbortSignal.any([signal, init.signal].filter(Boolean)) });
        check(row);
        // Bound the entire stream as well as each MCP message.
        if (!response.body) return response;
        let size = 0;
        const body = response.body.pipeThrough(new TransformStream({
          transform(chunk, controller) {
            size += chunk.byteLength;
            if (size > maxResponse) throw connectorError('response_too_large', 'MCP 响应过大。');
            controller.enqueue(chunk);
          },
        }));
        return new Response(body, { status: response.status, headers: response.headers });
      },
    });
    try {
      await client.connect(transport);
      check(row);
      return await action(client, signal, authProvider ? await authProvider.token() : headers.Authorization?.slice(7));
    } finally {
      await client.close().catch(() => {});
    }
  }

  async function discover({ id }) {
    const row = server(id);
    try {
      return await connect(row, async (client, signal, token) => {
        const tools = [];
        let cursor;
        let pages = 0;
        do {
          const page = await client.request('tools/list', cursor ? { cursor } : {}, { signal });
          if (!Array.isArray(page?.tools)) throw new Error('invalid tools response');
          for (const tool of page.tools) {
            if (tools.length >= 100) break;
            if (typeof tool?.name !== 'string' || !tool.name || tool.name.length > 256 ||
                /[\x00-\x1f\x7f]/u.test(tool.name) || token && tool.name.includes(token)) continue;
            const description = redact(String(tool.description ?? ''), token).slice(0, 1000);
            const schema = JSON.stringify(tool.inputSchema ?? {});
            tools.push({ name: tool.name, description,
              inputSchema: schema.length <= 16_000 && (!token || !schema.includes(token)) ? tool.inputSchema : undefined });
          }
          cursor = page.nextCursor;
        } while (cursor && tools.length < 100 && !signal.aborted && ++pages < 5);
        check(row);
        return tools;
      });
    } catch (error) {
      if (['permission_denied', 'credentials_unavailable', 'invalid_input', 'authorization_required', 'authorization_busy'].includes(error.code)) throw error;
      throw connectorError('upstream_error', '无法读取 MCP 工具，请检查服务器地址、协议和凭据。');
    }
  }

  const oauth = createMcpOAuth({ db, transaction, fetch, resolveSecret, storeSecret, openExternal, now,
    check: row => check(row, false), onAuthorized: async row => (await discover({ id: row.id })).length });

  function catalogAttach({ catalogId }) {
    const entry = connectorCatalog.find(item => item.id === catalogId);
    if (!entry) throw connectorError('not_found', '目录中没有这个连接器。');
    if (entry.auth === 'unavailable') throw connectorError('unsupported_method', entry.unavailableReason);
    return transaction(() => {
      const existing = db.prepare('SELECT * FROM connector_mcp_servers WHERE catalogId=?').get(entry.id);
      if (existing) return publicServer(existing);
      const id = randomUUID();
      const reference = entry.auth === 'oauth' ? 'oauth-' + id : null;
      db.prepare('INSERT INTO connector_mcp_servers(id,label,url,credentialRef,enabled,revision,catalogId,auth) VALUES(?,?,?,?,0,1,?,?)')
        .run(id, entry.name, endpoint(entry.url, entry.id), reference, entry.id, entry.auth);
      return publicServer(server(id));
    });
  }

  async function linkStart({ id }) {
    const row = server(id);
    if (!row.catalogId) throw connectorError('unsupported_action', '此服务不使用目录授权。');
    if (row.auth === 'oauth') {
      if (!row.enabled) db.prepare('UPDATE connector_mcp_servers SET enabled=1,revision=revision+1 WHERE id=?').run(id);
      return oauth.start(server(id));
    }
    if (row.auth !== 'public') throw connectorError('unsupported_action', '此服务需要独立授权适配。');
    if (!row.enabled) db.prepare('UPDATE connector_mcp_servers SET enabled=1,revision=revision+1 WHERE id=?').run(id);
    try {
      const tools = await discover({ id });
      db.prepare('UPDATE connector_mcp_servers SET toolCount=? WHERE id=? AND enabled=1').run(tools.length, id);
      return { id, status: 'connected', toolCount: tools.length };
    } catch (error) {
      db.prepare('UPDATE connector_mcp_servers SET enabled=0,revision=revision+1 WHERE id=?').run(id);
      throw error;
    }
  }

  async function linkDisconnect({ id }) {
    const row = server(id);
    if (!row.catalogId) throw connectorError('unsupported_action', '此服务不使用目录授权。');
    if (row.auth === 'oauth') await oauth.cancel(row);
    db.prepare('UPDATE connector_mcp_servers SET enabled=0,revision=revision+1,toolCount=NULL WHERE id=?').run(id);
    return { id, status: 'disconnected' };
  }

  async function linkStatus({ id }) {
    const row = server(id);
    const status = await oauth.status(row);
    if (row.auth === 'public' && status.status === 'connected' && row.toolCount !== null) {
      return { ...status, toolCount: row.toolCount };
    }
    return status;
  }

  async function preview({ id, tool, args }) {
    if (typeof tool !== 'string' || !tool || tool.length > 256 || !args ||
        typeof args !== 'object' || Array.isArray(args) || Buffer.byteLength(JSON.stringify(args)) > 16_384) invalid();
    const row = server(id);
    if (!(await discover({ id })).some(entry => entry.name === tool)) {
      throw connectorError('unsupported_method', '服务器未提供这个 MCP 工具。');
    }
    check(row);
    const previewId = randomUUID();
    db.prepare("UPDATE connector_mcp_calls SET status='expired',args=NULL WHERE status='pending' AND expiresAt<=?").run(now());
    db.prepare(`INSERT INTO connector_mcp_calls(id,serverId,revision,label,url,tool,args,status,expiresAt)
      VALUES(?,?,?,?,?,?,?,'pending',?)`).run(previewId, id, row.revision, row.label, row.url, tool,
      JSON.stringify(args), now() + previewLifetime);
    return publicCall(findCall.get(previewId));
  }

  function currentCall(previewId) {
    const row = typeof previewId === 'string' && findCall.get(previewId);
    if (!row) throw connectorError('not_found', '没有找到这个 MCP 调用预览。');
    const current = find.get(row.serverId);
    if (row.status === 'pending' && row.expiresAt <= now()) update(row, 'expired');
    else if (row.status === 'pending' && (!current?.enabled || current.revision !== row.revision)) update(row, 'revoked');
    else if (row.status === 'in_progress' && row.startedAt + deadline + 10_000 <= now()) update(row, 'unknown');
    return findCall.get(row.id);
  }

  function settleRevoked(row) {
    update(row, 'revoked');
    return publicCall(findCall.get(row.id));
  }

  async function commit(input) {
    if (input.confirmed !== true || Object.keys(input).some(key => !['previewId', 'confirmed'].includes(key))) {
      throw connectorError('confirmation_required', '请核对预览后确认调用。');
    }
    const row = transaction(() => {
      const fresh = currentCall(input.previewId);
      if (fresh.status === 'pending') db.prepare("UPDATE connector_mcp_calls SET status='in_progress',args=NULL,startedAt=? WHERE id=?")
        .run(now(), fresh.id);
      return fresh;
    });
    if (row.status !== 'pending') return publicCall(row);
    row.status = 'in_progress';
    let attempted = false;
    try {
      const configured = server(row.serverId);
      if (configured.revision !== row.revision) return settleRevoked(row);
      const { result, token } = await connect(configured, async (client, signal, token) => {
        attempted = true;
        return { result: await client.callTool(row.tool, JSON.parse(row.args), { signal }), token };
      });
      const text = (result.content ?? []).filter(block => block.type === 'text').map(block => block.text).join('\n');
      const output = text || (result.structuredContent == null ? '' : JSON.stringify(result.structuredContent));
      update(row, result.isError ? 'failed' : 'succeeded', redact(output, token).slice(0, 16_000));
    } catch {
      update(row, attempted ? 'unknown' : 'failed');
    }
    return publicCall(findCall.get(row.id));
  }

  function listCalls({ id }) {
    server(id);
    return transaction(() => db.prepare(`SELECT id FROM connector_mcp_calls WHERE serverId=?
      ORDER BY rowid DESC LIMIT 20`).all(id).map(({ id: previewId }) => {
      const row = currentCall(previewId);
      return { previewId, tool: row.tool, status: row.status, expiresAt: row.expiresAt };
    }));
  }

  const actions = new Map([
    ['mcp.catalog.list', async () => Promise.all(connectorCatalog.map(async entry => {
      const row = db.prepare('SELECT * FROM connector_mcp_servers WHERE catalogId=?').get(entry.id);
      const linked = row ? await oauth.status(row) : null;
      return { ...entry, server: row ? publicServer(row) : undefined,
        status: linked?.status ?? (entry.auth === 'unavailable' ? 'unavailable' : 'available') };
    }))],
    ['mcp.catalog.attach', catalogAttach],
    ['mcp.link.start', linkStart],
    ['mcp.link.status', linkStatus],
    ['mcp.link.disconnect', linkDisconnect],
    ['mcp.link.open', ({ id }) => oauth.open(server(id))],
    ['mcp.server.list', () => db.prepare('SELECT * FROM connector_mcp_servers ORDER BY label,id').all().map(publicServer)],
    ['mcp.server.save', save],
    ['mcp.server.remove', async ({ id }) => {
      server(id);
      if (server(id).catalogId) await linkDisconnect({ id });
      db.prepare('DELETE FROM connector_mcp_servers WHERE id=?').run(id);
      return { id, removed: true };
    }],
    ['mcp.tools.list', discover],
    ['mcp.call.preview', preview],
    ['mcp.call.list', listCalls],
    ['mcp.call.status', ({ previewId }) => transaction(() => publicCall(currentCall(previewId)))],
    ['mcp.call.revoke', ({ previewId }) => transaction(() => {
      const row = currentCall(previewId);
      if (row.status === 'pending') update(row, 'revoked');
      return publicCall(findCall.get(row.id));
    })],
    ['mcp.call.commit', commit],
  ]);
  return {
    async dispatch(action, input) {
      const handler = actions.get(action);
      if (!handler) throw connectorError('unsupported_action', '此 MCP 操作不可用。');
      const work = Promise.resolve().then(() => handler(input));
      active.add(work);
      try { return await work; } finally { active.delete(work); }
    },
    drain: () => Promise.allSettled([oauth.stop(), ...active]),
  };
}
