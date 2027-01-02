import { execFile } from 'node:child_process';
import { createHash } from 'node:crypto';
import { isDeepStrictEqual, promisify } from 'node:util';
import { appApprovalSummary } from './apps.mjs';

const execute = promisify(execFile);
const sentinel = 'os.ming.Sentinel1';
const operations = new Set(['bash', 'write', 'edit', 'write_file', 'delete_file', 'open_file', 'create_app', 'delete_app', 'edit_app', 'preview_app']);

const documentDialog = `on run argv
  set question to "允许铭荼在资源库中创建这份文档吗？" & return & return & (item 1 of argv)
  set decision to display dialog question with title "铭荼 · 生成文档" buttons {"拒绝", "允许本次"} default button 1 giving up after 120
  if gave up of decision then return "timeout"
  if button returned of decision is "允许本次" then return "allowed"
  return "denied"
end run`;

export async function permissionDecision(operation, input, cwd, signal, run = execute) {
  try {
    if (operation === 'document.create' && process.platform === 'darwin' && process.env.MING_AGENT_BUNDLED_ELECTRON) {
      if (!['pdf', 'docx', 'pptx', 'xlsx'].includes(input.kind) || typeof input.title !== 'string') return 'denied';
      const detail = `${input.kind.toUpperCase()} · ${input.title.replace(/[\p{Cc}\p{Cf}]/gu, ' ')}`;
      const {stdout} = await run('/usr/bin/osascript', ['-e', documentDialog, detail], {
        timeout: 122_000, signal, env: {PATH: '/usr/bin:/bin', LANG: 'en_US.UTF-8'},
      });
      if (signal?.aborted) return 'denied';
      const decision = stdout.trim();
      return decision === 'allowed' || decision === 'timeout' ? decision : 'denied';
    }
    let review = JSON.stringify(input);
    if (review.length > 1800 && operation !== 'bash') {
      review = JSON.stringify({ app_id: input.app_id, path: input.path, bytes: Buffer.byteLength(review),
        sha256: createHash('sha256').update(review).digest('hex') });
    }
    if (JSON.stringify({ args: review, cwd }).length > 2700) return 'denied';
    const args = ['--user', '--json=short', '--timeout=120s', 'call', sentinel, '/os/ming/Sentinel1', sentinel,
      'RequestPermission', 'sa{sv}', operation, '2', 'args', 's', review, 'cwd', 's', cwd];
    const env = { ...process.env };
    delete env.SILICONFLOW_API_KEY;
    delete env.MING_AGENT_MOBILE_TOKEN;
    delete env.MING_SCA_SESSION_KEY;
    const { stdout } = await run('/usr/bin/busctl', args, { timeout: 122_000, maxBuffer: 65_536, signal, env });
    const reply = JSON.parse(stdout);
    const [allowed, changes] = Array.isArray(reply.data) ? reply.data : [];
    if (signal?.aborted || reply.type !== 'ba{sv}' || reply.data?.length !== 2 ||
        changes === null || typeof changes !== 'object' || Array.isArray(changes)) return 'denied';
    if (allowed === false && (changes.status === 'timeout' || changes.status?.data === 'timeout' ||
        changes.reason === 'timeout' || changes.reason?.data === 'timeout')) return 'timeout';
    return allowed === true && Object.keys(changes).length === 0 ? 'allowed' : 'denied';
  } catch (error) {
    return !signal?.aborted && (error.killed || error.code === 'ETIMEDOUT' ||
      /timed out|timeout|no reply/i.test(error.stderr ?? '')) ? 'timeout' : 'denied';
  }
}

export async function requestPermission(operation, input, cwd, signal, run = execute) {
  return await permissionDecision(operation, input, cwd, signal, run) === 'allowed';
}

export function permissionGate(request = permissionDecision, report = () => {}) {
  const approvals = new Map();
  return {
    async before(event, ctx) {
      if (!operations.has(event.toolName)) return;
      approvals.delete(event.toolCallId);
      const { toolName, toolCallId } = event;
      const detail = appApprovalSummary(toolName, event.input);
      report({ toolName, toolCallId, status: 'waiting', detail });
      const result = await request(toolName, event.input, ctx.cwd, ctx.signal);
      const status = result === true || result === 'allowed' ? 'allowed' : result === 'timeout' ? 'timeout' : 'denied';
      report({ toolName, toolCallId, status, detail });
      if (status !== 'allowed') {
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

