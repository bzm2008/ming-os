import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';
import { Miniflare, convertV4MiniflareOptions } from 'miniflare';

const require = createRequire(import.meta.url);
const {build} = require('esbuild');
const secret = 'isolated-workspace-fixture-secret';
export async function ticket(user, scope = 'im:connect', hostId) {
  const encode = value => Buffer.from(JSON.stringify(value)).toString('base64url');
  const now = Math.floor(Date.now() / 1000);
  const payload = encode({iss: 'sca-hub', aud: 'ming-im-hub', sub: user, scope, iat: now, exp: now + 300,
    ...(hostId && {host_id: hostId})});
  const input = `${encode({alg: 'HS256', typ: 'JWT'})}.${payload}`;
  const key = await crypto.subtle.importKey('raw', new TextEncoder().encode(secret), {name: 'HMAC', hash: 'SHA-256'}, false, ['sign']);
  return `${input}.${Buffer.from(await crypto.subtle.sign('HMAC', key, new TextEncoder().encode(input))).toString('base64url')}`;
}

export async function createWorkspace(t, {feedbackService} = {}) {
  const bundle = await build({entryPoints: [fileURLToPath(new URL('../src/index.mjs', import.meta.url))], bundle: true,
    format: 'esm', external: ['cloudflare:workers'], write: false});
  const mf = new Miniflare(convertV4MiniflareOptions({name: 'ming-test', modules: true, script: bundle.outputFiles[0].text, compatibilityDate: '2026-11-26',
    durableObjects: {CONV: {className: 'ConversationDO', useSQLite: true}, BINDING: {className: 'BindingDO', useSQLite: true}, WORKSPACE: {className: 'WorkspaceDO', useSQLite: true}},
    r2Buckets: ['FILES'],
    bindings: {IM_HUB_SIGNING_SECRET: secret, MOCK_BINDINGS: 'true', SCA_FEEDBACK_ENABLED: feedbackService ? 'true' : 'false'},
    ...(feedbackService && {outboundService: feedbackService})}));
  t.after(() => mf.dispose());
  return mf;
}
