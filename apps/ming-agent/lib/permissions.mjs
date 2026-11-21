import { execFile } from 'node:child_process';
import { createHash } from 'node:crypto';
import { isDeepStrictEqual, promisify } from 'node:util';

const execute = promisify(execFile);
const sentinel = 'os.ming.Sentinel1';
const operations = new Set(['bash', 'write', 'edit', 'write_file', 'delete_file', 'open_file', 'create_app', 'delete_app', 'edit_app', 'preview_app']);

export async function requestPermission(operation, input, cwd, signal, run = execute) {
  try {
    let review = JSON.stringify(input);
    if (review.length > 1800 && operation !== 'bash') {
      review = JSON.stringify({ app_id: input.app_id, path: input.path, bytes: Buffer.byteLength(review),
        sha256: createHash('sha256').update(review).digest('hex') });
    }
    if (JSON.stringify({ args: review, cwd }).length > 2700) return false;
    const args = ['--user', '--json=short', '--timeout=120s', 'call', sentinel, '/os/ming/Sentinel1', sentinel,
      'RequestPermission', 'sa{sv}', operation, '2', 'args', 's', review, 'cwd', 's', cwd];
    const env = { ...process.env };
    delete env.SILICONFLOW_API_KEY;
    delete env.MING_AGENT_MOBILE_TOKEN;
    const { stdout } = await run('/usr/bin/busctl', args, { timeout: 122_000, maxBuffer: 65_536, signal, env });
    const reply = JSON.parse(stdout);
    const [allowed, changes] = Array.isArray(reply.data) ? reply.data : [];
    return !signal?.aborted && reply.type === 'ba{sv}' && reply.data.length === 2 && allowed === true &&
      changes !== null && typeof changes === 'object' && !Array.isArray(changes) && Object.keys(changes).length === 0;
  } catch {
    return false;
  }
}

export function permissionGate(request = requestPermission) {
  const approvals = new Map();
  return {
    async before(event, ctx) {
      if (!operations.has(event.toolName)) return;
      approvals.delete(event.toolCallId);
      if (!await request(event.toolName, event.input, ctx.cwd, ctx.signal)) {
        return { block: true, reason: 'Sentinel did not approve this action.' };
      }
      approvals.set(event.toolCallId, [event.toolName, structuredClone(event.input)]);
    },
    require(toolCallId, operation, input, signal) {
      const approval = approvals.get(toolCallId);
      approvals.delete(toolCallId);
      if (signal?.aborted || !isDeepStrictEqual(approval, [operation, input])) throw new Error('Sentinel approval required.');
    },
    clear() { approvals.clear(); },
  };
}

