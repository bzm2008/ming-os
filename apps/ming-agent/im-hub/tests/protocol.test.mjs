import test from 'node:test';
import assert from 'node:assert/strict';
import { constantTimeEqual, parseJson, validateHello, validateMessage } from '../src/protocol.mjs';
import { conversationName, verifyImSessionToken } from '../src/session-auth.mjs';

function base64Url(bytes) {
  return btoa(String.fromCharCode(...new Uint8Array(bytes)))
    .replaceAll('+', '-').replaceAll('/', '_').replaceAll('=', '');
}

async function sessionToken(claimOverrides = {}, secret = 'test-secret', now = 1_800_000_000) {
  const encode = value => base64Url(new TextEncoder().encode(JSON.stringify(value)));
  const header = encode({alg: 'HS256', typ: 'JWT'});
  const payload = encode({iss: 'sca-hub', aud: 'ming-im-hub', sub: 'user_42', scope: 'im:connect', iat: now, exp: now + 300, ...claimOverrides});
  const message = `${header}.${payload}`;
  const key = await crypto.subtle.importKey('raw', new TextEncoder().encode(secret), {name: 'HMAC', hash: 'SHA-256'}, false, ['sign']);
  const signature = base64Url(await crypto.subtle.sign('HMAC', key, new TextEncoder().encode(message)));
  return `${message}.${signature}`;
}

test('protocol validates hello and text messages', () => {
  assert.deepEqual(validateHello({type:'hello', token:'dev', since_seq:3}), {token:'dev', sinceSeq:3});
  assert.deepEqual(validateMessage({type:'msg', kind:'text', client_msg_id:'a_1', body:'你好'}), {clientMsgId:'a_1',kind:'text',body:'你好'});
  assert.throws(() => validateMessage({type:'msg', kind:'image', client_msg_id:'a', body:'x'}));
  assert.deepEqual(parseJson('{"type":"hello"}').type, 'hello');
});

test('token comparison is exact and length independent', () => {
  assert.equal(constantTimeEqual('secret', 'secret'), true);
  assert.equal(constantTimeEqual('secret', 'secret2'), false);
  assert.equal(constantTimeEqual('secret', 'Secret'), false);
});

test('SCA IM tickets require the expected claims, a valid signature, and a live short expiry', async () => {
  const valid = await sessionToken();
  assert.deepEqual(await verifyImSessionToken(valid, 'test-secret', 1_800_000_100), {userId: 'user_42', scope: 'im:connect', expiresAt: 1_800_000_300});
  assert.equal(await verifyImSessionToken(valid, 'wrong-secret', 1_800_000_100), null);
  assert.equal(await verifyImSessionToken(await sessionToken({exp: 1_800_000_000}), 'test-secret', 1_800_000_000), null);
  assert.equal(await verifyImSessionToken(await sessionToken({scope: 'admin'}), 'test-secret', 1_800_000_100), null);
  assert.equal(await verifyImSessionToken(await sessionToken({aud: 'another-service'}), 'test-secret', 1_800_000_100), null);
  assert.equal(await verifyImSessionToken(await sessionToken({exp: 1_800_000_500}), 'test-secret', 1_800_000_100), null);
});

test('conversation namespaces are stable per user and isolated across users', () => {
  assert.equal(conversationName('user_1', 'main'), conversationName('user_1', 'main'));
  assert.notEqual(conversationName('user_1', 'main'), conversationName('user_2', 'main'));
  assert.notEqual(conversationName('user_1', 'main'), conversationName('user_1', 'other'));
});

test('reject inconsistent model settings and invalid delegation budgets', () => {
  const message = {type: 'msg', kind: 'text', client_msg_id: 'model', body: 'test', model_id: 'auto'};
  for (const model_policy of [{main: {model: 'paid'}}, {child: {effort: 'max'}}, {grandchild: null}, {unknown: {}}]) {
    assert.throws(() => validateMessage({...message, model_policy}), /invalid_message/);
  }
});
