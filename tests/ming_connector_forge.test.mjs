import assert from 'node:assert/strict';
import test from 'node:test';
import { createForgeReader, forgeReadMethods } from '../apps/ming-agent/lib/connector-forge.mjs';
import { feishuReadMethod } from '../apps/ming-agent/lib/connector-feishu.mjs';

const repoInput = { owner: 'org', repo: 'sample' };
const account = { connectorId: 'github', enabled: true, credentialRef: 'work-token' };
const allow = () => {};
const token = 'github_pat_mock_DO_NOT_RETURN';

function repo(provider = 'github', overrides = {}) {
  return {
    full_name: 'org/sample', description: 'External project', default_branch: 'main', private: false,
    html_url: 'https://' + provider + '.com/org/sample', ...overrides,
  };
}

function issue(number, provider = 'github', overrides = {}) {
  return {
    number, title: 'External issue', body: 'Read the report', state: 'open',
    html_url: 'https://' + provider + '.com/org/sample/issues/' + number,
    updated_at: '2026-11-26T01:23:45Z', ...overrides,
  };
}

function harness(response, options = {}) {
  const calls = [];
  const reader = createForgeReader({
    fetch: async (url, init) => {
      calls.push({ url: String(url), ...init, headers: new Headers(init.headers) });
      return typeof response === 'function' ? response() : Response.json(response);
    },
    ...options,
  });
  return { reader, calls };
}

test('exposes six immutable read methods matching Feishu metadata fields', () => {
  assert.deepEqual(forgeReadMethods.map(method => method.methodId).sort(), [
    'gitee.issue.read', 'gitee.issues.list', 'gitee.repo.read',
    'github.issue.read', 'github.issues.list', 'github.repo.read',
  ]);
  assert.ok(Object.isFrozen(forgeReadMethods));
  for (const method of forgeReadMethods) {
    assert.deepEqual(Object.keys(method).sort(), Object.keys(feishuReadMethod).sort());
    assert.ok(Object.isFrozen(method) && Object.isFrozen(method.scopes) && Object.isFrozen(method.rateLimit));
    assert.equal(method.actionClass, 'read');
    assert.equal(method.risk, 'low');
    assert.equal(method.idempotent, true);
    assert.equal(method.requiresConfirm, false);
    assert.equal(method.billing, 'none');
  }
});

test('reads GitHub and Gitee public repositories anonymously from their official APIs', async () => {
  for (const [provider, origin] of [['github', 'https://api.github.com'], ['gitee', 'https://gitee.com/api/v5']]) {
    let lookups = 0;
    const { reader, calls } = harness(repo(provider, { unexpected: 'ignore' }), {
      resolveSecret: () => { lookups++; },
    });
    assert.deepEqual(await reader.read(provider + '.repo.read', repoInput), {
      trust: 'external',
      repository: {
        owner: 'org', repo: 'sample', fullName: 'org/sample', url: 'https://' + provider + '.com/org/sample',
        description: 'External project', defaultBranch: 'main', private: false,
      },
    });
    assert.equal(lookups, 0);
    assert.equal(calls.length, 1);
    assert.equal(calls[0].url, origin + '/repos/org/sample');
    assert.equal(calls[0].method, 'GET');
    assert.equal(calls[0].redirect, 'error');
    assert.ok(calls[0].signal instanceof AbortSignal);
    assert.equal(calls[0].headers.has('authorization'), false);
    assert.equal(calls[0].headers.has('cookie'), false);
    assert.equal(calls[0].body, undefined);
  }
});

test('requests one bounded GitHub page and counts pull requests only toward pagination', async () => {
  const { reader, calls } = harness(() => Response.json([
    issue(5, 'github', { pull_request: { url: 'https://anywhere.invalid' } }), issue(6),
  ], { headers: { Link: '<https://anywhere.invalid/?access_token=mock>; rel="next"' } }));
  assert.deepEqual(await reader.read('github.issues.list', { ...repoInput, page: 2, perPage: 2 }), {
    trust: 'external',
    issues: [{
      number: 6, title: 'External issue', state: 'open', url: 'https://github.com/org/sample/issues/6',
      updatedAt: '2026-11-26T01:23:45Z',
    }],
    page: 2, perPage: 2, nextPage: 3,
  });
  assert.deepEqual(calls.map(call => call.url), ['https://api.github.com/repos/org/sample/issues?page=2&per_page=2']);
});

test('bounds Gitee paging even at the last permitted page', async () => {
  const { reader, calls } = harness([issue('IAbC1', 'gitee'), issue('IDef2', 'gitee')]);
  const result = await reader.read('gitee.issues.list', { ...repoInput, page: 100, perPage: 1 });
  assert.deepEqual(result.issues.map(item => item.number), ['IAbC1']);
  assert.equal(result.nextPage, null);
  assert.equal(calls[0].url, 'https://gitee.com/api/v5/repos/org/sample/issues?page=100&per_page=1');
});

