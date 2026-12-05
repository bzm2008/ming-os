import { createReadToolDefinition } from '@earendil-works/pi-coding-agent';
import type { ExtensionAPI } from '@earendil-works/pi-coding-agent';
import { realpathSync } from 'node:fs';
import { realpath, stat } from 'node:fs/promises';
import { isAbsolute, relative, resolve, sep } from 'node:path';
import type { permissionGate } from '../../lib/permissions.mjs';

export function restrictedRead(cwd: string) {
  const root = realpathSync(cwd);
  const read = createReadToolDefinition(root);
  const execute: typeof read.execute = async (id, input, signal, onUpdate, ctx) => {
    const path = await realpath(resolve(root, input.path));
    const parts = relative(root, path);
    if (!parts || isAbsolute(parts) || parts.split(sep).some((part) => part.startsWith('.')) || !(await stat(path)).isFile()) {
      throw new Error('Read requires a non-hidden file inside the working directory.');
    }
    return read.execute(id, { ...input, path }, signal, onUpdate, ctx);
  };
  return { ...read, execute };
}

export default function (pi: ExtensionAPI, gate: ReturnType<typeof permissionGate>) {
  pi.on('tool_call', gate.before);
  pi.on('agent_settled', gate.clear);
  pi.registerTool(restrictedRead(process.cwd()));

  pi.on('user_bash', () => ({ result: {
    output: '我无法执行命令。', exitCode: 126, cancelled: false, truncated: false,
  } }));
}
