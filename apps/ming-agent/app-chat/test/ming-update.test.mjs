import assert from 'node:assert/strict';
import { createHash, generateKeyPairSync } from 'node:crypto';
import { mkdtemp, readFile, readdir, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import test from 'node:test';
import { checkMingUpdate, compareVersions, downloadMingUpdate, targetKey, manifestUrlFromEnv, DEFAULT_MANIFEST_URL } from '../ming-update.mjs';
import { signReleaseManifest } from '../../lib/release-manifest.mjs';

const keys = generateKeyPairSync('ed25519', {privateKeyEncoding: {type: 'pkcs8', format: 'pem'},
  publicKeyEncoding: {type: 'spki', format: 'pem'}});
const env = {MING_TEA_UPDATE_MANIFEST_URL: DEFAULT_MANIFEST_URL,
  MING_TEA_UPDATE_PUBLIC_KEY: keys.publicKey};
const sha256 = 'a'.repeat(64);

test('download returns only verified packages and removes a corrupt or oversized download', async t => {
  const directory = await mkdtemp(join(tmpdir(), 'ming-update-test-'));
  t.after(() => rm(directory, {recursive: true, force: true}));
  const bytes = Buffer.from('signed package fixture');
  const update = {status: 'update_available', target: 'darwin-aarch64', url: 'https://sca-hub.cn/download/fixture.dmg',
    size: bytes.length, sha256: createHash('sha256').update(bytes).digest('hex')};
  const before = await readdir(directory);
  for (const bad of [Buffer.alloc(bytes.length), Buffer.alloc(bytes.length + 1), Buffer.alloc(bytes.length - 1)]) {
    await assert.rejects(downloadMingUpdate(update, directory, {fetchImpl: async () => new Response(bad)}), /清单/u);
    assert.deepEqual(await readdir(directory), before);
  }
  const file = await downloadMingUpdate(update, directory, {fetchImpl: async (_url, options) => {
    assert.equal(options.redirect, 'error');
    return new Response(bytes);
  }});
  assert.deepEqual(await readFile(file), bytes);
});
const manifest = signReleaseManifest({
  version: '1.2.0',
  notes: '修复会话恢复',
  pub_date: '2026-11-28T00:00:00.000Z',
  platforms: {
    'darwin-aarch64': {url: 'https://sca-hub.cn/downloads/ming-tea/ming-tea.dmg', size: 42, sha256},
  },
}, keys.privateKey);

test('版本比较与平台映射稳定', () => {
  assert.equal(compareVersions('1.2.0', '1.1.9'), 1);
  assert.equal(compareVersions('v1.2.0', '1.2.0'), 0);
  assert.equal(targetKey('darwin', 'arm64'), 'darwin-aarch64');
});

test('默认检查清单来自 Scallion 更新服务器，允许显式覆盖', () => {
  assert.equal(manifestUrlFromEnv({}), DEFAULT_MANIFEST_URL);
  assert.match(DEFAULT_MANIFEST_URL, /^https:\/\/sca-hub\.cn\//u);
  assert.equal(manifestUrlFromEnv({MING_TEA_UPDATE_MANIFEST_URL: 'https://example.test/update'}), 'https://example.test/update');
});

test('生产服务器尚未发布清单时返回明确状态', async () => {
  const result = await checkMingUpdate({
    env,
    currentVersion: '1.0.0', platform: 'darwin', arch: 'arm64',
    fetchImpl: async () => ({
      ok: false,
      status: 404,
      async json() { return {error: {code: 'ming_tea_release_not_published', message: '生产服务器尚未发布更新清单。'}}; },
    }),
  });
  assert.equal(result.status, 'not_published');
  assert.equal(result.error, '生产服务器尚未发布更新清单。');
});

test('未配置可信公钥时不会下载或信任更新清单', async () => {
  assert.deepEqual(await checkMingUpdate({ env: {}, currentVersion: '1.0.0', platform: 'plan9',
    fetchImpl: async () => ({ok: true}) }), {
    status: 'invalid_config', currentVersion: '1.0.0', target: null, error: '未配置可信的铭荼发布公钥。',
  });
});

test('缺少公钥仍可识别服务器尚未发布清单', async () => {
  const result = await checkMingUpdate({env: {}, currentVersion: '1.0.0',
    fetchImpl: async () => ({ok: false, status: 404,
      json: async () => ({error: {code: 'ming_tea_release_not_published'}})})});
  assert.equal(result.status, 'not_published');
  assert.equal(result.url, undefined);
});

test('读取清单并返回当前平台更新地址', async () => {
  const result = await checkMingUpdate({
    env,
    currentVersion: '1.0.0', platform: 'darwin', arch: 'arm64',
    fetchImpl: async () => ({ ok: true, async json() { return manifest; } }),
  });
  assert.equal(result.status, 'update_available');
  assert.equal(result.latestVersion, '1.2.0');
  assert.equal(result.target, 'darwin-aarch64');
  assert.equal(result.url, manifest.platforms['darwin-aarch64'].url);
  assert.equal(result.sha256, sha256);
});

test('清单没有当前平台时不伪造下载地址', async () => {
  const result = await checkMingUpdate({
    env,
    currentVersion: '1.0.0', platform: 'linux', arch: 'x64',
    fetchImpl: async () => ({ ok: true, async json() { return manifest; } }),
  });
  assert.equal(result.status, 'unsupported_target');
  assert.equal(result.url, undefined);
});

test('客户端拒绝被替换的安装地址和散列', async () => {
  const tampered = {...manifest, platforms: {'darwin-aarch64': {
    ...manifest.platforms['darwin-aarch64'], sha256: 'b'.repeat(64),
  }}};
  const result = await checkMingUpdate({env, currentVersion: '1.0.0', platform: 'darwin', arch: 'arm64',
    fetchImpl: async () => ({ok: true, json: async () => tampered})});
  assert.equal(result.status, 'invalid_manifest');
  assert.equal(result.url, undefined);
});
