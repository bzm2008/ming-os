#!/usr/bin/env node
import { createHash } from 'node:crypto';
import { createReadStream } from 'node:fs';
import { open, readFile, stat, writeFile } from 'node:fs/promises';
import { releaseAsset, signReleaseManifest } from '../lib/release-manifest.mjs';

const [specPath, outputPath] = process.argv.slice(2);
if (!specPath || !outputPath || !process.env.MING_TEA_RELEASE_SIGNING_KEY_FILE) {
  throw new Error('Usage: MING_TEA_RELEASE_SIGNING_KEY_FILE=/private/key.pem create-release-manifest.mjs spec.json latest.json');
}
const spec = JSON.parse(await readFile(specPath, 'utf8'));
if (!/^\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?$/u.test(spec.version || '') ||
    !spec.platforms || !Object.keys(spec.platforms).length) throw new Error('Specify a version and at least one release asset.');

const platforms = {};
for (const [target, entry] of Object.entries(spec.platforms)) {
  if (!['windows-x86_64', 'darwin-aarch64', 'linux-x86_64', 'android-aarch64'].includes(target)) {
    throw new Error(`Unsupported release target: ${target}`);
  }
  const asset = await stat(entry.file);
  if (!asset.isFile()) throw new Error(`Expected a file for ${target}.`);
  const extension = new URL(entry.url).pathname.toLowerCase().match(/\.[a-z0-9]+$/u)?.[0] || '';
  const allowedExtensions = {
    'windows-x86_64': ['.exe', '.msi'],
    'darwin-aarch64': ['.dmg', '.pkg'],
    'linux-x86_64': ['.deb'],
    'android-aarch64': ['.apk'],
  }[target];
  if (!allowedExtensions.includes(extension)) {
    throw new Error(`${target === 'windows-x86_64' ? 'Windows OTA 资产必须是 .exe 或 .msi' : `${target} 资产格式不受支持`}: ${entry.url}`);
  }
  const digest = createHash('sha256');
  for await (const chunk of createReadStream(entry.file)) digest.update(chunk);
  const validated = releaseAsset({url: entry.url, size: asset.size, sha256: digest.digest('hex')});
  if (!validated) throw new Error(`Invalid release asset for ${target}.`);
  platforms[target] = validated;
}

const key = await open(process.env.MING_TEA_RELEASE_SIGNING_KEY_FILE, 'r');
try {
  const info = await key.stat();
  if (!info.isFile() || (process.platform !== 'win32' && info.mode & 0o077)) {
    throw new Error('Release signing key must be a private regular file.');
  }
  const manifest = signReleaseManifest({version: spec.version, pub_date: new Date().toISOString(),
    notes: typeof spec.notes === 'string' ? spec.notes : '', platforms}, await key.readFile());
  await writeFile(outputPath, JSON.stringify(manifest, null, 2) + '\n', {flag: 'wx'});
} finally {
  await key.close();
}
