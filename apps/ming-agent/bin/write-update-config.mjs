#!/usr/bin/env node
import { createPublicKey } from 'node:crypto';
import { mkdir, readFile, writeFile } from 'node:fs/promises';
import { resolve, join } from 'node:path';
import { pathToFileURL } from 'node:url';

export const productionManifestUrl = 'https://sca-hub.cn/api/ming-tea/update';
export const giteeManifestUrl = 'https://gitee.com/bai-sca/ming-tea-updates/raw/main/latest.json';
export const githubPreviewManifestUrl = 'https://github.com/bzm2008/ming-os/releases/download/ming-tea-preview/latest.json';

function configuredUrls(env) {
  const raw = String(env.MING_TEA_UPDATE_URLS || '').trim();
  if (raw) {
    try {
      const parsed = JSON.parse(raw);
      if (Array.isArray(parsed)) return parsed.map(String).map(value => value.trim()).filter(Boolean);
    } catch {}
    return raw.split(',').map(value => value.trim()).filter(Boolean);
  }
  const legacy = String(env.MING_TEA_UPDATE_MANIFEST_URL || '').trim();
  return legacy ? [legacy] : [giteeManifestUrl, githubPreviewManifestUrl, productionManifestUrl];
}

export async function writeUpdateConfig(directory, env = process.env) {
  const urls = [...new Set(configuredUrls(env))].map(value => new URL(value));
  if (!urls.length || urls.some(url => url.protocol !== 'https:' || url.username || url.password || url.hash))
    throw new Error('Release update URLs must be credential-free HTTPS URLs.');
  const keyFile = env.MING_TEA_UPDATE_PUBLIC_KEY_FILE;
  if (!keyFile) throw new Error('MING_TEA_UPDATE_PUBLIC_KEY_FILE is required to package desktop updates.');
  const key = createPublicKey(await readFile(keyFile));
  if (key.asymmetricKeyType !== 'ed25519') throw new Error('Expected an Ed25519 release public key.');
  const publicKey = key.export({type: 'spki', format: 'pem'});
  await mkdir(directory, {recursive: true});
  await writeFile(join(directory, 'release-url'), urls[0].href + '\n');
  await writeFile(join(directory, 'release-urls.json'), JSON.stringify(urls.map(url => url.href)) + '\n');
  await writeFile(join(directory, 'release-public.pem'), publicKey);
}

if (process.argv[1] && import.meta.url === pathToFileURL(resolve(process.argv[1])).href) {
  if (process.argv.length !== 3) throw new Error('Usage: write-update-config.mjs APP_CHAT_DIRECTORY');
  await writeUpdateConfig(resolve(process.argv[2]));
}
