import assert from 'node:assert/strict';
import { EventEmitter } from 'node:events';
import { PassThrough } from 'node:stream';
import test from 'node:test';
import { createConnectorLinks } from '../apps/ming-agent/lib/connector-link.mjs';
import { createFeishuLink } from '../apps/ming-agent/lib/connector-feishu-link.mjs';

function runtimeFixture() {
  const accounts = [];
  const grants = [];
  return { accounts, grants, async dispatch(action, payload) {
    if (action === 'connector.list') return {accounts,methods:[{connectorId:'github',methodId:'github.repo.read',actionClass:'read'}]};
    if (action === 'connector.account.save') { const account = {...payload,id:payload.id ?? 'account-' + accounts.length}; accounts.push(account); return account; }
    if (action === 'connector.method.set') grants.push(payload);
  }};
}

test('GitHub browser association attaches a verified identity and never returns the token', async () => {
  const runtime = runtimeFixture();
  const stored = [];
  const link = createConnectorLinks({runtime,exec:async () => ({stdout:'fixture_token\n'}),
    store:async (...args) => stored.push(args),fetch:async (url,options) => {
      assert.equal(url,'https://api.github.com/user');
      assert.equal(options.headers.Authorization,'Bearer fixture_token');
      return Response.json({login:'sample-user'});
    }});
  const value = await link.start();
  assert.equal(value.status,'connected');
  assert.equal(value.username,'sample-user');
  assert.equal(stored.length,1);
  assert.equal(runtime.grants.length,1);
  assert.doesNotMatch(JSON.stringify(value),/fixture_token/);
  link.close();
});

test('GitHub exposes one device prompt during concurrent starts and saves after successful CLI exit', async () => {
  const runtime = runtimeFixture();
  let authenticated = false;
  let launches = 0;
  const child = new EventEmitter();
  child.stdout = new PassThrough(); child.stderr = new PassThrough(); child.kill = () => {};
  const link = createConnectorLinks({runtime,exec:async () => {
    if (!authenticated) throw new Error('not logged in');
    return {stdout:'fixture_token'};
  }, launch:() => { launches++; return child; },store:async () => {},fetch:async () => Response.json({login:'sample'})});
  await Promise.all([link.start(),link.start()]);
  assert.equal(launches,1);
  child.stderr.write('First copy your one-time code: ABCD-1234');
  assert.equal(link.status().userCode,'ABCD-1234');
  authenticated = true;
  child.emit('close',0);
  for (let i=0; i<20 && link.status().status==='pending'; i++) await new Promise(resolve => setImmediate(resolve));
  assert.equal(link.status().status,'connected');
  link.close();
});

test('Feishu PersonalAgent registration stores credentials privately and grants only reading', async () => {
  const runtime = runtimeFixture();
  const stored = [];
  let at = 0;
  let polls = 0;
  const link = createFeishuLink({runtime,now:() => at,store:async (...args) => stored.push(args),fetch:async (url,options) => {
    assert.equal(url,'https://accounts.feishu.cn/oauth/v1/app/registration');
    const form = options.body;
    if (form.get('action') === 'begin') {
      assert.equal(form.get('archetype'),'PersonalAgent');
      return Response.json({device_code:'opaque/'.repeat(90),user_code:'ABCD-EFGH',interval:5,expires_in:3600,
        verification_uri_complete:'https://open.feishu.cn/page/launcher?user_code=ABCD-EFGH'});
    }
    polls++;
    return Response.json(polls===1 ? {error:'authorization_pending'} :
      {client_id:'cli_fixture',client_secret:'private_fixture_secret',user_info:{tenant_brand:'feishu'}});
  }});
  const start = await link.start();
  assert.equal(start.status,'pending');
  assert.doesNotMatch(JSON.stringify(start),/opaque/);
  assert.match(link.verificationUrl(),/^https:\/\/open.feishu.cn\//);
  await link.status(); assert.equal(polls,0);
  at=5000; assert.equal((await link.status()).status,'pending');
  at=10000;
  const result = await link.status();
  assert.equal(result.status,'connected');
  assert.equal(stored.length,1);
  assert.equal(runtime.accounts.length,1);
  assert.deepEqual(runtime.grants.map(g => g.methodId),['feishu.doc.read']);
  assert.doesNotMatch(JSON.stringify(result),/private_fixture_secret/);
  assert.equal(link.verificationUrl(),undefined);
  link.close();
});

test('Feishu rejects foreign authorization hosts, denial and expiry without saving an account', async () => {
  for (const outcome of ['foreign','denied','expired']) {
    let at = 0;
    const runtime = runtimeFixture();
    const link = createFeishuLink({runtime,now:() => at,store:async () => assert.fail('must not store'),fetch:async (url,options) => {
      if (options.body.get('action') === 'begin') return Response.json({device_code:'fixture',user_code:'ABCD',interval:1,expires_in:5,
        verification_uri_complete:outcome==='foreign' ? 'https://example.invalid/login' : 'https://open.feishu.cn/page/launcher'});
      return Response.json({error:'access_denied'});
    }});
    if (outcome==='foreign') await assert.rejects(link.start(),/授权地址/);
    else {
      await link.start(); at = outcome==='expired' ? 6000 : 1000;
      assert.equal((await link.status()).status,outcome==='expired' ? 'expired':'failed');
    }
    assert.equal(runtime.accounts.length,0);
    link.close();
  }
});
