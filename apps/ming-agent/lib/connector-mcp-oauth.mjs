import { randomUUID } from 'node:crypto';
import { McpOAuthProvider, authorizeMcp, listenForLoopbackSignIn, parseWwwAuthenticate } from '@earendil-works/pi-mcp/oauth';
import { connectorError } from './connector-feishu.mjs';

const loginRequired = () => connectorError('authorization_required', '请重新关联该服务以完成授权。');

// OAuth endpoints are separate from the exact-address MCP transport. Never follow redirects with credentials.
function secureUrl(value) {
  const url = new URL(value);
  if (url.username || url.password || url.hash ||
      (url.protocol !== 'https:' && !(url.protocol === 'http:' && ['127.0.0.1', 'localhost', '[::1]'].includes(url.hostname)))) {
    throw connectorError('invalid_input', '授权服务地址无效。');
  }
  return url;
}

export function createMcpOAuth({ db, transaction, fetch, resolveSecret, storeSecret, openExternal, now, check, onAuthorized }) {
  db.exec('CREATE TABLE IF NOT EXISTS connector_oauth_locks (id TEXT PRIMARY KEY, owner TEXT NOT NULL, expiresAt INTEGER NOT NULL)');
  const sessions = new Map();
  const queues = new Map();
  const owner = randomUUID();
  let stopped = false;

  function closeCallback(session) {
    if (!session.closePromise) {
      session.closePromise = Promise.resolve().then(() => session.callback.close()).catch(error => {
        if (error?.code !== 'ERR_SERVER_NOT_RUNNING') throw error;
      });
    }
    return session.closePromise;
  }

  async function exclusive(row, work) {
    const prior = queues.get(row.id) ?? Promise.resolve();
    const next = prior.catch(() => {}).then(async () => {
      if (stopped) throw connectorError('closed', '连接器已关闭。');
      const acquired = transaction(() => {
        db.prepare('DELETE FROM connector_oauth_locks WHERE expiresAt<=?').run(now());
        return db.prepare('INSERT OR IGNORE INTO connector_oauth_locks VALUES(?,?,?)').run(row.id, owner, now() + 30_000).changes;
      });
      if (!acquired) throw connectorError('authorization_busy', '另一个窗口正在更新授权，请稍后重试。');
      try { return await work(); }
      finally { db.prepare('DELETE FROM connector_oauth_locks WHERE id=? AND owner=?').run(row.id, owner); }
    });
    queues.set(row.id, next);
    try { return await next; }
    finally { if (queues.get(row.id) === next) queues.delete(row.id); }
  }

  function storage(row) {
    return {
      async load() {
        let state;
        try { state = await resolveSecret('mcp-oauth', row.credentialRef); }
        catch (error) { if (error.code !== 'credentials_unavailable') throw error; }
        return state?.serverUrl === row.url ? state : undefined;
      },
      async save(state) {
        check(row);
        await storeSecret('mcp-oauth', row.credentialRef, Buffer.from(JSON.stringify(state)));
      },
    };
  }

  async function oauthFetch(url, init = {}) {
    secureUrl(url);
    const response = await fetch(url, { ...init, redirect: 'error',
      signal: AbortSignal.any([AbortSignal.timeout(20_000), init.signal].filter(Boolean)) });
    if (!response.body) return response;
    let size = 0;
    const body = response.body.pipeThrough(new TransformStream({ transform(chunk, controller) {
      size += chunk.byteLength;
      if (size > 256 * 1024) throw connectorError('response_too_large', '授权响应过大。');
      controller.enqueue(chunk);
    } }));
    return new Response(body, { status: response.status, headers: response.headers });
  }

  function provider(row, store, redirectUrl, onRedirect = () => { throw loginRequired(); }) {
    return new McpOAuthProvider({ serverUrl: row.url, redirectUrl, store, clientMetadata: { client_name: 'Ming 助手' }, onRedirect });
  }

  async function token(row) {
    return exclusive(row, async () => {
      check(row);
      const store = storage(row);
      let state = await store.load();
      if (!state?.tokens?.access_token) throw loginRequired();
      if (state.tokensExpireAt !== undefined && state.tokensExpireAt <= now() + 60_000) {
        const redirectUrl = state.clientInformation?.redirect_uris?.[0] ?? 'http://127.0.0.1/callback';
        const result = await authorizeMcp(provider(row, store, redirectUrl), {
          serverUrl: row.url, refreshOnly: true, fetch: oauthFetch, signal: AbortSignal.timeout(20_000),
        }).catch(() => { throw loginRequired(); });
        if (result !== 'AUTHORIZED') throw loginRequired();
        state = await store.load();
      }
      const value = state?.tokens?.access_token;
      if (typeof value !== 'string' || !/^[\x21-\x7e]{1,8192}$/u.test(value)) throw loginRequired();
      return value;
    });
  }

  async function unauthorized(row, context) {
    const challenge = parseWwwAuthenticate(context.response.headers.get('www-authenticate'));
    const rejected = context.token;
    return exclusive(row, async () => {
      check(row);
      const store = storage(row);
      const current = (await store.load())?.tokens?.access_token;
      if (current && current !== rejected) return;
      const saved = await store.load();
      if (!saved?.tokens?.refresh_token) throw loginRequired();
      const redirectUrl = saved.clientInformation?.redirect_uris?.[0] ?? 'http://127.0.0.1/callback';
      const result = await authorizeMcp(provider(row, store, redirectUrl), {
        serverUrl: row.url, refreshOnly: true, skipRefresh: challenge.error === 'insufficient_scope',
        scope: challenge.scope, fetch: oauthFetch, signal: AbortSignal.timeout(20_000),
      });
      if (result !== 'AUTHORIZED') throw loginRequired();
    });
  }

  async function start(row) {
    return exclusive(row, async () => {
      check(row);
      const existing = sessions.get(row.id);
      if (existing?.status === 'awaiting_authorization') return status(row);
      const store = storage(row);
      const old = await store.load();
      const clean = { serverUrl: row.url };
      if (old?.clientInformation) clean.clientInformation = old.clientInformation;
      if (old?.discovery) clean.discovery = old.discovery;
      await store.save(clean);
      const { callback, redirectUrl } = await listenForLoopbackSignIn({ serverUrl: row.url, store, settings: {},
        renderPage: () => '<!doctype html><meta charset="utf-8"><title>Ming 助手</title><p>请返回 Ming 助手查看关联结果。</p>' });
      const session = { status: 'awaiting_authorization', callback, controller: new AbortController() };
      sessions.set(row.id, session);
      try {
        const auth = provider(row, store, redirectUrl, url => { session.url = secureUrl(url).href; });
        await authorizeMcp(auth, { serverUrl: row.url, skipRefresh: true, fetch: oauthFetch,
          signal: AbortSignal.any([session.controller.signal, AbortSignal.timeout(20_000)]) });
        const state = (await store.load()).oauthState;
        // Register the waiter before opening the system browser so a fast redirect cannot be lost.
        const response = callback.waitForCallback(state, new URL(redirectUrl).pathname);
        session.work = response.then(result => exclusive(row, async () => {
          if (session.controller.signal.aborted || (await store.load())?.oauthState !== result.state) throw loginRequired();
          check(row);
          await authorizeMcp(auth, { serverUrl: row.url, authorizationCode: result.code, iss: result.iss,
            authorizationRedirectUrl: redirectUrl, scope: new URL(session.url).searchParams.get('scope') || undefined,
            fetch: oauthFetch, signal: AbortSignal.any([session.controller.signal, AbortSignal.timeout(20_000)]) });
          const saved = await store.load();
          delete saved.codeVerifier;
          delete saved.oauthState;
          await store.save(saved);
        })).then(async () => {
          if (session.controller.signal.aborted) return;
          session.toolCount = await onAuthorized(row);
          session.status = 'connected';
        }).catch(() => {
          if (!session.controller.signal.aborted) session.status = 'failed';
        }).finally(() => closeCallback(session));
        await openExternal(session.url);
        return status(row);
      } catch {
        session.status = 'failed';
        session.controller.abort();
        await closeCallback(session);
        return status(row);
      }
    });
  }

  async function status(row) {
    const session = sessions.get(row.id);
    let hasTokens = false;
    if (!session && row.enabled && row.auth === 'oauth') {
      try { hasTokens = !!(await storage(row).load())?.tokens?.access_token; } catch {}
    }
    return { id: row.id, status: session?.status ?? (row.enabled && (row.auth !== 'oauth' || hasTokens) ? 'connected' : 'disconnected'),
      ...(session?.toolCount !== undefined ? { toolCount: session.toolCount } : {}),
      ...(session?.status === 'failed' ? { message: '关联未完成，请检查网络、账号权限或重新登录。' } : {}) };
  }

  async function cancel(row) {
    const session = sessions.get(row.id);
    if (session) {
      session.controller.abort();
      await closeCallback(session);
      await session.work;
      sessions.delete(row.id);
    }
    await exclusive(row, () => storage(row).save({ serverUrl: row.url }));
  }

  return { start, status, token, unauthorized, cancel,
    async open(row) {
      const session = sessions.get(row.id);
      if (!session?.url || session.status !== 'awaiting_authorization') throw loginRequired();
      await openExternal(session.url);
      return status(row);
    },
    async stop() {
      stopped = true;
      for (const session of sessions.values()) { session.controller.abort(); void closeCallback(session); }
      await Promise.allSettled([...queues.values(), ...[...sessions.values()].map(session => session.work)]);
    },
  };
}