test('preserves Gitee issue number case and bounds detail text without splitting a surrogate pair', async () => {
  const { reader, calls } = harness(issue('IAbC1', 'gitee', {
    body: 'x'.repeat(23_999) + '😀x',
    body_html: '<script>ignored</script>',
    html_url: 'https://gitee.com@elsewhere.invalid/org/sample/issues/IAbC1?access_token=mock',
  }));
  assert.deepEqual(await reader.read('gitee.issue.read', { ...repoInput, number: 'IAbC1' }), {
    trust: 'external',
    issue: {
      number: 'IAbC1', title: 'External issue', body: 'x'.repeat(23_999), state: 'open',
      url: null, updatedAt: '2026-11-26T01:23:45Z', truncated: true,
    },
  });
  assert.equal(calls[0].url, 'https://gitee.com/api/v5/repos/org/sample/issues/IAbC1');
});

test('rejects a GitHub pull request substituted for an issue detail', async () => {
  const { reader } = harness(issue(7, 'github', { pull_request: {} }));
  await assert.rejects(reader.read('github.issue.read', { ...repoInput, number: 7 }), { code: 'not_found' });
});

test('rejects unrecognized methods and inputs before credentials or HTTP', async () => {
  let lookups = 0;
  const { reader, calls } = harness(repo(), { resolveSecret: () => { lookups++; } });
  for (const input of [
    null, [], { ...repoInput, owner: 'org\n' }, { ...repoInput, owner: 'https://gitee.com' },
    { ...repoInput, repo: '..' }, { ...repoInput, repo: '%2e%2e' }, { ...repoInput, repo: 'a/b' },
    { ...repoInput, repo: 'a\\b' }, { ...repoInput, repo: 'a?b' }, { ...repoInput, repo: 'x'.repeat(101) },
    { ...repoInput, token }, { ...repoInput, origin: 'https://elsewhere.invalid' },
  ]) {
    await assert.rejects(reader.read('github.repo.read', input, account, allow), { code: 'invalid_input' });
  }
  for (const input of [{ page: 101 }, { page: 0 }, { page: '1' }, { page: null }, { perPage: 31 }, { perPage: 1.5 }]) {
    await assert.rejects(reader.read('github.issues.list', { ...repoInput, ...input }), { code: 'invalid_input' });
  }
  await assert.rejects(reader.read('github.issue.read', { ...repoInput, number: '7' }), { code: 'invalid_input' });
  await assert.rejects(reader.read('gitee.issue.read', { ...repoInput, number: '../I42' }), { code: 'invalid_input' });
  await assert.rejects(reader.read('github.issue.create', repoInput, account, allow), { code: 'unsupported_method' });
  assert.deepEqual(calls, []);
  assert.equal(lookups, 0);
});

test('uses the selected GitHub reference only after a grant and redacts reflected credentials', async () => {
  const sequence = [];
  const { reader, calls } = harness(() => {
    sequence.push('GET');
    return Response.json(issue(7, 'github', {
      body: 'echo ' + token, title: token, updated_at: token, access_token: token,
      html_url: 'https://github.com/org/sample/issues/7?access_token=' + token,
    }));
  }, {
    resolveSecret: async (kind, ref) => {
      sequence.push('secret');
      assert.equal(kind, 'github');
      assert.equal(ref, 'work-token');
      return { token };
    },
  });
  const validate = () => { sequence.push('grant'); };
  const result = await reader.read('github.issue.read', { ...repoInput, number: 7 }, account, validate);
  assert.deepEqual(sequence, ['grant', 'secret', 'grant', 'GET', 'grant']);
  assert.equal(calls[0].url, 'https://api.github.com/repos/org/sample/issues/7');
  assert.equal(calls[0].headers.get('authorization'), 'Bearer ' + token);
  assert.equal(result.issue.url, null);
  assert.equal(JSON.stringify(result).includes(token), false);
});

test('requires enabled provider-matched accounts and a live grant before lookup', async () => {
  let lookups = 0;
  const { reader, calls } = harness(repo(), {
    resolveSecret: async () => { lookups++; return { token }; },
  });
  for (const [chosen, validate, code] of [
    [account, undefined, 'permission_denied'],
    [account, () => false, 'permission_denied'],
    [account, async () => { throw new Error(token); }, 'permission_denied'],
    [{ ...account, enabled: false }, allow, 'permission_denied'],
    [{ ...account, connectorId: 'gitee' }, allow, 'permission_denied'],
    [{ ...account, credentialRef: 'invalid ref' }, allow, 'credentials_unavailable'],
  ]) {
    await assert.rejects(reader.read('github.repo.read', repoInput, chosen, validate), { code });
  }
  await assert.rejects(reader.read('gitee.repo.read', repoInput, { ...account, connectorId: 'gitee' }, allow), {
    code: 'credentials_unsupported',
  });
  assert.equal(lookups, 0);
  assert.deepEqual(calls, []);
});

