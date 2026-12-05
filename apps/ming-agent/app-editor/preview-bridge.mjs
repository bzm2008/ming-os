import { hostReply, maxPreviewDataBytes, previewProtocolVersion } from './preview-protocol.mjs';

const frame = document.querySelector('#preview');
frame.addEventListener('load', () => {
  const frameWindow = frame.contentWindow;
  const frameSecret = crypto.randomUUID();
  const channel = new MessageChannel();
  let remaining = 20;
  let rejected = false;
  let closed = false;
  let storageRequests = 0;
  let storageWindow = 0;

  function close() {
    closed = true;
    window.removeEventListener('message', receive);
    frame.removeEventListener('load', close);
    channel.port1.close();
  }

  async function receive(event) {
    if (closed) return;
    const { data } = event;
    let reply = data?.frameSecret === frameSecret && event.source === frameWindow &&
      event.source === frame.contentWindow && event.origin === 'null' ? hostReply(data, frameSecret) : null;
    const storage = window.mingPreviewShell?.storage;
    if (reply && storage && ['storage.get', 'storage.set'].includes(data.method)) {
      const now = performance.now();
      if (now - storageWindow >= 1000) {
        storageWindow = now;
        storageRequests = 0;
      }
      if (storageRequests >= 20) {
        channel.port1.postMessage({ ...reply, error: 'Too many preview storage requests.' });
        return;
      }
      storageRequests += 1;
      try {
        if (data.method === 'storage.get' && data.params !== undefined) throw new Error('Unexpected preview storage parameters.');
        if (data.method === 'storage.set' && (typeof data.params !== 'string' ||
            data.params.length > maxPreviewDataBytes ||
            new TextEncoder().encode(data.params).length > maxPreviewDataBytes)) {
          throw new Error('App preview data must be JSON up to 64 KiB.');
        }
        const result = await storage(data.method, data.params);
        const { error, ...envelope } = reply;
        reply = { ...envelope, result };
      } catch (error) {
        reply = { ...reply, error: error.message };
      }
      if (!closed) channel.port1.postMessage(reply);
      return;
    }
    remaining -= 1;
    if (reply) channel.port1.postMessage(reply);
    else if (!rejected) {
      rejected = true;
      console.warn('Ming preview: rejected an unauthenticated or invalid v2 message.');
    }
    if (remaining === 0) {
      console.warn('Ming preview: message limit reached; channel closed.');
      close();
    }
  }

  window.addEventListener('message', receive);
  channel.port1.onmessage = receive;
  frame.addEventListener('load', close, { once: true });
  try {
    // The sandboxed frame has an opaque origin, so only '*' can deliver the init; replies use the dedicated port.
    frameWindow.postMessage({ type: 'ming:init', version: previewProtocolVersion, frameSecret }, '*', [channel.port2]);
    window.mingPreviewShell?.ready();
  } catch (error) {
    close();
    channel.port2.close();
    console.error('Ming preview: channel handoff failed.', error);
  }
}, { once: true });
frame.src = document.querySelector('#preview-url').textContent;
