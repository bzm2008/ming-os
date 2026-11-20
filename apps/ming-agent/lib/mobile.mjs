import { createServer } from 'node:net';
import { isAbsolute, join, relative, extname } from 'node:path';
import { realpath, stat } from 'node:fs/promises';
import { execFile } from 'node:child_process';
import { promisify } from 'node:util';
import { stateDirectory } from './state.mjs';
import { taskStatuses, TaskStore } from './tasks.mjs';
import { requestPermission } from './permissions.mjs';

const extensions = new Set(['.txt', '.md', '.pdf', '.png', '.jpg', '.jpeg']);
const devicePattern = /^[a-zA-Z0-9_-]{1,64}$/;
const exec = promisify(execFile);

async function documentPath(root, path) {
  if (typeof path !== 'string' || !extensions.has(extname(path).toLowerCase())) throw new Error('Unsupported document type.');
  const target = await realpath(isAbsolute(path) ? path : join(root, path)).catch(() => { throw new Error('Document unavailable.'); });
  const parts = relative(root, target).split('/');
  if (isAbsolute(relative(root, target)) || parts.some((part) => !part || part.startsWith('.')) ||
      !extensions.has(extname(target).toLowerCase()) || !(await stat(target)).isFile()) {
    throw new Error('Document is outside the shared directory or is not a regular supported file.');
  }
  return target;
}

export function mobileDispatch({ store, sharedDirectory, approve = requestPermission, open = exec }) {
  let opening = false;
  return async function dispatch(request, signal) {
    if (!request || typeof request.device_id !== 'string' || !devicePattern.test(request.device_id)) {
      throw new Error('Invalid device ID.');
    }
    if (request.type === 'query_tasks') {
      if (request.filter !== undefined && !taskStatuses.includes(request.filter)) throw new Error('Invalid task filter.');
      return { type: 'tasks', tasks: store.list(request.filter).map(({ job_id, status, created_at }) => ({ job_id, status, created_at })) };
    }
    if (request.type !== 'execute' || request.command !== 'open_file') throw new Error('Unsupported mobile command.');
    if (!sharedDirectory) throw new Error('No mobile document directory configured.');
    if (opening) throw new Error('A mobile file request is already pending.');
    opening = true;
    try {
      const root = await realpath(sharedDirectory).catch(() => { throw new Error('Shared document directory unavailable.'); });
      const target = await documentPath(root, request.args?.path);
      const args = { path: target, device_id: request.device_id };
      const { runId, jobId } = store.begin(`Open file: ${target}`, 'mobile');
      let failed = true;
      try {
        const activity = store.record(runId, 'open_file', args);
        try {
          if (signal?.aborted || !await approve('open_file', args, root, signal) || signal?.aborted) {
            throw new Error('Sentinel did not approve this action.');
          }
          if (target !== await documentPath(root, request.args.path)) throw new Error('The document changed during approval.');
          const env = { ...process.env };
          delete env.SILICONFLOW_API_KEY;
          delete env.MING_AGENT_MOBILE_TOKEN;
          await open('/usr/bin/xdg-open', [target], { signal, timeout: 10_000, env });
          store.result(activity, { opened: true });
          failed = false;
          return { type: 'execution_result', job_id: jobId, opened: true };
        } catch (error) {
          store.result(activity, { isError: true });
          throw new Error(error.message.startsWith('Sentinel') ? error.message : 'Could not open the approved document.');
        }
      } finally { store.finish(runId, failed); }
    } finally { opening = false; }
  };
}

export function startMobileServer(onError, socketPath = join(stateDirectory(), 'mobile.sock')) {
  const store = new TaskStore();
  const dispatch = mobileDispatch({ store, sharedDirectory: process.env.MING_AGENT_MOBILE_ROOT });
  const sockets = new Set();
  const inFlight = new Set();
  const server = createServer((socket) => {
    sockets.add(socket);
    const controller = new AbortController();
    let buffer = '';
    socket.setEncoding('utf8');
    socket.setTimeout(136_000, () => socket.destroy());
    socket.on('error', () => socket.destroy());
    socket.on('close', () => { sockets.delete(socket); controller.abort(); });
    socket.on('data', async (chunk) => {
      buffer += chunk;
      if (Buffer.byteLength(buffer) > 8192) { socket.destroy(); return; }
      if (!buffer.includes('\n')) return;
      socket.removeAllListeners('data');
      const pending = Promise.resolve().then(() => dispatch(JSON.parse(buffer), controller.signal));
      inFlight.add(pending);
      try {
        const response = await pending;
        socket.end(`${JSON.stringify(response)}\n`);
      } catch (error) {
        socket.end(`${JSON.stringify({ type: 'error', message: error.message })}\n`);
      } finally { inFlight.delete(pending); }
    });
  });
  server.maxConnections = 16;
  server.on('error', onError);
  server.listen(socketPath);
  return () => {
    for (const socket of sockets) socket.destroy();
    return new Promise((resolve) => server.close(async () => {
      await Promise.allSettled(inFlight);
      store.close();
      resolve();
    }));
  };
}
