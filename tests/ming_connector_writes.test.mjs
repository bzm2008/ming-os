import assert from 'node:assert/strict';
import { DatabaseSync } from 'node:sqlite';
import { mkdtempSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import test from 'node:test';
import { createConnectorWrites, feishuCreateMethod, validateConnectorMethod } from '../apps/ming-agent/lib/connector-writes.mjs';
import { feishuReadMethod } from '../apps/ming-agent/lib/connector-feishu.mjs';

const methodId = 'feishu.doc.create';
const tokenPath = 'https://open.feishu.cn/open-apis/auth/v3/tenant_access_token/internal';
const createPath = 'https://open.feishu.cn/open-apis/docx/v1/documents';

function fixture(t, response, extra = {}) {
  const path = join(mkdtempSync(join(tmpdir(), 'connector-write-')), 'writes.db');
  const db = new DatabaseSync(path);
  t.after(() => db.close());
  db.exec(`
    CREATE TABLE connector_accounts(id TEXT PRIMARY KEY, label TEXT, enabled INTEGER, revision INTEGER, credentialRef TEXT);
    INSERT INTO connector_accounts VALUES('one','审批账号',1,1,'original');
    CREATE TABLE connector_grants(accountId TEXT, methodId TEXT);
    INSERT INTO connector_grants VALUES('one','feishu.doc.create');
  `);
  let at = 1_000_000;
  const request = async (url, options) => {
    assert.equal(options.redirect, 'error');
    if (url === tokenPath) return Response.json({ code: 0, tenant_access_token: 'synthetic-token' });
    assert.equal(url, createPath);
    assert.equal(options.headers.Authorization, 'Bearer synthetic-token');
    return response(options);
  };
  const open = (database = db) => createConnectorWrites({ db: database, now: () => at,
    account: id => database.prepare('SELECT * FROM connector_accounts WHERE id=?').get(id),
    fetch: request, resolveSecret: async () => ({ appId: 'cli_fixture', appSecret: 'synthetic-secret' }), ...extra });
  return { db, path, open, advance: ms => { at += ms; } };
}
const preview = (writes, title = '待确认文档') => writes.dispatch('connector.write.preview', {
  accountId: 'one', methodId, input: { title, folderToken: 'folder_token' },
});
const commit = (writes, previewId, payload = {}) => writes.dispatch('connector.write.commit', { previewId, confirmed: true, ...payload });

test('method declarations enforce scopes, confirmation, billing and rate limits', () => {
  assert.ok(validateConnectorMethod(feishuCreateMethod));
  assert.ok(validateConnectorMethod(feishuReadMethod));
  assert.ok(validateConnectorMethod({ ...feishuReadMethod, scopes: [] }));
  for (const broken of [{ requiresConfirm: false }, { scopes: [] }, { rateLimit: { max: 0, windowMs: 1 } }, { billing: '' }]) {
    assert.throws(() => validateConnectorMethod({ ...feishuCreateMethod, ...broken }));
  }
});

test('preview binds immutable input, confirms explicitly, and replay returns one documented success', async t => {
  let count = 0;
  const { db, open } = fixture(t, options => {
    count++;
    assert.deepEqual(JSON.parse(options.body), { title: '待确认文档', folder_token: 'folder_token' });
    return Response.json({ code: 0, data: { document: { document_id: 'created_doc', title: 'echoed-secret' } } });
  });
  const writes = open();
  const draft = await preview(writes);
  assert.equal(draft.status, 'pending');
  assert.equal(draft.input.title, '待确认文档');
  assert.equal(count, 0);
  await assert.rejects(() => commit(writes, draft.previewId, { confirmed: false }));
  await assert.rejects(() => commit(writes, draft.previewId, { input: { title: '改写' } }));
  const result = await commit(writes, draft.previewId);
  assert.equal(result.status, 'succeeded');
  assert.equal(result.documentId, 'created_doc');
  assert.deepEqual(await commit(open(), draft.previewId), result);
  assert.equal(count, 1);
  assert.equal(db.prepare('SELECT payload FROM connector_write_previews').get().payload, null);
  assert.equal(JSON.stringify(db.prepare('SELECT * FROM connector_write_audit').all()).includes('待确认文档'), false);
  assert.ok(!JSON.stringify(result).includes('echoed-secret'));
});

test('an account revision or grant change blocks pending operation and expiry or explicit revoke are terminal', async t => {
  const { db, open, advance } = fixture(t, () => assert.fail('no mutation should leave host'));
  const writes = open();
  const skipped = await preview(writes);
  db.exec('UPDATE connector_accounts SET revision=2');
  assert.equal((await commit(writes, skipped.previewId)).status, 'revoked');
  const denied = await preview(writes);
  db.exec('DELETE FROM connector_grants');
  assert.equal((await commit(writes, denied.previewId)).status, 'revoked');
  db.exec("INSERT INTO connector_grants VALUES('one','feishu.doc.create')");
  const old = await preview(writes);
  advance(1_000_000);
  assert.equal((await commit(writes, old.previewId)).status, 'expired');
  const revoked = await preview(writes);
  assert.equal((await writes.dispatch('connector.write.revoke', { previewId: revoked.previewId })).status, 'revoked');
  assert.equal((await commit(writes, revoked.previewId)).status, 'revoked');
});

test('SQLite claim is single across connections and a transport timeout remains unknown after restart', async t => {
  let count = 0;
  const pending = Promise.withResolvers();
  const started = Promise.withResolvers();
  const { path, open, advance } = fixture(t, async () => {
    count++;
    started.resolve();
    return pending.promise;
  });
  const secondary = new DatabaseSync(path);
  t.after(() => secondary.close());
  const first = open();
  const second = open(secondary);
  const draft = await preview(first);
  const attempt = commit(first, draft.previewId);
  await started.promise;
  assert.equal((await commit(second, draft.previewId)).status, 'in_progress');
  pending.reject(new DOMException('synthetic-secret', 'TimeoutError'));
  const unknown = await attempt;
  assert.equal(unknown.status, 'unknown');
  assert.ok(!JSON.stringify(unknown).includes('synthetic-secret'));
  advance(1_000_000);
  assert.equal((await commit(open(secondary), draft.previewId)).status, 'unknown');
  assert.equal(count, 1);
});

test('local revoke during authorization prevents the request from going out', async t => {
  const token = Promise.withResolvers();
  const started = Promise.withResolvers();
  let calls = 0;
  const { open } = fixture(t, () => assert.fail('remote write should not run'), {
    fetch: async url => {
      calls++;
      assert.equal(url, tokenPath);
      started.resolve();
      return token.promise;
    },
  });
  const writes = open();
  const draft = await preview(writes);
  const attempt = commit(writes, draft.previewId);
  await started.promise;
  const revoked = await writes.dispatch('connector.write.revoke', { previewId: draft.previewId });
  token.resolve(Response.json({ code: 0, tenant_access_token: 'synthetic-token' }));
  const final = await attempt;
  assert.equal(revoked.status, 'revoked');
  assert.equal(final.status, 'revoked');
  assert.equal(calls, 1);
});

test('account revision is checked again after authorization and before the remote create', async t => {
  const start = Promise.withResolvers();
  const token = Promise.withResolvers();
  const { db, open } = fixture(t, () => assert.fail('remote write should not run'), {
    fetch: async url => {
      assert.equal(url, tokenPath);
      start.resolve();
      return token.promise;
    },
  });
  const writes = open();
  const draft = await preview(writes);
  const attempt = commit(writes, draft.previewId);
  await start.promise;
  db.exec('UPDATE connector_accounts SET enabled=0, revision=revision+1');
  token.resolve(Response.json({ code: 0, tenant_access_token: 'synthetic-token' }));
  assert.equal((await attempt).status, 'revoked');
});

test('rate limit survives another runtime and a definitive provider rejection is audited', async t => {
  let writesSent = 0;
  const { db, open, advance } = fixture(t, () => {
    writesSent++;
    return new Response('sensitive body', { status: 403 });
  });
  for (let index = 0; index < feishuCreateMethod.rateLimit.max; index++) {
    const writes = open();
    const draft = await preview(writes, '新标题' + index);
    assert.equal((await commit(writes, draft.previewId)).reason, 'denied');
  }
  const writes = open();
  const draft = await preview(writes, '下一个标题');
  assert.equal((await commit(writes, draft.previewId)).reason, 'rate_limited');
  assert.equal(writesSent, feishuCreateMethod.rateLimit.max);
  advance(feishuCreateMethod.rateLimit.windowMs);
  const after = await preview(writes, '再次创建');
  assert.equal((await commit(writes, after.previewId)).reason, 'denied');
  const audit = db.prepare('SELECT state,reason FROM connector_write_audit WHERE previewId=? ORDER BY id').all(after.previewId);
  assert.deepEqual(audit.map(row => row.state), ['pending', 'in_progress', 'sent', 'failed']);
  assert.ok(!JSON.stringify(audit).includes('sensitive body'));
});
