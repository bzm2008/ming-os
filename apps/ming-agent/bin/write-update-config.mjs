#!/usr/bin/env node
import { createPublicKey } from 'node:crypto';
import { mkdir, readFile, rm, writeFile } from 'node:fs/promises';
import { resolve, join } from 'node:path';
import { pathToFileURL } from 'node:url';

export const productionManifestUrl = 'https://sca-hub.cn/api/ming-tea/update';

export async function writeUpdateConfig(directory, env = process.env) {
  const url = new URL(env.MING_TEA_UPDATE_MANIFEST_URL || productionManifestUrl);
  if (url.protocol !== 'https:' || url.username || url.password || url.hash) {
    throw new Error('Release update URL must be a credential-free HTTPS URL.');
  }
  let publicKey = '';
  if (env.MING_TEA_UPDATE_PUBLIC_KEY_FILE) {
    const key = createPublicKey(await readFile(env.MING_TEA_UPDATE_PUBLIC_KEY_FILE));
    if (key.asymmetricKeyType !== 'ed25519') throw new Error('Expected an Ed25519 release public key.');
    publicKey = key.export({type: 'spki', format: 'pem'});
  }
  await mkdir(directory, {recursive: true});
  await writeFile(join(directory, 'release-url'), url.href + '\n');
  const keyPath = join(directory, 'release-public.pem');
  if (publicKey) await writeFile(keyPath, publicKey);
  else await rm(keyPath, {force: true});
}

if (process.argv[1] && import.meta.url === pathToFileURL(resolve(process.argv[1])).href) {
  if (process.argv.length !== 3) throw new Error('Usage: write-update-config.mjs APP_CHAT_DIRECTORY');
  await writeUpdateConfig(resolve(process.argv[2]));
}