test('revoked authorization blocks both outbound requests and delivery of upstream data', async () => {
  const deny = error => error.code === 'permission_denied' && !error.message.includes(token) && !error.cause;
  let granted = true;
  const validate = () => { if (!granted) throw new Error(token); };
  const revokedDuringLookup = harness(repo(), {
    resolveSecret: async () => { granted = false; return { token }; },
  });
  await assert.rejects(revokedDuringLookup.reader.read('github.repo.read', repoInput, account, validate), deny);
  assert.deepEqual(revokedDuringLookup.calls, []);

  granted = true;
  const revokedDuringFetch = harness(() => {
    granted = false;
    return Response.json(repo('github', { private: true }));
  }, { resolveSecret: async () => ({ token }) });
  await assert.rejects(revokedDuringFetch.reader.read('github.repo.read', repoInput, account, validate), deny);
  assert.equal(revokedDuringFetch.calls.length, 1);
});

test('reports credential errors without retrying anonymously or exposing lookup failures', async () => {
  for (const resolveSecret of [
    async () => { throw Object.assign(new Error(token), { code: 'credentials_unavailable' }); },
    async () => ({ token: token + '\r\nExtra: header' }),
    async () => ({}),
  ]) {
    const { reader, calls } = harness(repo(), { resolveSecret });
    await assert.rejects(reader.read('github.repo.read', repoInput, account, allow), err =>
      err.code === 'credentials_unavailable' && !err.message.includes(token) && !err.cause);
    assert.deepEqual(calls, []);
  }
});

test('uses fresh credentials for each named call and keeps subsequent public reads anonymous', async () => {
  let current = token;
  const { reader, calls } = harness(repo(), { resolveSecret: async () => ({ token: current }) });
  await reader.read('github.repo.read', repoInput, account, allow);
  current = 'github_pat_mock_ROTATED';
  await reader.read('github.repo.read', repoInput, account, allow);
  await reader.read('github.repo.read', repoInput);
  assert.deepEqual(calls.map(call => call.headers.get('authorization')), [
    'Bearer ' + token, 'Bearer ' + current, null,
  ]);
});

test('applies the optional public grant before HTTP and after the response', async () => {
  let granted = false;
  const { reader, calls } = harness(() => {
    granted = false;
    return Response.json(repo('gitee'));
  });
  const validate = () => granted;
  await assert.rejects(reader.read('gitee.repo.read', repoInput, null, validate), { code: 'permission_denied' });
  assert.equal(calls.length, 0);
  granted = true;
  await assert.rejects(reader.read('gitee.repo.read', repoInput, null, validate), { code: 'permission_denied' });
  assert.equal(calls.length, 1);
});

test('rejects redirects, rate-limit or denial bodies, and malformed upstream data without exposing details', async () => {
  for (const [makeResponse, code] of [
    [() => new Response(token, { status: 301, headers: { Location: 'https://elsewhere.invalid/' + token } }), 'upstream_error'],
    [() => new Response(token, { status: 403, headers: { 'X-RateLimit-Remaining': '0' } }), 'rate_limited'],
    [() => new Response(token, { status: 403 }), 'upstream_denied'],
    [() => new Response(token, { status: 429 }), 'rate_limited'],
    [() => new Response(token, { status: 404 }), 'not_found'],
    [() => new Response(token), 'upstream_error'],
    [() => Response.json([]), 'upstream_error'],
    [() => { throw Object.assign(new Error(token), { code: 'upstream_denied' }); }, 'upstream_error'],
  ]) {
    const { reader, calls } = harness(makeResponse);
    await assert.rejects(reader.read('github.repo.read', repoInput), err =>
      err.code === code && !err.message.includes(token) && !err.cause);
    assert.equal(calls.length, 1);
  }
});

test('bounds streamed responses even when the declared length is smaller', async () => {
  let cancelled = false;
  const stream = new ReadableStream({
    start(controller) {
      controller.enqueue(new Uint8Array(1024 * 1024));
      controller.enqueue(new Uint8Array(1));
    },
    cancel() { cancelled = true; },
  });
  const { reader } = harness(() => new Response(stream, { headers: { 'Content-Length': '1' } }));
  await assert.rejects(reader.read('github.repo.read', repoInput), { code: 'response_too_large' });
  assert.equal(cancelled, true);
});

test('limits request bursts per provider and recovers when the time window expires', async () => {
  let at = 100;
  const { reader, calls } = harness(repo(), { now: () => at });
  for (let i = 0; i < 5; i++) await reader.read('github.repo.read', repoInput);
  await assert.rejects(reader.read('github.repo.read', repoInput), { code: 'rate_limited' });
  await reader.read('gitee.repo.read', repoInput);
  at += 1000;
  await reader.read('github.repo.read', repoInput);
  assert.equal(calls.length, 7);
});
