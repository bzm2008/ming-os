function decodeBase64Url(value) {
  const normalized = value.replaceAll('-', '+').replaceAll('_', '/');
  const padded = normalized.padEnd(Math.ceil(normalized.length / 4) * 4, '=');
  const binary = atob(padded);
  return Uint8Array.from(binary, character => character.charCodeAt(0));
}

function encodeUtf8(bytes) {
  return new TextDecoder().decode(bytes);
}

function equalBytes(left, right) {
  if (left.length !== right.length) return false;
  let difference = 0;
  for (let index = 0; index < left.length; index++) difference |= left[index] ^ right[index];
  return difference === 0;
}

export function conversationName(userId, session) {
  return `user:${userId}:session:${session}`;
}

export async function verifyImSessionToken(token, secret, nowSeconds = Math.floor(Date.now() / 1000), cryptoProvider = crypto) {
  if (typeof token !== 'string' || token.length > 4096 || !secret) return null;
  const parts = token.split('.');
  if (parts.length !== 3) return null;
  try {
    const header = JSON.parse(encodeUtf8(decodeBase64Url(parts[0])));
    const claims = JSON.parse(encodeUtf8(decodeBase64Url(parts[1])));
    if (header.alg !== 'HS256' || header.typ !== 'JWT' || claims.iss !== 'sca-hub' ||
    claims.aud !== 'ming-im-hub' || !['im:connect', 'im:relay'].includes(claims.scope) ||
        typeof claims.sub !== 'string' || !/^[A-Za-z0-9_-]{1,160}$/u.test(claims.sub) ||
        !Number.isSafeInteger(claims.exp) || claims.exp <= nowSeconds ||
        !Number.isSafeInteger(claims.iat) || claims.iat > nowSeconds + 30 ||
        claims.exp - claims.iat > 300 ||
        claims.host_id !== undefined && (claims.scope !== 'im:relay' || typeof claims.host_id !== 'string' ||
          !/^[A-Za-z0-9_-]{1,160}$/u.test(claims.host_id))) return null;
    const key = await cryptoProvider.subtle.importKey(
      'raw', new TextEncoder().encode(secret), {name: 'HMAC', hash: 'SHA-256'}, false, ['verify'],
    );
    const signature = decodeBase64Url(parts[2]);
    const valid = await cryptoProvider.subtle.verify(
      'HMAC', key, signature, new TextEncoder().encode(`${parts[0]}.${parts[1]}`),
    );
    return valid ? {userId: claims.sub, scope: claims.scope, expiresAt: claims.exp,
      ...(claims.host_id !== undefined && {hostId: claims.host_id})} : null;
  } catch {
    return null;
  }
}
