import assert from 'node:assert/strict';
import { EventEmitter, once } from 'node:events';
import { chmod, mkdir, mkdtemp, rm, unlink } from 'node:fs/promises';
import http from 'node:http';
import net from 'node:net';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { test } from 'node:test';
import { accountModelId, createBrokerConnection, createScaAccount, createSystemAccountManager, ScaError } from '../apps/ming-agent/lib/sca-account.mjs';
import { startScaProvider } from '../apps/ming-agent/lib/sca-provider.mjs';

test('free accounts migrate a stored Auto selection to the Free model', () => {
  const free = {loggedIn: true, plan: {key: 'free'}, models: [{id: 'free', available: true}]};
  assert.equal(accountModelId(free, 'auto'), 'free');
  assert.equal(accountModelId(free, 'free'), 'free');
  free.models.push({id: 'glm-5.3', billingMode: 'payg', available: true});
  assert.equal(accountModelId(free, 'glm-5.3'), 'glm-5.3');
  const paid = {loggedIn: true, plan: {key: 'plus'}, models: [{id: 'auto'}, {id: 'glm-5.3'}]};
  assert.equal(accountModelId(paid, 'glm-5.3'), 'glm-5.3');
  assert.equal(accountModelId(paid, 'free'), 'auto');
});

test('account model catalog keeps pay-as-you-go metadata for free users', { timeout: 4000 }, async t => {
  const { connect } = await fixture(t, (_req, res) => {
    res.setHeader('Content-Type', 'application/json');
    res.end(JSON.stringify({
      loggedIn: true,
      plan: {key: 'free'},
      models: [{
        id: 'glm-5.3', name: 'GLM 5.3', available: true,
        billingMode: 'payg', billingHint: '按量付费，按实际用量扣费', currency: 'CNY',
        priceBasis: 'per 1M tokens',
        inputPrice: 0.004, outputPrice: 0.016, callPrice: 0.02,
        lastError: '当前模型暂不可用',
        paygInputPer1m: 0.004, paygOutputPer1m: 0.016,
      }],
    }));
  });
  const models = (await createScaAccount({connect}).getAccount()).models;
  assert.deepEqual(models, [{
    id: 'glm-5.3', name: 'GLM 5.3', available: true,
    billingMode: 'payg', billingHint: '按量付费，按实际用量扣费', currency: 'CNY',
    priceBasis: 'per 1M tokens',
    inputPrice: 0.004, outputPrice: 0.016, callPrice: 0.02,
    paygInputPer1m: 0.004, paygOutputPer1m: 0.016,
  }]);
});

test('SCA exposes actionable messages for quota, permission, conflict, and tool-model errors', () => {
  const expected = new Map([
    ['quota', '按量付费额度或请求频率已达上限'],
    ['denied', '当前账户无权执行此操作'],
    ['conflict', '请求状态已变化'],
    ['software_tools_unavailable', '更换模型或稍后重试'],
  ]);
  for (const [code, message] of expected) assert.match(new ScaError(code).message, new RegExp(message));
});

test('SCA broker error responses preserve their public error codes', async t => {
  const cases = [
    [402, 'credit_balance_empty'],
    [429, 'quota'],
    [403, 'denied'],
    [409, 'conflict'],
    [503, 'software_tools_unavailable'],
  ];
  let index = 0;
  const {connect} = await fixture(t, (_req, res) => {
    const [status, code] = cases[index++];
    res.writeHead(status, {'Content-Type': 'application/json'});
    res.end(JSON.stringify({error: {code, message: 'upstream detail'}}));
  });
  const account = createScaAccount({connect});
  for (const [, upstreamCode] of cases) {
    await assert.rejects(account.searchWeb({query: 'news', topic: 'news', depth: 'deep'}),
      error => error.code === upstreamCode && error.message !== 'upstream detail');
  }
  assert.match(new ScaError('credit_balance_empty').message, /充值.*Free/u);
});

