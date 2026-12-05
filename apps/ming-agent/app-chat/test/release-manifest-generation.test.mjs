import assert from 'node:assert/strict';
import { generateKeyPairSync } from 'node:crypto';
import { mkdtemp, writeFile, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { execFile } from 'node:child_process';
import { promisify } from 'node:util';
import test from 'node:test';

const execFileAsync = promisify(execFile);

test('release manifest generation rejects a Windows ZIP that cannot perform an OTA install', async t => {
  const root = await mkdtemp(join(tmpdir(), 'ming-release-manifest-'));
  t.after(() => rm(root, {recursive: true, force: true}));
  const keys = generateKeyPairSync('ed25519', {privateKeyEncoding: {type: 'pkcs8', format: 'pem'},
    publicKeyEncoding: {type: 'spki', format: 'pem'}});
  const key = join(root, 'key.pem');
  const asset = join(root, 'Ming-Tea-windows.zip');
  const spec = join(root, 'spec.json');
  const output = join(root, 'latest.json');
  await writeFile(key, keys.privateKey, {mode: 0o600});
  await writeFile(asset, 'zip fixture');
  await writeFile(spec, JSON.stringify({version: '26.4.3', platforms: {
    'windows-x86_64': {file: asset, url: 'https://example.test/Ming-Tea-windows.zip'},
  }}));
  await assert.rejects(execFileAsync(process.execPath, ['apps/ming-agent/bin/create-release-manifest.mjs', spec, output], {
    cwd: new URL('../../../..', import.meta.url),
    env: {...process.env, MING_TEA_RELEASE_SIGNING_KEY_FILE: key},
  }), /Windows OTA 资产必须是 \.exe 或 \.msi/u);
});
