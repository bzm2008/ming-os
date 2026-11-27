export const previewProtocolVersion = 2;
export const maxPreviewDataBytes = 64 * 1024;

export function hostReply(request, frameSecret) {
  if (typeof frameSecret !== 'string' || !frameSecret || request?.frameSecret !== frameSecret ||
      request.version !== previewProtocolVersion || typeof request.id !== 'string' || !request.id || request.id.length > 64) {
    return null;
  }
  const reply = { type: 'ming:response', version: previewProtocolVersion, frameSecret, id: request.id };
  if (request.method === 'host.info') return { ...reply, result: { mode: 'preview', apiVersion: previewProtocolVersion } };
  return { ...reply, error: 'Unsupported method' };
}
