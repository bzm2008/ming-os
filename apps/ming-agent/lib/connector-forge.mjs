const maxResponseBytes = 1024 * 1024;
const maxBodyLength = 24_000;
const maxPage = 100;
const maxPerPage = 30;
const timeoutMs = 15_000;
const rateLimit = Object.freeze({ max: 5, windowMs: 1000 });
const ownerPattern = /^[A-Za-z0-9_-]{1,100}$/u;
const repoPattern = /^[A-Za-z0-9_.-]{1,100}$/u;
const referencePattern = /^[A-Za-z][A-Za-z0-9_-]{0,63}$/u;
const tokenPattern = /^[A-Za-z0-9._~-]{1,1024}$/u;
const giteeIssuePattern = /^[A-Za-z0-9]{1,32}$/u;

const providers = [
  { id: 'github', label: 'GitHub', api: 'https://api.github.com', web: 'https://github.com' },
  { id: 'gitee', label: 'Gitee', api: 'https://gitee.com/api/v5', web: 'https://gitee.com' },
];
const operations = [
  { id: 'repo.read', title: '读取仓库信息', preview: '读取指定仓库的基本信息。', scope: 'metadata:read' },
  { id: 'issues.list', title: '列出仓库议题', preview: '读取指定仓库的一页开放议题。', scope: 'issues:read' },
  { id: 'issue.read', title: '读取仓库议题', preview: '读取指定仓库中单条议题的正文。', scope: 'issues:read' },
];
const methods = new Map();
for (const provider of providers) {
  for (const operation of operations) {
    const methodId = provider.id + '.' + operation.id;
    const metadata = Object.freeze({
      connectorId: provider.id,
      methodId,
      title: provider.label + ' · ' + operation.title,
      actionClass: 'read',
      risk: 'low',
      scopes: Object.freeze(provider.id === 'github' ? [operation.scope] : []),
      idempotent: true,
      preview: operation.preview,
      requiresConfirm: false,
      billing: 'none',
      rateLimit,
    });
    methods.set(methodId, { provider, operation: operation.id, metadata });
  }
}

export const forgeReadMethods = Object.freeze([...methods.values()].map(({ metadata }) => metadata));

const errorMessages = {
  invalid_input: '仓库标识或议题查询参数无效。',
  unsupported_method: '此连接器不提供该方法。',
  credentials_unavailable: '系统密钥环中没有可用的 GitHub 凭据。',
  credentials_unsupported: 'Gitee 连接器仅支持匿名读取公开数据。',
  permission_denied: '该账号尚未启用或未授权此方法。',
  not_found: '未找到对应的仓库或议题。',
  upstream_denied: '服务拒绝访问，请检查仓库可见性和账号权限。',
  upstream_error: '代码托管服务暂时无法提供可用的数据。',
  rate_limited: '请求过于频繁，请稍后再试。',
  response_too_large: '服务响应超过读取上限。',
};

function forgeError(code) {
  return Object.assign(new Error(errorMessages[code]), { code });
}

function matches(value, pattern) {
  return typeof value === 'string' && pattern.test(value);
}

function isRecord(value) {
  return value !== null && typeof value === 'object' && !Array.isArray(value);
}

function isIssueNumber(value, provider) {
  return provider.id === 'github' ? Number.isSafeInteger(value) && value > 0 : matches(value, giteeIssuePattern);
}

function isPageValue(value, max) {
  return Number.isInteger(value) && value >= 1 && value <= max;
}

function parseInput(input, provider, operation) {
  const allowedKeys = ['owner', 'repo'];
  if (operation === 'issue.read') allowedKeys.push('number');
  if (operation === 'issues.list') allowedKeys.push('page', 'perPage');
  if (!isRecord(input) || Object.keys(input).some(key => !allowedKeys.includes(key))) {
    throw forgeError('invalid_input');
  }
  const { owner, repo, number, page = 1, perPage = 20 } = input;
  if (!matches(owner, ownerPattern) || !matches(repo, repoPattern) || repo === '.' || repo === '..') {
    throw forgeError('invalid_input');
  }
  if (operation === 'issue.read' && !isIssueNumber(number, provider)) throw forgeError('invalid_input');
  if (operation === 'issues.list' && (!isPageValue(page, maxPage) || !isPageValue(perPage, maxPerPage))) {
    throw forgeError('invalid_input');
  }
  return { owner, repo, number, page, perPage };
}

