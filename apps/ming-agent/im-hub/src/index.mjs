import { ConversationDO } from './conversation-do.mjs';
import { BindingDO } from './binding-do.mjs';
import { WorkspaceDO, bodyJson } from './workspace-do.mjs';
import { constantTimeEqual, requestToken, validId } from './protocol.mjs';
import { conversationName, verifyImSessionToken } from './session-auth.mjs';
import { androidDownload } from './android-download.mjs';
import { filePathPattern } from './workspace-files.mjs';

function jsonError(status, code, message) { return Response.json({error: code, message}, {status}); }
const seoulPlacement = { locationHint: 'apac-ne' };
const durableObject = (namespace, name) => namespace.getByName(name, seoulPlacement);
async function principal(request, env) {
  const token = requestToken(request);
  const ticket = await verifyImSessionToken(token, env.IM_HUB_SIGNING_SECRET);
  if (ticket && ticket.userId !== 'legacy') return {...ticket, token};
  const expected = env.IM_HUB_TOKEN || (env.MOCK_BINDINGS === 'true' ? 'dev' : '');
  return Boolean(expected) && constantTimeEqual(token, expected) ? {userId: 'legacy', token} : null;
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    if (url.pathname === '/downloads/ming-assistant.apk') return androidDownload(request);
    if (url.pathname === '/' || (!url.pathname.startsWith('/api/') && url.pathname !== '/ws' && url.pathname !== '/relay')) {
      return env.ASSETS?.fetch(request) ?? new Response('Ming IM Hub');
    }
    const identity = await principal(request, env);
    if (!identity) return jsonError(401, 'unauthorized', '需要有效的 SCA IM 会话。');
    if (url.pathname === '/api/history/archive' && request.method === 'GET') {
      const session = url.searchParams.get('session');
      const after = Number(url.searchParams.get('after') || 0);
      const limit = Number(url.searchParams.get('limit') || 100);
      if (!validId(session) || !Number.isSafeInteger(after) || after < 0 ||
          !Number.isSafeInteger(limit) || limit < 1 || limit > 200) {
        return jsonError(400, 'invalid_input', '会话或分页参数无效。');
      }
      // The archive retains its original sequence space and authenticated account.
      return durableObject(env.CONV, conversationName(identity.userId, session)).fetch(url.href);
    }
    if (url.pathname === '/api/feedback' && request.method === 'POST' && env.SCA_FEEDBACK_ENABLED === 'true') {
      if (identity.scope !== 'im:connect') return jsonError(403, 'forbidden', '问题反馈需要用户会话。');
      let value;
      try { value = await bodyJson(request, 16 * 1024); }
      catch (error) { return jsonError(error.message === 'too_large' ? 413 : 400, 'invalid_input', '反馈格式无效或内容过长。'); }
      if (!value || typeof value !== 'object' || Array.isArray(value)) return jsonError(400, 'invalid_input', '反馈格式无效。');
      const {description, platform, appVersion} = value;
      try {
        const response = await fetch('https://sca-hub.cn/api/ming-agent/auth/im/feedback', {
          method: 'POST', body: JSON.stringify({description, platform, appVersion}),
          redirect: 'manual', signal: AbortSignal.timeout(8000),
          headers: {Authorization: `Bearer ${identity.token}`, 'content-type': 'application/json'},
        });
        if (response.status >= 300 && response.status < 400) {
          await response.body?.cancel();
          return jsonError(503, 'feedback_unavailable', '反馈暂时无法保存，请稍后重试。');
        }
        return response;
      } catch (error) {
        console.warn('SCA feedback request failed', {name: error.name});
        return jsonError(503, 'feedback_unavailable', '反馈暂时无法保存，请稍后重试。');
      }
    }
    const workspacePaths = new Set(['/ws', '/api/sessions', '/api/hosts', '/api/history', '/api/workspace', '/api/workspace/action', '/api/relay/sync', '/api/feedback']);
    const fileRequest = filePathPattern.test(url.pathname);
    if (fileRequest && (!identity.scope || !request.headers.get('Authorization')?.startsWith('Bearer '))) {
      return jsonError(401, 'unauthorized', '附件需要有效的 SCA 会话。');
    }
    if (workspacePaths.has(url.pathname) || fileRequest) {
      if (url.pathname === '/api/feedback' && identity.scope !== 'im:connect') {
        return jsonError(403, 'forbidden', '问题反馈需要用户会话。');
      }
      if (url.pathname === '/api/relay/sync' && identity.scope !== 'im:relay') {
        return jsonError(403, 'forbidden', '当前会话无法连接桌面执行服务。');
      }
      const headers = new Headers(request.headers);
      headers.set('x-ming-authenticated-user', identity.userId);
      headers.set('x-ming-role', identity.scope === 'im:relay' ? 'relay' : 'user');
      headers.set('x-ming-expires-at', String(identity.expiresAt || 0));
      headers.delete('x-ming-official-host');
      if (identity.hostId) headers.set('x-ming-official-host', identity.hostId);
      return durableObject(env.WORKSPACE, `user:${identity.userId}`).fetch(new Request(request, {headers}));
    }
    if (url.pathname === '/api/im/bind/start' && request.method === 'POST') return startBinding(request, env, identity.userId);
    const match = url.pathname.match(/^\/api\/im\/bind\/([A-Za-z0-9_-]{1,160})(\/cancel)?$/u);
    if (match) return bindingAction(request, env, match[1], Boolean(match[2]), identity.userId);
    return jsonError(404, 'not_found', '找不到请求路径。');
  },
};

async function startBinding(request, env, userId) {
  if (env.MOCK_BINDINGS !== 'true') return jsonError(503, 'provider_unavailable', '真实平台 provider 尚未配置，当前只支持隔离测试绑定。');
  let value;
  try { value = await request.json(); } catch { return jsonError(400, 'invalid_input', '请求体无效。'); }
  if (!['wechat', 'wecom', 'qq', 'feishu'].includes(value?.platform)) return jsonError(400, 'invalid_input', '不支持的平台。');
  const id = crypto.randomUUID().replaceAll('-', '').slice(0, 24);
  const stub = durableObject(env.BINDING, `user:${userId}:binding:${id}`);
  const response = await stub.fetch(new Request(request.url.replace('/start', '/initialize'), {method: 'POST', body: JSON.stringify({
    platform: value.platform, created_at: Date.now(), expires_at: Date.now() + 10 * 60_000,
    authorization_url: 'https://example.invalid/ming-im/mock/' + id,
    qr_url: 'data:image/svg+xml,' + encodeURIComponent(`<svg xmlns="http://www.w3.org/2000/svg" width="240" height="240"><rect width="100%" height="100%" fill="white"/><text x="120" y="110" text-anchor="middle" font-size="18">Ming 测试绑定</text><text x="120" y="140" text-anchor="middle" font-size="12">${value.platform}</text></svg>`),
    account_label: '隔离测试账号', mock: true,
  }), headers: {'content-type': 'application/json'}}));
  if (!response.ok) return response;
  return Response.json({...await response.json(), id}, {status: 201});
}

function bindingAction(request, env, id, cancel, userId) {
  const stub = durableObject(env.BINDING, `user:${userId}:binding:${id}`);
  if (request.method === 'POST' && cancel) return stub.fetch(new Request(request.url, {method: 'POST'}));
  if (request.method === 'GET' || request.method === 'DELETE') return stub.fetch(request);
  return jsonError(405, 'method_not_allowed', '请求方法不支持。');
}

export { ConversationDO, BindingDO, WorkspaceDO };
