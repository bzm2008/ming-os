import { createPrivateKey, createPublicKey, sign, verify } from 'node:crypto';

function canonicalJson(value) {
  if (Array.isArray(value)) return '[' + value.map(canonicalJson).join(',') + ']';
  if (value !== null && typeof value === 'object') {
    return '{' + Object.keys(value).sort().map(key => JSON.stringify(key) + ':' + canonicalJson(value[key])).join(',') + '}';
  }
  return JSON.stringify(value);
}

export function releaseAsset(value) {
  if (typeof value?.url !== 'string' || !/^[a-f0-9]{64}$/u.test(value.sha256 || '') ||
      !Number.isSafeInteger(value.size) || value.size < 1) return null;
  try {
    const url = new URL(value.url);
    if (url.protocol !== 'https:' || url.username || url.password || url.hash) return null;
    return {...value, url: url.href};
  } catch {
    return null;
  }
}

function manifestBytes({manifest_signature: _signature, ...body}) {
  return Buffer.from(canonicalJson(body));
}

export function signReleaseManifest(manifest, privateKey) {
  const key = createPrivateKey(privateKey);
  if (key.asymmetricKeyType !== 'ed25519') throw new Error('Expected an Ed25519 release signing key.');
  return {...manifest, manifest_signature: sign(null, manifestBytes(manifest), key).toString('base64url')};
}

export function verifyReleaseManifest(manifest, publicKey) {
  if (!/^[A-Za-z0-9_-]{86}$/u.test(manifest?.manifest_signature || '')) return false;
  try {
    const key = createPublicKey(publicKey);
    return key.asymmetricKeyType === 'ed25519' && verify(null, manifestBytes(manifest), key,
      Buffer.from(manifest.manifest_signature, 'base64url'));
  } catch {
    return false;
  }
}