function verifyGrant(validateGrant) {
  try {
    const result = validateGrant();
    if (result === undefined || result === true) return;
    // A rejected async callback must neither authorize nor surface an unhandled rejection.
    if (result instanceof Promise) void result.catch(() => {});
  } catch { /* Return a fixed local error without copying callback details. */ }
  throw forgeError('permission_denied');
}

function cancelBody(response) {
  if (response.body) void response.body.cancel().catch(() => {});
}

function statusError(response) {
  if (response.redirected) return 'upstream_error';
  if (response.status === 429 || response.status === 403 && response.headers.get('x-ratelimit-remaining') === '0') {
    return 'rate_limited';
  }
  if (response.status === 401 || response.status === 403) return 'upstream_denied';
  if (response.status === 404 || response.status === 410) return 'not_found';
  if (!response.ok) return 'upstream_error';
  return null;
}

async function readJson(response) {
  if (Number(response.headers.get('content-length')) > maxResponseBytes) {
    cancelBody(response);
    throw forgeError('response_too_large');
  }
  if (!response.body) throw forgeError('upstream_error');

  const reader = response.body.getReader();
  const chunks = [];
  let size = 0;
  try {
    for (;;) {
      let chunk;
      try { chunk = await reader.read(); }
      catch { throw forgeError('upstream_error'); }
      if (chunk.done) break;
      size += chunk.value.byteLength;
      if (size > maxResponseBytes) {
        void reader.cancel().catch(() => {});
        throw forgeError('response_too_large');
      }
      chunks.push(chunk.value);
    }
  } finally {
    reader.releaseLock();
  }
  try { return JSON.parse(Buffer.concat(chunks, size).toString('utf8')); }
  catch { throw forgeError('upstream_error'); }
}

function boundedText(value, limit) {
  if (value.length <= limit) return value;
  const last = value.charCodeAt(limit - 1);
  const end = last >= 0xd800 && last <= 0xdbff ? limit - 1 : limit;
  return value.slice(0, end);
}

function text(value, token, limit) {
  if (typeof value !== 'string') return null;
  const safe = token ? value.replaceAll(token, '[已隐藏]') : value;
  return boundedText(safe, limit);
}

function webLink(value, provider, repositoryPath, number, token) {
  if (typeof value !== 'string' || value.length > 2048 || token && value.includes(token)) return null;
  const url = URL.parse(value);
  if (!url || url.origin !== provider.web || url.username || url.password || url.search || url.hash) return null;
  const path = url.pathname;
  const expectedPath = number === undefined ? repositoryPath : repositoryPath + '/issues/' + number;
  const samePath = provider.id === 'github' ? path.toLowerCase() === expectedPath.toLowerCase() : path === expectedPath;
  return samePath ? url.href : null;
}

function issueSummary(value, provider, repositoryPath, token) {
  if (!isRecord(value) || !isIssueNumber(value.number, provider)) throw forgeError('upstream_error');
  return {
    number: value.number,
    title: text(value.title, token, 1000),
    state: text(value.state, token, 64),
    url: webLink(value.html_url, provider, repositoryPath, value.number, token),
    updatedAt: text(value.updated_at, token, 128),
  };
}

