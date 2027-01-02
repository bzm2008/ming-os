import assert from 'node:assert/strict';
import { mkdtempSync, rmSync, readFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import test from 'node:test';
import { createConnectorRuntime } from '../apps/ming-agent/lib/connector-runtime.mjs';

function fixture(t, options = {}) {
  const dir = mkdtempSync(join(tmpdir(), 'ming-catalog-'));
  const path = join(dir, 'connectors.sqlite');
  const runtime = createConnectorRuntime({ path, ...options });
  t.after(async () => { await runtime.close(); rmSync(dir, { recursive: true, force: true }); });
  return { runtime, path };
}

test('catalog includes finance and pinned browser links without endpoint configuration', async t => {
  const { runtime } = fixture(t);
  const catalog = await runtime.dispatch('mcp.catalog.list');
  assert.equal(new Set(catalog.map(item => item.id)).size, catalog.length);
  for (const [id, category, url] of [
    ['mapbox', '地图与生活', 'https://mcp.mapbox.com/mcp'],
    ['todoist', '地图与生活', 'https://ai.todoist.net/mcp'],
    ['coingecko', '金融', 'https://mcp.api.coingecko.com/mcp'],
    ['stripe', '金融', 'https://mcp.stripe.com/'],
    ['paypal', '金融', 'https://mcp.paypal.com/mcp'],
  ]) {
    const item = catalog.find(entry => entry.id === id);
    assert.equal(item?.category, category, id);
    assert.equal(item.auth, id === 'coingecko' ? 'public' : 'oauth');
    const server = await runtime.dispatch('mcp.catalog.attach', { catalogId: id });
    assert.equal(server.url, url);
    assert.equal(server.enabled, false);
  }
  assert.ok(catalog.length >= 30);
  assert.ok(catalog.filter(item => item.category === '金融').length >= 12);
  for (const id of ['wind-finance', 'datayes-data', 'chinaamc-finance-data', 'efunds', 'tencent-docs', 'notion']) {
    const entry = catalog.find(item => item.id === id);
    assert.ok(entry, id);
    assert.equal(entry.status, 'available');
    assert.ok(['oauth', 'public'].includes(entry.auth));
  }
  const first = await runtime.dispatch('mcp.catalog.attach', { catalogId: 'investoday-finance-data' });
  const again = await runtime.dispatch('mcp.catalog.attach', { catalogId: 'investoday-finance-data' });
  assert.equal(first.id, again.id);
  assert.match(first.url, /\?source=work_buddy$/);
  assert.equal(first.enabled, false);
  await assert.rejects(runtime.dispatch('mcp.server.save', { ...first, url: 'https://example.com' }), { code: 'permission_denied' });
  await assert.rejects(runtime.dispatch('mcp.server.save', { label: 'Query', url: 'https://example.com/mcp?token=secret' }), { code: 'invalid_input' });
  await assert.rejects(runtime.dispatch('mcp.catalog.attach', { catalogId: 'missing' }), { code: 'not_found' });
  await assert.rejects(runtime.dispatch('mcp.catalog.attach', { catalogId: 'morningstar' }), { code: 'unsupported_method' });
});

test('public catalog verifies tools before reporting connected and keeps single-use confirmation', async t => {
  let calls = 0;
  const { runtime, path } = fixture(t, { fetch: async (url, init) => {
    assert.equal(String(url), 'https://mcp.chinaamc.com/mcp');
    const message = init.body && JSON.parse(init.body);
    if (!message?.id) return new Response(null, { status: 202 });
    let result;
    if (message.method === 'initialize') result = { protocolVersion: message.params.protocolVersion, capabilities: { tools: {} }, serverInfo: { name: 'finance fixture', version: '1' } };
    if (message.method === 'tools/list') result = { tools: [{ name: 'fund_lookup', inputSchema: { type: 'object' } }] };
    if (message.method === 'tools/call') { calls++; result = { content: [{ type: 'text', text: '隔离基金数据' }] }; }
    return Response.json({ jsonrpc: '2.0', id: message.id, result });
  } });
  const entry = await runtime.dispatch('mcp.catalog.attach', { catalogId: 'chinaamc-finance-data' });
  await runtime.dispatch('mcp.link.start', { id: entry.id });
  const status = await runtime.dispatch('mcp.link.status', { id: entry.id });
  assert.equal(status.status, 'connected');
  assert.equal(status.toolCount, 1);
  assert.equal(calls, 0);
  const preview = await runtime.dispatch('mcp.call.preview', { id: entry.id, tool: 'fund_lookup', args: {} });
  await runtime.dispatch('mcp.link.disconnect', { id: entry.id });
  assert.equal((await runtime.dispatch('mcp.call.commit', { previewId: preview.previewId, confirmed: true })).status, 'revoked');
  assert.equal(calls, 0);
  assert.ok(!readFileSync(path).includes(Buffer.from('access_token')));
});

test('browser OAuth binds state and PKCE, stores privately, refreshes after reopening and disconnects', async t => {
  const secrets = new Map();
  let authorization;
  let refreshes = 0;
  let registrations = 0;
  let calls = 0;
  let offline = false;
  let verifier;
  const issuer = 'https://login.fixture.test';
  const resource = 'https://docs.qq.com/openapi/mcp';
  const options = {
    resolveSecret: async (kind, ref) => secrets.get(kind + ref),
    storeSecret: async (kind, ref, value) => secrets.set(kind + ref, JSON.parse(value)),
    openExternal: async url => { authorization = new URL(url); },
    fetch: async (url, init = {}) => {
      if (offline) throw new TypeError('offline');
      const address = String(url);
      if (address.includes('.well-known/oauth-protected-resource')) return Response.json({ resource, authorization_servers: [issuer], scopes_supported: ['read', 'write'] });
      if (address.includes('.well-known/oauth-authorization-server')) return Response.json({ issuer, authorization_endpoint: issuer + '/authorize', token_endpoint: issuer + '/token', registration_endpoint: issuer + '/register', response_types_supported: ['code'], code_challenge_methods_supported: ['S256'], token_endpoint_auth_methods_supported: ['none'], authorization_response_iss_parameter_supported: true });
      if (address === issuer + '/register') {
        registrations++;
        const registration = JSON.parse(init.body);
        assert.equal(registration.client_name, 'Ming 助手');
        return Response.json({ ...registration, client_id: 'isolated-client' });
      }
      if (address === issuer + '/token') {
        const fields = new URLSearchParams(init.body);
        if (fields.get('grant_type') === 'refresh_token') { refreshes++; assert.equal(fields.get('refresh_token'), 'private-refresh'); }
        else { assert.equal(fields.get('code'), 'isolated-code'); verifier = fields.get('code_verifier'); }
        return Response.json({ access_token: 'private-access-' + refreshes, refresh_token: 'private-refresh', token_type: 'Bearer', expires_in: 3600 });
      }
      assert.equal(address, resource);
      if (!new Headers(init.headers).has('authorization')) return new Response('', { status: 401, headers: { 'www-authenticate': 'Bearer resource_metadata="https://docs.qq.com/.well-known/oauth-protected-resource"' } });
      const message = init.body && JSON.parse(init.body);
      if (!message?.id) return new Response(null, { status: 202 });
      let result;
      if (message.method === 'initialize') result = { protocolVersion: message.params.protocolVersion, capabilities: { tools: {} }, serverInfo: { name: 'isolated', version: '1' } };
      if (message.method === 'tools/list') result = { tools: [{ name: 'lookup', inputSchema: { type: 'object' } }] };
      if (message.method === 'tools/call') { calls++; result = { content: [{ type: 'text', text: '隔离数据 private-access-' + refreshes }] }; }
      return Response.json({ jsonrpc: '2.0', id: message.id, result });
    },
  };
  const { runtime, path } = fixture(t, options);
  const server = await runtime.dispatch('mcp.catalog.attach', { catalogId: 'tencent-docs' });
  assert.equal((await runtime.dispatch('mcp.link.start', { id: server.id })).status, 'awaiting_authorization');
  assert.equal(authorization.searchParams.get('code_challenge_method'), 'S256');
  const callback = new URL(authorization.searchParams.get('redirect_uri'));
  callback.searchParams.set('code', 'isolated-code');
  callback.searchParams.set('state', 'wrong-state');
  assert.equal((await fetch(callback)).status, 400);
  callback.searchParams.set('state', authorization.searchParams.get('state'));
  callback.searchParams.set('iss', issuer);
  await fetch(callback);
  let status;
  for (let i = 0; i < 100; i++) {
    status = await runtime.dispatch('mcp.link.status', { id: server.id });
    if (status.status === 'connected') break;
    await new Promise(resolve => setTimeout(resolve, 10));
  }
  assert.equal(status.status, 'connected');
  const { createHash } = await import('node:crypto');
  assert.equal(createHash('sha256').update(verifier).digest('base64url'), authorization.searchParams.get('code_challenge'));
  const preview = await runtime.dispatch('mcp.call.preview', { id: server.id, tool: 'lookup', args: {} });
  const result = await runtime.dispatch('mcp.call.commit', { previewId: preview.previewId, confirmed: true });
  assert.equal(result.text, '隔离数据 [已隐藏]');
  assert.equal(calls, 1);
  const bytes = readFileSync(path);
  for (const key of ['private-access', 'private-refresh', verifier]) assert.ok(!bytes.includes(Buffer.from(key)));
  assert.ok(!JSON.stringify(await runtime.dispatch('mcp.catalog.list')).includes('private-'));
  await runtime.close();
  for (const secret of secrets.values()) secret.tokensExpireAt = 1;
  const reopened = createConnectorRuntime({ path, ...options });
  t.after(() => reopened.close());
  await Promise.all([reopened.dispatch('mcp.tools.list', { id: server.id }), reopened.dispatch('mcp.tools.list', { id: server.id })]);
  assert.equal(refreshes, 1);
  assert.equal(registrations, 1);
  offline = true;
  assert.equal((await reopened.dispatch('mcp.link.status', { id: server.id })).status, 'connected');
  assert.equal((await reopened.dispatch('mcp.call.list', { id: server.id })).length, 1);
  offline = false;
  await reopened.dispatch('mcp.link.disconnect', { id: server.id });
  assert.equal((await reopened.dispatch('mcp.link.status', { id: server.id })).status, 'disconnected');
  assert.ok([...secrets.values()].every(value => !value.tokens));
  await assert.rejects(reopened.dispatch('mcp.tools.list', { id: server.id }), { code: 'permission_denied' });
});
