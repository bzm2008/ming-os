import { randomBytes, timingSafeEqual } from 'node:crypto';
import { once } from 'node:events';
import http from 'node:http';
import { Transform } from 'node:stream';
import { pipeline } from 'node:stream/promises';
import { brokerHttpRequest, connectBroker, ScaError } from './sca-account.mjs';

const MODEL_PATH = '/v1/chat/completions';
const MAX_REQUEST = 2 * 1024 * 1024;
const MAX_RESPONSE = 16 * 1024 * 1024;

function sendError(res, status, code, message) {
  res.writeHead(status, {
    'Content-Type': 'application/json; charset=utf-8', 'Cache-Control': 'no-store', Connection: 'close',
  });
  res.end(JSON.stringify({ error: { code, message } }));
}

async function readRequest(req) {
  if (Number(req.headers['content-length']) > MAX_REQUEST) return null;
  let size = 0;
  const chunks = [];
  for await (const chunk of req.iterator({ destroyOnReturn: false })) {
    size += chunk.length;
    if (size > MAX_REQUEST) return null;
    chunks.push(chunk);
  }
  return Buffer.concat(chunks);
}

export async function startScaProvider({ connect = connectBroker, revision } = {}) {
  if (revision !== undefined && !/^[a-f0-9]{64}$/u.test(revision)) throw new ScaError('conflict');
  const apiKey = randomBytes(32).toString('hex');
  const expected = Buffer.from('Bearer ' + apiKey);
  const sockets = new Set();
  const server = http.createServer({
    headersTimeout: 5000, requestTimeout: 8000, connectionsCheckingInterval: 1000,
    keepAliveTimeout: 1000, maxHeaderSize: 8192,
  }, async (req, res) => {
    if (req.method !== 'POST' || req.url !== MODEL_PATH) {
      sendError(res, 404, 'not_found', 'SCA 接口不存在。');
      return;
    }
    const auth = Buffer.from(req.headers.authorization ?? '');
    if (auth.length !== expected.length || !timingSafeEqual(auth, expected)) {
      sendError(res, 401, 'auth', '本地模型请求未获授权。');
      return;
    }
    const encoding = req.headers['content-encoding'];
    if (encoding && encoding.toLowerCase() !== 'identity') {
      sendError(res, 400, 'bad_request', '请求格式无效。');
      return;
    }
    const controller = new AbortController();
    res.once('close', () => controller.abort());
    const timeout = setTimeout(() => {
      controller.abort();
      if (res.headersSent) res.destroy();
      else if (!res.destroyed) sendError(res, 504, 'timeout', 'SCA 响应超时。');
    }, 135000);
    timeout.unref();
    let socket;
    try {
      const body = await readRequest(req);
      if (!body) {
        sendError(res, 413, 'too_large', '请求超出大小限制。');
        return;
      }
      socket = await connect(controller.signal);
      controller.signal.throwIfAborted();
      const reply = await brokerHttpRequest(socket, { method: 'POST', path: MODEL_PATH, body, signal: controller.signal, revision });
      const contentType = reply.headers['content-type'];
      if (!/^(application\/json|text\/event-stream)(;|$)/i.test(contentType ?? '')) throw new ScaError('server');
      const headers = { 'Content-Type': contentType, 'Cache-Control': 'no-store', Connection: 'close' };
      const requestId = reply.headers['x-request-id'];
      if (typeof requestId === 'string' && /^[a-z0-9_-]{1,128}$/i.test(requestId)) headers['X-Request-ID'] = requestId;
      res.writeHead(reply.statusCode, headers);
      res.flushHeaders();
      let bytes = 0;
      const limit = new Transform({
        transform(chunk, _encoding, callback) {
          bytes += chunk.length;
          if (bytes > MAX_RESPONSE) callback(new ScaError('server'));
          else callback(null, chunk);
        },
      });
      await pipeline(reply, limit, res, { signal: controller.signal });
    } catch {
      if (res.headersSent) res.destroy();
      else if (!res.destroyed) sendError(res, 503, 'broker_unavailable', 'SCA 本地服务暂不可用。');
    } finally {
      clearTimeout(timeout);
      socket?.destroy();
    }
  });
  server.maxConnections = 16;
  server.on('connection', socket => {
    sockets.add(socket);
    socket.once('close', () => sockets.delete(socket));
  });
  server.on('upgrade', (_req, socket) => socket.destroy());
  server.on('connect', (_req, socket) => socket.destroy());
  server.on('checkContinue', (_req, res) => sendError(res, 417, 'bad_request', '请求格式无效。'));
  server.listen(0, '127.0.0.1');
  await once(server, 'listening');

  let closing;
  return {
    baseUrl: `http://127.0.0.1:${server.address().port}/v1`,
    apiKey,
    close() {
      closing ??= new Promise(resolve => {
        server.close(() => resolve());
        for (const socket of sockets) socket.destroy();
      });
      return closing;
    },
  };
}