async function fixture(t, handler) {
  const runtimeDir = await mkdtemp(join(tmpdir(), 'sca-'));
  const directory = join(runtimeDir, 'ming-ai');
  const path = join(directory, 'sca.sock');
  const server = http.createServer(handler);
  let activated = 0;
  const connect = createBrokerConnection({
    runtimeDir,
    activate: async () => {
      activated++;
      if (server.listening) return;
      await mkdir(directory, { mode: 0o700 });
      server.listen(path);
      await once(server, 'listening');
      await chmod(path, 0o600);
    },
  });
  t.after(async () => {
    server.closeAllConnections();
    if (server.listening) await new Promise(resolve => server.close(resolve));
    await rm(runtimeDir, { recursive: true, force: true });
  });
  return { connect, path, activated: () => activated };
}

test('account activates lazily and only returns public fields', { timeout: 4000 }, async t => {
  const jwt = 'private-fixture-token';
  const devices = new Map([
    ['/account', { loggedIn: true, username: '铭', usage: { remaining: 4, token: jwt }, token: jwt }],
    ['/login/start', { deviceCode: 'fixture-code', userCode: '123456',
      verificationUrl: 'https://sca-hub.cn/device/authorize', expiresIn: 600, interval: 3, token: jwt }],
    ['/login/poll', { status: 'denied', token: jwt }],
    ['/logout', { loggedIn: false }],
  ]);
  const { connect, path, activated } = await fixture(t, (req, res) => {
    assert.equal(req.headers.authorization, undefined);
    assert.equal(req.method, req.url === '/account' ? 'GET' : 'POST');
    res.setHeader('Content-Type', 'application/json');
    res.end(JSON.stringify(devices.get(req.url)));
  });
  const account = createScaAccount({ connect });
  assert.deepEqual(await account.getAccount(), { loggedIn: true, username: '铭', usage: { remaining: 4 } });
  assert.equal(activated(), 1);
  assert.deepEqual(await account.startLogin(), {
    deviceCode: 'fixture-code', userCode: '123456', verificationUrl: 'https://sca-hub.cn/device/authorize',
    expiresIn: 600, interval: 3,
  });
  assert.deepEqual(await account.pollLogin('fixture-code'), { status: 'denied' });
  await account.logout();
  assert.equal(activated(), 1);
  await chmod(path, 0o666);
  assert.deepEqual(await account.getAccount(), { loggedIn: false, error: 'broker_unavailable' });
  await unlink(path);
  await chmod(join(path, '..'), 0o755);
  assert.deepEqual(await account.getAccount(), { loggedIn: false, error: 'broker_unavailable' });
  assert.equal(activated(), 1);
});

test('explicit refresh bypasses the account metadata cache', async t => {
  const { connect } = await fixture(t, (req, res) => {
    assert.equal(req.method, 'GET');
    assert.equal(req.url, '/account?refresh=1');
    res.setHeader('Content-Type', 'application/json');
    res.end(JSON.stringify({loggedIn:true,usage:{remaining:3}}));
  });
  assert.deepEqual(await createScaAccount({connect}).getAccount({refresh:true}), {
    loggedIn:true,usage:{remaining:3},
  });
});

test('web search sends a bounded request and returns only validated source fields', async t => {
  let payload;
  const privateToken = 'private-fixture-token';
  const { connect, activated } = await fixture(t, async (req, res) => {
    assert.equal(req.method, 'POST');
    assert.equal(req.url, '/search');
    assert.equal(req.headers.authorization, undefined);
    const chunks = [];
    for await (const chunk of req) chunks.push(chunk);
    payload = JSON.parse(Buffer.concat(chunks).toString('utf8'));
    res.setHeader('Content-Type', 'application/json');
    res.end(JSON.stringify({answer: 'Fixture research summary.', topic: 'news', depth: 'deep',
      accountToken: privateToken, results: [{title: 'Fixture story', url: 'https://news.example.test/story',
        content: 'A recent development.', published: '2026-11-28T08:00:00Z', score: 0.93,
        accountToken: privateToken, internal: 'omit'}]}));
  });
  const account = createScaAccount({connect});
  await assert.rejects(account.searchWeb({query: '', topic: 'news', depth: 'deep'}),
    error => error.code === 'bad_request');
  assert.equal(activated(), 0);
  const result = await account.searchWeb({query: '  AI news  ', topic: 'news', depth: 'deep'});
  assert.deepEqual(payload, {query: 'AI news', topic: 'news', depth: 'deep'});
  assert.deepEqual(result, {answer: 'Fixture research summary.', topic: 'news', depth: 'deep',
    results: [{title: 'Fixture story', url: 'https://news.example.test/story', content: 'A recent development.',
      published: '2026-11-28T08:00:00Z', score: 0.93}]});
  assert.equal(JSON.stringify(result).includes(privateToken), false);
});

