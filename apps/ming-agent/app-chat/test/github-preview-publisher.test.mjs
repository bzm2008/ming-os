import assert from 'node:assert/strict';
import {createHash, generateKeyPairSync} from 'node:crypto';
import {mkdtemp, rm, writeFile} from 'node:fs/promises';
import {tmpdir} from 'node:os';
import {join} from 'node:path';
import test from 'node:test';
import {signReleaseManifest} from '../../lib/release-manifest.mjs';
import {validatePreviewBundle} from '../../bin/publish-github-preview.mjs';

const targets = {
  'windows-x86_64': 'ming.exe',
  'darwin-aarch64': 'ming.dmg',
  'linux-x86_64': 'ming.deb',
  'android-aarch64': 'ming.apk',
};

test('publisher accepts only complete preview assets matching the signed manifest', async t => {
  const directory = await mkdtemp(join(tmpdir(), 'ming-github-preview-'));
  t.after(() => rm(directory, {recursive: true, force: true}));
  const keys = generateKeyPairSync('ed25519', {privateKeyEncoding: {type: 'pkcs8', format: 'pem'},
    publicKeyEncoding: {type: 'spki', format: 'pem'}});
  const platforms = {};
  for (const [target, name] of Object.entries(targets)) {
    const bytes = Buffer.from(`verified ${target}`);
    await writeFile(join(directory, name), bytes);
    platforms[target] = {url: `https://sca.example/downloads/${name}`, size: bytes.length,
      sha256: createHash('sha256').update(bytes).digest('hex')};
  }
  const manifest = signReleaseManifest({version: '26.4.3-preview', platforms}, keys.privateKey);
  const assets = await validatePreviewBundle(directory, manifest, keys.publicKey);
  assert.deepEqual(assets.map(asset => asset.name), Object.values(targets));

  await writeFile(join(directory, 'ming.exe'), 'tampered');
  await assert.rejects(validatePreviewBundle(directory, manifest, keys.publicKey), /与已签名清单不一致/u);
});

test('publisher rejects invalid signatures and stable release versions', async () => {
  const keys = generateKeyPairSync('ed25519', {publicKeyEncoding: {type: 'spki', format: 'pem'}});
  await assert.rejects(validatePreviewBundle(tmpdir(), {version: '26.4.3', platforms: {}}, keys.publicKey), /版本无效或签名验证失败/u);
});
