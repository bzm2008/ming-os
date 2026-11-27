import { previewProtocolVersion } from './preview-protocol.mjs';

function installPreviewClient(version) {
  const parentWindow = window.parent;
  const pending = new Map();
  let frameSecret;
  let nextId = 0;

  function receiveReply({ data }) {
    if (data?.type !== 'ming:response' || data.version !== version || data.frameSecret !== frameSecret) return;
    const request = pending.get(data.id);
    if (!request) return;
    if (typeof data.error === 'string') request.finish(new Error(data.error));
    else request.finish(null, data.result);
  }

  function init(event) {
    const { data, ports } = event;
    if (event.source !== parentWindow || data?.type !== 'ming:init' || data.version !== version ||
        typeof data.frameSecret !== 'string' || !data.frameSecret || !ports?.[0]) return;
    frameSecret = data.frameSecret;
    ports[0].onmessage = receiveReply;
    window.removeEventListener('message', init);
    for (const request of pending.values()) request.send();
  }

  function request(method, params) {
    if (nextId === Number.MAX_SAFE_INTEGER) return Promise.reject(new Error('Ming preview request IDs exhausted.'));
    return new Promise((resolve, reject) => {
      const id = (++nextId).toString(36);
      function finish(error, result) {
        pending.delete(id);
        clearTimeout(timer);
        if (error) reject(error);
        else resolve(result);
      }
      function send() {
        try {
          parentWindow.postMessage({ type: 'ming:request', version, frameSecret, id, method, params }, '*');
        } catch (error) {
          finish(error);
        }
      }
      const timer = setTimeout(() => finish(new Error('Ming preview host request timed out.')), 15_000);
      pending.set(id, { finish, send });
      if (frameSecret) send();
    });
  }

  window.addEventListener('message', init);
  const storage = Object.freeze({
    async get() {
      return JSON.parse(await request('storage.get'));
    },
    async set(value) {
      return request('storage.set', JSON.stringify(value));
    },
  });
  window.mingHost = Object.freeze({ request, info: () => request('host.info'), storage });
}

const shim = `<script data-ming-preview-shim>(${installPreviewClient.toString()})(${previewProtocolVersion});</script>`;
const leadingTrivia = /^(?:[\t\n\f\r ]+|<!--[\s\S]*?-->)*/;
const startHtml = /^<html(?=[\t\n\f\r />])(?:[^<>"']|"[^"]*"|'[^']*')*>/i;
const startHead = /^<head(?=[\t\n\f\r />])(?:[^<>"']|"[^"]*"|'[^']*')*>/i;

export function injectPreviewShim(html) {
  const start = html.charCodeAt(0) === 0xFEFF ? 1 : 0;
  const skipTrivia = (offset) => offset + html.slice(offset).match(leadingTrivia)[0].length;
  const prologue = skipTrivia(start);
  const doctype = html.slice(prologue).match(/^<!doctype[\t\n\f\r ][^>]*>/i);
  const doctypeEnd = doctype ? prologue + doctype[0].length : start;
  const htmlStart = skipTrivia(doctypeEnd);
  const htmlTag = html.slice(htmlStart).match(startHtml);
  const headStart = htmlTag ? skipTrivia(htmlStart + htmlTag[0].length) : htmlStart;
  const head = html.slice(headStart).match(startHead);
  const lineBreak = doctype && html.slice(doctypeEnd).match(/^[\t ]*(?:\r\n|\r|\n)/);
  const offset = head ? headStart + head[0].length : doctypeEnd + (lineBreak?.[0].length ?? 0);
  if (html.startsWith(shim, offset)) return html;
  const separator = !head && doctype && !lineBreak ? '\n' : '';
  return html.slice(0, offset) + separator + shim + html.slice(offset);
}
