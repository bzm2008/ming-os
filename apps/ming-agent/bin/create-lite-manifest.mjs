#!/usr/bin/env node
import {createHash} from 'node:crypto';
import {createReadStream} from 'node:fs';
import {open, readFile, stat, writeFile} from 'node:fs/promises';
import {resolve} from 'node:path';
import {pathToFileURL} from 'node:url';
import {releaseAsset, signReleaseManifest} from '../lib/release-manifest.mjs';

/** Sign the exact inspected runtime, with a caller-supplied HTTPS distribution URL. */
export async function createLiteManifest(report, archivePath, url, privateKey, sources) {
  if (report?.schema !== 1 || report.id !== 'ming-os-lite' || report.base !== 'debian-13' ||
      !/^\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?$/u.test(report.version || '')) {
    throw new Error('Invalid Ming OS Lite build report.');
  }
  const platform = report.platforms?.['arm64-v8a'];
  const asset = releaseAsset({...platform, url});
  if (!asset || asset.size > 2 * 1024 ** 3 || !Number.isSafeInteger(platform.unpackedSize) ||
      platform.unpackedSize < 1 || platform.unpackedSize > 8 * 1024 ** 3) {
    throw new Error('Invalid Ming OS Lite runtime asset.');
  }
  const info = await stat(archivePath);
  if (!info.isFile() || info.size !== asset.size) throw new Error('Runtime archive size does not match build report.');
  const digest = createHash('sha256');
  for await (const bytes of createReadStream(archivePath)) digest.update(bytes);
  if (digest.digest('hex') !== asset.sha256) throw new Error('Runtime archive SHA-256 does not match build report.');
  const sourceAsset = sources && releaseAsset(sources);
  if (sources && !sourceAsset) throw new Error('Invalid Ming OS Lite source asset.');
  return signReleaseManifest({schema: 1, id: 'ming-os-lite', base: 'debian-13', version: report.version,
    ...(sourceAsset ? {sources: sourceAsset} : {}),
    platforms: {'arm64-v8a': {url: asset.url, size: asset.size, unpackedSize: platform.unpackedSize,
      sha256: asset.sha256}}}, privateKey);
}

async function run() {
  const [reportPath, archivePath, url, outputPath, sourceSpecPath] = process.argv.slice(2);
  const keyPath = process.env.MING_TEA_RELEASE_SIGNING_KEY_FILE;
  if (!reportPath || !archivePath || !url || !outputPath || !keyPath) {
    throw new Error('Usage: MING_TEA_RELEASE_SIGNING_KEY_FILE=/private/key.pem create-lite-manifest.mjs report.json runtime.zip https://host/runtime.zip latest.json');
  }
  const key = await open(keyPath, 'r');
  try {
    const info = await key.stat();
    if (!info.isFile() || (process.platform !== 'win32' && info.mode & 0o077)) {
      throw new Error('Release signing key must be a private regular file.');
    }
    const manifest = await createLiteManifest(JSON.parse(await readFile(reportPath, 'utf8')),
      archivePath, url, await key.readFile(), sourceSpecPath && JSON.parse(await readFile(sourceSpecPath, 'utf8')));
    await writeFile(outputPath, `${JSON.stringify(manifest, null, 2)}\n`, {flag: 'wx'});
  } finally { await key.close(); }
}

if (process.argv[1] && import.meta.url === pathToFileURL(resolve(process.argv[1])).href) await run();
