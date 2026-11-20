import { hostReply } from './preview-protocol.mjs';

const frame = document.querySelector('#preview');
frame.addEventListener('load', () => {
  const channel = new MessageChannel();
  let remaining = 20;
  channel.port1.onmessage = ({ data }) => {
    if (--remaining < 0) { channel.port1.close(); return; }
    const reply = hostReply(data);
    if (reply) channel.port1.postMessage(reply);
  };
  frame.contentWindow.postMessage({ type: 'ming:init', version: 1 }, '*', [channel.port2]);
}, { once: true });
frame.src = document.querySelector('#preview-url').textContent;