test('web search rejects unsafe URLs and malformed results from the broker', async t => {
  const {connect} = await fixture(t, (_req, res) => {
    res.setHeader('Content-Type', 'application/json');
    res.end(JSON.stringify({topic: 'news', depth: 'deep', results: [{title: 'Unsafe', url: 'javascript:alert(1)',
      content: 'fixture', published: null, score: 1}]}));
  });
  await assert.rejects(createScaAccount({connect}).searchWeb({query: 'AI news', topic: 'news', depth: 'deep'}),
    error => error.code === 'server');
});

test('web search validates topic, depth, controls and lengths without opening the broker', async () => {
  let connects = 0;
  const account = createScaAccount({connect: async () => { connects++; throw new Error('unexpected connection'); }});
  for (const input of [
    {query: 'ok', topic: '', depth: 'deep'},
    {query: 'ok', topic: 'news', depth: 'deep\nunsafe'},
    {query: 'x'.repeat(2001), topic: 'news', depth: 'deep'},
  ]) {
    await assert.rejects(account.searchWeb(input), error => error.code === 'bad_request');
  }
  assert.equal(connects, 0);
});

test('provider authenticates one path, relays JSON and exposes early Chinese SSE', { timeout: 4000 }, async t => {
  let hit = 0;
  let payload;
  let next;
  const { connect } = await fixture(t, async (req, res) => {
    assert.equal(req.url, '/v1/chat/completions');
    assert.equal(req.headers.authorization, undefined);
    hit++;
    const body = [];
    for await (const chunk of req) body.push(chunk);
    payload = JSON.parse(Buffer.concat(body));
    res.writeHead(200, { 'Content-Type': 'text/event-stream', 'x-request-id': 'fixture-id' });
    next = () => res.end('data: [DONE]\n\n');
    const data = Buffer.from('data: {"choices":[{"delta":{"content":"你好"}}]}\n\n');
    const split = data.indexOf(Buffer.from('你')) + 1;
    res.write(data.subarray(0, split));
    setImmediate(() => res.write(data.subarray(split)));
  });
  const provider = await startScaProvider({ connect });
  t.after(provider.close);
  const endpoint = provider.baseUrl + '/chat/completions';
  const headers = { Authorization: 'Bearer ' + provider.apiKey, 'Content-Type': 'application/json' };
  assert.match(provider.baseUrl, /^http:\/\/127\.0\.0\.1:\d+\/v1$/);
  assert.equal((await fetch(endpoint, { method: 'POST', body: '{}' })).status, 401);
  assert.equal((await fetch(endpoint + '?x=1', { method: 'POST', headers, body: '{}' })).status, 404);
  assert.equal((await fetch(endpoint, { headers })).status, 404);
  // Verify early rejection before uploading bytes. Uploading into the closing TCP connection can reset the client.
  const oversized = http.request(endpoint, { method: 'POST', headers: { ...headers, 'Content-Length': 2 * 1024 * 1024 + 1 } });
  oversized.flushHeaders();
  const [rejected] = await once(oversized, 'response');
  assert.equal(rejected.statusCode, 413);
  const rejectionChunks = [];
  for await (const bytes of rejected) rejectionChunks.push(bytes);
  assert.equal(JSON.parse(Buffer.concat(rejectionChunks)).error.code, 'too_large');
  assert.equal(hit, 0);
  const body = { model: 'auto', stream: true, messages: [{ role: 'tool', tool_call_id: 'one', content: '结果' }] };
  const response = await fetch(endpoint, { method: 'POST', headers, body: JSON.stringify(body) });
  assert.equal(response.headers.get('x-request-id'), 'fixture-id');
  assert.deepEqual(payload, body);
  const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
  let buffer = '';
  while (!buffer.includes('\n\n')) buffer += (await reader.read()).value;
  assert.match(buffer, /你好/);
  next();
  assert.match((await reader.read()).value, /\[DONE\]/);
  assert.equal((await reader.read()).done, true);
});

