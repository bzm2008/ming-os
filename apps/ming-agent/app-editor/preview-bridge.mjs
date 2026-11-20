import { hostReply, previewProtocolVersion } from './preview-protocol.mjs';

const frame = document.querySelector('#preview');
frame.addEventListener('load', () => {
  const frameWindow = frame.contentWindow;
  const frameSecret = crypto.randomUUID();
  const channel = new MessageChannel();
  let remaining = 20;
  let rejected = false;
  let closed = false;

  function close() {
    closed = true;
    window.removeEventListener('message', receive);
    frame.removeEventListener('load', close);
    channel.port1.close();
  }

  function receive(event) {
    if (closed) return;
    remaining -= 1;
    const { data } = event;
    const reply = data?.frameSecret === frameSecret && event.source === frameWindow &&
      event.source === frame.contentWindow && event.origin === 'null' ? hostReply(data, frameSecret) : null;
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
  } catch (error) {
    close();
    channel.port2.close();
    console.error('Ming preview: channel handoff failed.', error);
  }
}, { once: true });
frame.src = document.querySelector('#preview-url').textContent;
