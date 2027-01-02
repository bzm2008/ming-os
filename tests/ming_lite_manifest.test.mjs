import {test} from 'node:test';
import assert from 'node:assert/strict';
import {createHash, generateKeyPairSync} from 'node:crypto';
import {mkdtemp, writeFile, rm} from 'node:fs/promises';
import {join} from 'node:path';
import {tmpdir} from 'node:os';
import {createLiteManifest} from '../apps/ming-agent/bin/create-lite-manifest.mjs';
import {verifyReleaseManifest} from '../apps/ming-agent/lib/release-manifest.mjs';

test('Lite manifest binds a verified archive to its HTTPS URL and refuses changed artifacts', async () => {
  const directory = await mkdtemp(join(tmpdir(), 'ming-lite-sign-'));
  try {
    const archive = join(directory, 'runtime.zip');
    const bytes = Buffer.from('isolated signing fixture');
    await writeFile(archive, bytes);
    const keys = generateKeyPairSync('ed25519', {privateKeyEncoding: {format: 'pem', type: 'pkcs8'},
      publicKeyEncoding: {format: 'pem', type: 'spki'}});
    const report = {schema: 1, id: 'ming-os-lite', base: 'debian-13', version: '0.1.0-preview',
      platforms: {'arm64-v8a': {size: bytes.length, unpackedSize: 4096,
        sha256: createHash('sha256').update(bytes).digest('hex')}}};
    const url = 'https://example.invalid/runtime.zip';
    const manifest = await createLiteManifest(report, archive, url, keys.privateKey);
    assert.equal(verifyReleaseManifest(manifest, keys.publicKey), true);
    assert.equal(manifest.platforms['arm64-v8a'].url, url);
    const sources = {url: 'https://example.invalid/sources.tar.gz', size: 123, sha256: 'a'.repeat(64)};
    const withSources = await createLiteManifest(report, archive, url, keys.privateKey, sources);
    assert.deepEqual(withSources.sources, sources);
    assert.equal(verifyReleaseManifest(withSources, keys.publicKey), true);
    withSources.sources.sha256 = 'b'.repeat(64);
    assert.equal(verifyReleaseManifest(withSources, keys.publicKey), false);
    await assert.rejects(createLiteManifest(report, archive, url, keys.privateKey,
      {...sources, url: 'http://example.invalid/sources'}), /source asset/);
    for (const invalid of ['http://example.invalid/runtime.zip', 'https://user:secret@example.invalid/x']) {
      await assert.rejects(createLiteManifest(report, archive, invalid, keys.privateKey), /asset/);
    }
    await writeFile(archive, Buffer.alloc(bytes.length));
    await assert.rejects(createLiteManifest(report, archive, url, keys.privateKey), /SHA-256/);
    await writeFile(archive, 'short');
    await assert.rejects(createLiteManifest(report, archive, url, keys.privateKey), /size/);
  } finally { await rm(directory, {recursive: true, force: true}); }
});