test('provider cancellation and close tear down the original Unix request; an interrupted response stays interrupted',
  { timeout: 4000 }, async t => {
    let hit = 0;
    let waitForClose;
    const { connect } = await fixture(t, (req, res) => {
      hit++;
      waitForClose = once(res, 'close');
      req.resume();
      res.writeHead(200, { 'Content-Type': 'text/event-stream' });
      res.write('data: partial\n\n');
      if (hit === 1) setTimeout(() => res.destroy(), 25);
    });
    const provider = await startScaProvider({ connect });
    t.after(provider.close);
    const options = { method: 'POST', body: '{}', headers: { Authorization: 'Bearer ' + provider.apiKey } };
    const endpoint = provider.baseUrl + '/chat/completions';
    const interrupted = (await fetch(endpoint, options)).body.getReader();
    assert.match(Buffer.from((await interrupted.read()).value).toString(), /partial/);
    await assert.rejects(interrupted.read());
    const controller = new AbortController();
    const reply = await fetch(endpoint, { ...options, signal: controller.signal });
    assert.equal(reply.status, 200);
    controller.abort();
    await waitForClose;
    const active = await fetch(endpoint, options);
    assert.equal(active.status, 200);
    await provider.close();
    await waitForClose;
    assert.equal(hit, 3);
  });

test('Ming OS opens exactly the installed system dialog with no arguments', async () => {
  const calls = [];
  const info = {isFile: () => true, mode: 0o755, uid: 0};
  let detached = false;
  const manager = createSystemAccountManager({platform: 'linux',
    inspect: async path => { calls.push(['stat', path]); return info; },
    launch: (...args) => {
      calls.push(['spawn', ...args]);
      const child = new EventEmitter();
      child.unref = () => { detached = true; };
      queueMicrotask(() => child.emit('spawn'));
      return child;
    },
  });
  assert.equal(await manager.available(), true);
  await manager.open();
  assert.deepEqual(calls.at(-1), ['spawn', '/usr/local/bin/ming-sca-account', [],
    {shell: false, detached: true, stdio: 'ignore'}]);
  assert(detached);
  for (const bad of [{...info, uid: 1000}, {...info, mode: 0o777}, {...info, isFile: () => false}]) {
    const unsafe = createSystemAccountManager({platform: 'linux', inspect: async () => bad, launch: assert.fail});
    assert.equal(await unsafe.available(), false);
    await assert.rejects(unsafe.open());
  }
  assert.equal(await createSystemAccountManager({platform: 'darwin', inspect: async () => info}).available(), false);
});

test('fast shared account status requests no model metadata and drops private fields', async t => {
  const rr = '0123456789abcdef'.repeat(2);
  const server = http.createServer((req,res) => {
    assert.equal(req.method,'GET');
    assert.equal(req.url,'/account?status=1');
    assert.equal(req.headers.authorization,undefined);
    res.end(JSON.stringify({loggedIn:true,username:'测试',sessionRevision:rr,token:'secret',usage:{private:'drop'}}));
  });
  server.listen(0,'127.0.0.1');
  await once(server,'listening');
  t.after(() => new Promise(resolve => server.close(resolve)));
  const connect = async signal => net.createConnection({host:'127.0.0.1',port:server.address().port,signal});
  assert.deepEqual(await createScaAccount({connect}).getAccountStatus(),
    {loggedIn:true,username:'测试',sessionRevision:rr});
});
