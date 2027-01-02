import { modelPolicy } from '../../lib/model-policy.mjs';
const idPattern = /^[A-Za-z0-9_-]{1,160}$/u;

export function parseJson(raw) {
  if (typeof raw !== 'string' || raw.length > 64 * 1024) throw new Error('invalid_json');
  try { return JSON.parse(raw); } catch { throw new Error('invalid_json'); }
}

export function validId(value) {
  return typeof value === 'string' && idPattern.test(value);
}

export function validModelId(value) {
  return typeof value === 'string' && Boolean(value.trim()) && value.length <= 256 && !/[\x00-\x1f\x7f]/u.test(value);
}

export function validateHello(value) {
  if (!value || value.type !== 'hello' || typeof value.token !== 'string' || value.token.length > 2048 ||
      value.since_seq !== undefined && (!Number.isSafeInteger(value.since_seq) || value.since_seq < 0)) {
    throw new Error('invalid_hello');
  }
  return { token: value.token, sinceSeq: value.since_seq ?? 0 };
}

export function validateMessage(value) {
  if (!value || value.type !== 'msg' || !validId(value.client_msg_id) || value.kind !== 'text' ||
      typeof value.body !== 'string' || !value.body.trim() || value.body.length > 16_000 ||
      value.model_id !== undefined && !validModelId(value.model_id)) throw new Error('invalid_message');
  let policy;
  if (value.model_policy !== undefined) {
    try { policy = modelPolicy(value.model_policy, value.model_id); }
    catch { throw new Error('invalid_message'); }
    if (value.model_id !== undefined && policy.main.model !== value.model_id) throw new Error('invalid_message');
  }
  return { ...(policy && {policy}), clientMsgId: value.client_msg_id, kind: value.kind, body: value.body, ...(value.model_id !== undefined && {modelId: value.model_id}) };
}

export function validateRelayHello(value) {
  if (!value || value.type !== 'hello' || value.role !== 'relay' || typeof value.relay_id !== 'string' ||
      !idPattern.test(value.relay_id) || value.since_seq !== undefined &&
      (!Number.isSafeInteger(value.since_seq) || value.since_seq < 0)) throw new Error('invalid_hello');
  return {relayId: value.relay_id, sinceSeq: value.since_seq ?? 0};
}

export function envelopeError(code, message) {
  return JSON.stringify({ type: 'error', code, message });
}

export function constantTimeEqual(left, right) {
  if (typeof left !== 'string' || typeof right !== 'string') return false;
  const length = Math.max(left.length, right.length);
  let result = left.length ^ right.length;
  for (let index = 0; index < length; index++) result |= (left.charCodeAt(index) || 0) ^ (right.charCodeAt(index) || 0);
  return result === 0;
}

export function requestToken(request) {
  const header = request.headers.get('authorization') || '';
  if (header.startsWith('Bearer ')) return header.slice(7).trim();
  return new URL(request.url).searchParams.get('token') || '';
}
