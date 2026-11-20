export function hostReply(request) {
  if (!request || request.version !== 1 || typeof request.id !== 'string' || request.id.length > 64) return null;
  const reply = { type: 'ming:response', version: 1, id: request.id };
  if (request.method === 'host.info') return { ...reply, result: { mode: 'preview', apiVersion: 1 } };
  return { ...reply, error: 'Unsupported method' };
}
