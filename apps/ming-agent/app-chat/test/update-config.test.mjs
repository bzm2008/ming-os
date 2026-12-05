import test from 'node:test';
import assert from 'node:assert/strict';
import { generateKeyPairSync } from 'node:crypto';
import { mkdtemp, mkdir, readFile, writeFile, copyFile, rm } from 'node:fs/promises';
import { join } from 'node:path';
import { tmpdir } from 'node:os';
import { pathToFileURL } from 'node:url';
import { githubPreviewManifestUrl, giteeManifestUrl, productionManifestUrl, writeUpdateConfig } from '../../bin/write-update-config.mjs';
import { signReleaseManifest } from '../../lib/release-manifest.mjs';

test('packaged desktop updater reads the bundled server URL and verifies its bundled public key', async t => {
  assert.equal(giteeManifestUrl, 'https://gitee.com/bai-sca/ming-tea-updates/raw/main/latest.json');
  const root = await mkdtemp(join(tmpdir(), 'ming-update-config-'));
  t.after(() => rm(root, {recursive: true, force: true}));
  const app = join(root, 'app-chat');
  await mkdir(join(root, 'lib'));
  const keys = generateKeyPairSync('ed25519', {
    publicKeyEncoding: {type: 'spki', format: 'pem'},
    privateKeyEncoding: {type: 'pkcs8', format: 'pem'},
  });
  const keyFile = join(root, 'public.pem');
  await writeFile(keyFile, keys.publicKey);
  await writeUpdateConfig(app, {MING_TEA_UPDATE_PUBLIC_KEY_FILE: keyFile});
  assert.equal((await readFile(join(app, 'release-url'), 'utf8')).trim(), giteeManifestUrl);
  assert.deepEqual(JSON.parse(await readFile(join(app, 'release-urls.json'), 'utf8')), [giteeManifestUrl, githubPreviewManifestUrl, productionManifestUrl]);
  await copyFile(new URL('../ming-update.mjs', import.meta.url), join(app, 'ming-update.mjs'));
  await copyFile(new URL('../../lib/release-manifest.mjs', import.meta.url), join(root, 'lib', 'release-manifest.mjs'));
  const {checkMingUpdate} = await import(pathToFileURL(join(app, 'ming-update.mjs')));
  const manifest = signReleaseManifest({version: '1.2.0', platforms: {
    'darwin-aarch64': {url: 'https://sca-hub.cn/downloads/ming-tea/example.dmg', size: 12, sha256: 'a'.repeat(64)},
  }}, keys.privateKey);
  const result = await checkMingUpdate({env: {}, currentVersion: '1.0.0', platform: 'darwin', arch: 'arm64',
    fetchImpl: async url => {
      assert.equal(url.href, giteeManifestUrl);
      return {ok: true, json: async () => manifest};
    }});
  assert.equal(result.status, 'update_available');
  assert.equal(result.sha256, 'a'.repeat(64));
  await assert.rejects(writeUpdateConfig(app, {}), /MING_TEA_UPDATE_PUBLIC_KEY_FILE/u);
  assert.equal(await readFile(join(app, 'release-public.pem'), 'utf8'), keys.publicKey);
});

test('packaging without a trust key fails before writing any update configuration', async t => {
  const root = await mkdtemp(join(tmpdir(), 'ming-update-no-key-'));
  t.after(() => rm(root, {recursive: true, force: true}));
  const app = join(root, 'app-chat');
  await assert.rejects(writeUpdateConfig(app, {}), /MING_TEA_UPDATE_PUBLIC_KEY_FILE/u);
  await assert.rejects(readFile(join(app, 'release-urls.json')), {code: 'ENOENT'});
});

test('packaging rejects insecure update URLs and non-Ed25519 keys', async t => {
  const root = await mkdtemp(join(tmpdir(), 'ming-update-invalid-'));
  t.after(() => rm(root, {recursive: true, force: true}));
  await assert.rejects(writeUpdateConfig(join(root, 'app-chat'), {MING_TEA_UPDATE_MANIFEST_URL: 'http://example.test/latest.json'}));
  const keys = generateKeyPairSync('ec', {namedCurve: 'prime256v1', publicKeyEncoding: {type: 'spki', format: 'pem'}});
  const keyFile = join(root, 'public.pem');
  await writeFile(keyFile, keys.publicKey);
  await assert.rejects(writeUpdateConfig(join(root, 'app-chat'), {MING_TEA_UPDATE_PUBLIC_KEY_FILE: keyFile}), /Ed25519/u);
});

test('packaging accepts an explicit ordered mirror list', async t => {
  const root = await mkdtemp(join(tmpdir(), 'ming-update-config-list-'));
  t.after(() => rm(root, {recursive: true, force: true}));
  const app = join(root, 'app-chat');
  const keys = generateKeyPairSync('ed25519', {publicKeyEncoding: {type: 'spki', format: 'pem'}});
  const keyFile = join(root, 'public.pem');
  await writeFile(keyFile, keys.publicKey);
  await writeUpdateConfig(app, {MING_TEA_UPDATE_PUBLIC_KEY_FILE: keyFile,
    MING_TEA_UPDATE_URLS: JSON.stringify(['https://mirror.test/latest.json', 'https://sca.test/update'])});
  assert.deepEqual(JSON.parse(await readFile(join(app, 'release-urls.json'), 'utf8')), ['https://mirror.test/latest.json', 'https://sca.test/update']);
});
