import { createReadToolDefinition } from '@earendil-works/pi-coding-agent';
import type { ExtensionAPI } from '@earendil-works/pi-coding-agent';
import { realpath, stat } from 'node:fs/promises';
import { isAbsolute, relative, resolve, sep } from 'node:path';
import type { permissionGate } from '../../lib/permissions.mjs';

export default function (pi: ExtensionAPI, gate: ReturnType<typeof permissionGate>) {
  const cwd = process.cwd();
  pi.on('tool_call', gate.before);
  pi.on('agent_settled', gate.clear);

  const read = createReadToolDefinition(cwd);
  pi.registerTool({ ...read, async execute(id, input, signal, onUpdate, ctx) {
    const path = await realpath(resolve(cwd, input.path));
    const parts = relative(cwd, path);
    if (!parts || isAbsolute(parts) || parts.split(sep).some((part) => part.startsWith('.')) || !(await stat(path)).isFile()) {
      throw new Error('Read requires a non-hidden file inside the working directory.');
    }
    return read.execute(id, { ...input, path }, signal, onUpdate, ctx);
  } });

  pi.on('user_bash', () => ({ result: {
    output: 'Shell commands are disabled in Ming Agent.', exitCode: 126, cancelled: false, truncated: false,
  } }));
}
