import assert from 'node:assert/strict';
import { createHash, generateKeyPairSync } from 'node:crypto';
import { mkdtemp, readFile, readdir, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import test from 'node:test';
import { checkMingUpdate, compareVersions, downloadMingUpdate, installerArguments, linuxInstallerCommand, targetKey, manifestUrlFromEnv, manifestUrlsFromEnv, DEFAULT_MANIFEST_URL, DEFAULT_MIRROR_MANIFEST_URL, DEFAULT_GITHUB_PREVIEW_MANIFEST_URL } from '../ming-update.mjs';
import { signReleaseManifest } from '../../lib/release-manifest.mjs';

const keys = generateKeyPairSync('ed25519', {privateKeyEncoding: {type: 'pkcs8', format: 'pem'},
  publicKeyEncoding: {type: 'spki', format: 'pem'}});
const env = {MING_TEA_UPDATE_MANIFEST_URL: DEFAULT_MANIFEST_URL,
  MING_TEA_UPDATE_PUBLIC_KEY: keys.publicKey};
const sha256 = 'a'.repeat(64);

test('Windows installer handoff waits for the current Ming process before replacing files', () => {
  assert.deepEqual(installerArguments('windows-x86_64', 4321), ['/WAITPID=4321']);
  assert.deepEqual(installerArguments('darwin-aarch64', 4321), []);
});

test('Ming OS installs the verified local DEB through interactive polkit authorization', () => {
  assert.deepEqual(linuxInstallerCommand('linux-x86_64', '/tmp/ming update.deb'), {
    command: '/usr/bin/pkexec',
    args: ['/usr/bin/apt-get', 'install', '--yes', '--', '/tmp/ming update.deb'],
  });
  assert.equal(linuxInstallerCommand('darwin-aarch64', '/tmp/Ming Tea.pkg'), null);
});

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

test('GitHub preview download can fall back to the signed production asset URL after a mirror failure', async t => {
  const directory = await mkdtemp(join(tmpdir(), 'ming-update-github-fallback-'));
  t.after(() => rm(directory, {recursive: true, force: true}));
  const bytes = Buffer.from('verified preview package');
  const calls = [];
  const update = {status: 'update_available', target: 'darwin-aarch64',
    url: 'https://github.com/bzm2008/ming-os/releases/download/ming-tea-preview/Ming-Tea.dmg',
    downloadFallbackUrl: 'https://sca-hub.cn/downloads/ming-tea/Ming-Tea.dmg', size: bytes.length,
    sha256: createHash('sha256').update(bytes).digest('hex')};
  const file = await downloadMingUpdate(update, directory, {fetchImpl: async url => {
    calls.push(url);
    if (calls.length === 1) throw new TypeError('GitHub mirror unavailable');
    return new Response(bytes);
  }});
  assert.deepEqual(calls, [update.url, update.downloadFallbackUrl]);
  assert.deepEqual(await readFile(file), bytes);
});

test('GitHub preview follows one release asset redirect and still verifies the download', async t => {
  const directory = await mkdtemp(join(tmpdir(), 'ming-update-github-redirect-'));
  t.after(() => rm(directory, {recursive: true, force: true}));
  const bytes = Buffer.from('verified preview package');
  const url = 'https://github.com/bzm2008/ming-os/releases/download/ming-tea-preview/Ming-Tea.dmg';
  const redirectedUrl = 'https://release-assets.githubusercontent.com/assets/Ming-Tea.dmg';
  const update = {status: 'update_available', target: 'darwin-aarch64', url,
    size: bytes.length, sha256: createHash('sha256').update(bytes).digest('hex')};
  const calls = [];
  const file = await downloadMingUpdate(update, directory, {fetchImpl: async (requestUrl, options) => {
    calls.push([String(requestUrl), options.redirect]);
    return calls.length === 1 ? Response.redirect(redirectedUrl, 302) : new Response(bytes);
  }});
  assert.deepEqual(calls, [[url, 'manual'], [redirectedUrl, 'error']]);
  assert.deepEqual(await readFile(file), bytes);
  await assert.rejects(downloadMingUpdate(update, directory, {fetchImpl: async () =>
    Response.redirect('https://other.example/Ming-Tea.dmg', 302)}), /重定向地址无效/u);
});

test('Windows OTA accepts an installer executable and rejects a ZIP that only opens Explorer', async t => {
  const directory = await mkdtemp(join(tmpdir(), 'ming-update-windows-'));
  t.after(() => rm(directory, {recursive: true, force: true}));
  const bytes = Buffer.from('NSIS installer fixture');
  const installer = {status: 'update_available', target: 'windows-x86_64',
    url: 'https://sca-hub.cn/downloads/ming-tea/Ming-Tea-setup.exe', size: bytes.length,
    sha256: createHash('sha256').update(bytes).digest('hex')};
  const file = await downloadMingUpdate(installer, directory, {fetchImpl: async () => new Response(bytes)});
  assert.deepEqual(await readFile(file), bytes);
  await assert.rejects(downloadMingUpdate({...installer, url: installer.url.replace('.exe', '.zip')}, directory),
    /更新包格式不受支持/u);
});

test('Windows, macOS arm64 and Ming OS amd64 each accept only their installer format', async t => {
  const directory = await mkdtemp(join(tmpdir(), 'ming-update-three-platforms-'));
  t.after(() => rm(directory, {recursive: true, force: true}));
  const cases = [
    ['windows-x86_64', 'Ming-Tea-setup.exe'],
    ['darwin-aarch64', 'Ming-Tea.pkg'],
    ['linux-x86_64', 'ming-tea.deb'],
  ];
  for (const [target, name] of cases) {
    const bytes = Buffer.from(`verified-${target}`);
    const update = {status: 'update_available', target, url: `https://sca-hub.cn/downloads/ming-tea/${name}`,
      size: bytes.length, sha256: createHash('sha256').update(bytes).digest('hex')};
    const file = await downloadMingUpdate(update, directory, {fetchImpl: async () => new Response(bytes)});
    assert.deepEqual(await readFile(file), bytes);
  }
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
  assert.equal(compareVersions('1.3.0-preview.2', '1.2.9'), 1);
  assert.equal(compareVersions('1.2.0-preview', '1.2.0'), -1);
  assert.equal(targetKey('darwin', 'arm64'), 'darwin-aarch64');
});

test('Gitee and GitHub are compared by version while direct production is only the last fallback', async () => {
  const giteeManifest = signReleaseManifest({...manifest, version: '1.2.0'}, keys.privateKey);
  const githubManifest = signReleaseManifest({...manifest, version: '1.3.0-preview'}, keys.privateKey);
  const calls = [];
  const result = await checkMingUpdate({
    env: {MING_TEA_UPDATE_URLS: 'https://gitee.test/latest.json,https://github.com/bzm2008/ming-os/releases/download/ming-tea-preview/latest.json,https://sca.test/update', MING_TEA_UPDATE_PUBLIC_KEY: keys.publicKey},
    currentVersion: '1.1.0', platform: 'darwin', arch: 'arm64',
    fetchImpl: async url => {
      calls.push(url.href);
      if (url.hostname === 'gitee.test') return Response.json(giteeManifest);
      if (url.hostname === 'github.com') return Response.json(githubManifest);
      throw new Error('production is only queried after both mirrors fail');
    },
  });
  assert.equal(result.latestVersion, '1.3.0-preview');
  assert.equal(result.sourceUrl, 'https://github.com/bzm2008/ming-os/releases/download/ming-tea-preview/latest.json');
  assert.equal(result.url, 'https://github.com/bzm2008/ming-os/releases/download/ming-tea-preview/ming-tea.dmg');
  assert.equal(result.downloadFallbackUrl, manifest.platforms['darwin-aarch64'].url);
  assert.equal(calls.length, 2);
});

test('production is consulted after both Gitee and GitHub are unavailable', async () => {
  const calls = [];
  const result = await checkMingUpdate({
    env: {MING_TEA_UPDATE_URLS: 'https://gitee.test/latest.json,https://github.test/latest.json,https://sca.test/update', MING_TEA_UPDATE_PUBLIC_KEY: keys.publicKey},
    currentVersion: '1.0.0', platform: 'darwin', arch: 'arm64',
    fetchImpl: async url => {
      calls.push(url.hostname);
      if (url.hostname !== 'sca.test') throw new TypeError('mirror unavailable');
      return Response.json(manifest);
    },
  });
  assert.equal(result.sourceUrl, 'https://sca.test/update');
  assert.deepEqual(calls, ['gitee.test', 'github.test', 'sca.test']);
});

test('默认检查清单顺序为 Gitee、GitHub 预览和主站，允许显式覆盖', () => {
  assert.equal(manifestUrlFromEnv({}), DEFAULT_MIRROR_MANIFEST_URL);
  assert.deepEqual(manifestUrlsFromEnv({}), [DEFAULT_MIRROR_MANIFEST_URL, DEFAULT_GITHUB_PREVIEW_MANIFEST_URL, DEFAULT_MANIFEST_URL]);
  assert.match(DEFAULT_MANIFEST_URL, /^https:\/\/sca-hub\.cn\//u);
  assert.equal(manifestUrlFromEnv({MING_TEA_UPDATE_MANIFEST_URL: 'https://example.test/update'}), 'https://example.test/update');
  assert.deepEqual(manifestUrlsFromEnv({MING_TEA_UPDATE_URLS: 'https://a.test/latest.json, https://b.test/latest.json'}), ['https://a.test/latest.json', 'https://b.test/latest.json']);
});

test('Gitee 不可达时回退 GitHub 预览并标记实际来源', async () => {
  const calls = [];
  const result = await checkMingUpdate({
    env: {MING_TEA_UPDATE_URLS: 'https://gitee.test/latest.json,https://github.test/latest.json,https://sca.test/update', MING_TEA_UPDATE_PUBLIC_KEY: keys.publicKey},
    currentVersion: '1.0.0', platform: 'darwin', arch: 'arm64',
    fetchImpl: async url => {
      calls.push(url.href);
      if (calls.length === 1) throw new TypeError('network down');
      return {ok: true, json: async () => manifest};
    },
  });
  assert.equal(result.status, 'update_available');
  assert.equal(result.sourceUrl, 'https://github.test/latest.json');
  assert.equal(result.fallbackUsed, true);
  assert.deepEqual(calls, ['https://gitee.test/latest.json', 'https://github.test/latest.json']);
});

test('Gitee 签名无效时回退 GitHub 预览', async () => {
  let calls = 0;
  const result = await checkMingUpdate({
    env: {MING_TEA_UPDATE_URLS: 'https://gitee.test/latest.json,https://github.test/latest.json,https://sca.test/update', MING_TEA_UPDATE_PUBLIC_KEY: keys.publicKey},
    currentVersion: '1.0.0', platform: 'darwin', arch: 'arm64',
    fetchImpl: async () => ({ok: true, json: async () => calls++ === 0 ? {...manifest, manifest_signature: 'b'.repeat(86)} : manifest}),
  });
  assert.equal(result.status, 'update_available');
  assert.equal(result.sourceUrl, 'https://github.test/latest.json');
  assert.equal(result.fallbackUsed, true);
});

test('主源清单停在当前版本时仍可发现主站的新版本', async () => {
  const newer = signReleaseManifest({...manifest, version: '1.3.0'}, keys.privateKey);
  const result = await checkMingUpdate({
    env: {MING_TEA_UPDATE_PUBLIC_KEY: keys.publicKey}, currentVersion: '1.2.0', platform: 'darwin', arch: 'arm64',
    fetchImpl: async url => Response.json(url.href === DEFAULT_MIRROR_MANIFEST_URL ? manifest : newer),
  });
  assert.equal(result.status, 'update_available');
  assert.equal(result.latestVersion, '1.3.0');
  assert.equal(result.sourceUrl, DEFAULT_GITHUB_PREVIEW_MANIFEST_URL);
  assert.equal(result.fallbackUsed, true);
});

test('主站不可达时保留主源已验证的当前版本结果', async () => {
  const result = await checkMingUpdate({
    env: {MING_TEA_UPDATE_PUBLIC_KEY: keys.publicKey}, currentVersion: '1.2.0', platform: 'darwin', arch: 'arm64',
    fetchImpl: async url => url.href === DEFAULT_MIRROR_MANIFEST_URL ? Response.json(manifest) : new Response(null, {status: 503}),
  });
  assert.equal(result.status, 'up_to_date');
  assert.equal(result.sourceUrl, DEFAULT_MIRROR_MANIFEST_URL);
  assert.equal(result.fallbackUsed, false);
});

test('所有来源失败时返回聚合错误', async () => {
  const result = await checkMingUpdate({
    env: {MING_TEA_UPDATE_URLS: 'https://gitee.test/latest.json,https://sca.test/update', MING_TEA_UPDATE_PUBLIC_KEY: keys.publicKey},
    currentVersion: '1.0.0', platform: 'darwin', arch: 'arm64',
    fetchImpl: async () => ({ok: false, status: 503, json: async () => ({})}),
  });
  assert.equal(result.status, 'unavailable');
  assert.match(result.error, /gitee\.test/u);
  assert.match(result.error, /sca\.test/u);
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

test('Windows OTA 不把 ZIP 当作可执行安装更新', async () => {
  const windowsManifest = signReleaseManifest({
    version: '1.3.0',
    platforms: {'windows-x86_64': {url: 'https://sca-hub.cn/downloads/ming-tea/ming-tea.zip',
      size: 42, sha256}},
  }, keys.privateKey);
  const result = await checkMingUpdate({env, currentVersion: '1.2.0', platform: 'win32', arch: 'x64',
    fetchImpl: async () => Response.json(windowsManifest)});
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