function resultFor(value, provider, operation, input, token) {
  const trust = 'external';
  const repositoryPath = '/' + input.owner + '/' + input.repo;
  if (operation === 'repo.read') {
    if (!isRecord(value) || typeof value.full_name !== 'string' || typeof value.private !== 'boolean') {
      throw forgeError('upstream_error');
    }
    return { trust, repository: {
      owner: input.owner, repo: input.repo, fullName: text(value.full_name, token, 201),
      url: webLink(value.html_url, provider, repositoryPath, undefined, token),
      description: text(value.description, token, 4000), defaultBranch: text(value.default_branch, token, 256),
      private: value.private,
    } };
  }

  if (operation === 'issue.read') {
    const issue = issueSummary(value, provider, repositoryPath, token);
    if (issue.number !== input.number) throw forgeError('upstream_error');
    if (provider.id === 'github' && Object.hasOwn(value, 'pull_request')) throw forgeError('not_found');
    const body = text(value.body, token, maxResponseBytes);
    return { trust, issue: {
      ...issue, body: body === null ? null : boundedText(body, maxBodyLength),
      truncated: body !== null && body.length > maxBodyLength,
    } };
  }

  if (!Array.isArray(value)) throw forgeError('upstream_error');
  const { page, perPage } = input;
  const issues = value.slice(0, perPage)
    .filter(item => !(provider.id === 'github' && isRecord(item) && Object.hasOwn(item, 'pull_request')))
    .map(item => issueSummary(item, provider, repositoryPath, token));
  return { trust, issues, page, perPage, nextPage: value.length >= perPage && page < maxPage ? page + 1 : null };
}

export function createForgeReader({ fetch: request = globalThis.fetch, now = Date.now, resolveSecret } = {}) {
  const schedules = new Map();

  function takeReadSlot(providerId) {
    const at = now();
    const slots = (schedules.get(providerId) ?? []).filter(time => time > at - rateLimit.windowMs);
    if (slots.length >= rateLimit.max) throw forgeError('rate_limited');
    slots.push(at);
    schedules.set(providerId, slots);
  }

  async function fetchJson(url, provider, token) {
    const headers = { Accept: provider.id === 'github' ? 'application/vnd.github+json' : 'application/json' };
    if (provider.id === 'github') {
      headers['User-Agent'] = 'Ming-Agent';
      headers['X-GitHub-Api-Version'] = '2022-11-28';
    }
    if (token) headers.Authorization = 'Bearer ' + token;

    let response;
    try {
      response = await request(url, {
        method: 'GET', headers, redirect: 'error', credentials: 'omit', signal: AbortSignal.timeout(timeoutMs),
      });
    } catch { throw forgeError('upstream_error'); }
    const error = statusError(response);
    if (error) {
      cancelBody(response);
      throw forgeError(error);
    }
    return readJson(response);
  }

  return {
    async read(methodId, input, account = null, validateGrant) {
      const method = methods.get(methodId);
      if (!method) throw forgeError('unsupported_method');
      const { provider, operation } = method;
      const parsed = parseInput(input, provider, operation);

      const named = account !== null;
      let token;
      if (named) {
        if (provider.id === 'gitee') throw forgeError('credentials_unsupported');
        if (account?.connectorId !== provider.id || account.enabled !== true || typeof validateGrant !== 'function') {
          throw forgeError('permission_denied');
        }
        const { credentialRef } = account;
        if (!matches(credentialRef, referencePattern)) throw forgeError('credentials_unavailable');
        verifyGrant(validateGrant);
        try { token = (await resolveSecret('github', credentialRef))?.token; }
        catch { throw forgeError('credentials_unavailable'); }
        if (!matches(token, tokenPattern)) throw forgeError('credentials_unavailable');
      }

      let url = provider.api + '/repos/' + parsed.owner + '/' + parsed.repo;
      if (operation === 'issue.read') url += '/issues/' + parsed.number;
      if (operation === 'issues.list') url += '/issues?page=' + parsed.page + '&per_page=' + parsed.perPage;

      if (validateGrant !== undefined) verifyGrant(validateGrant);
      takeReadSlot(provider.id);
      const value = await fetchJson(url, provider, token);
      if (validateGrant !== undefined) verifyGrant(validateGrant);
      return resultFor(value, provider, operation, parsed, token);
    },
  };
}
