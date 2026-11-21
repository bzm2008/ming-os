import { spawn } from 'node:child_process';
import { access } from 'node:fs/promises';
import { fileURLToPath } from 'node:url';
import { join } from 'node:path';
import type { ExtensionAPI } from '@earendil-works/pi-coding-agent';
import { createApp, deleteApp, editApp, listApps, readApp } from '../../lib/apps.mjs';
import { availableMemory, memory_budget } from '../../lib/memory.mjs';
import type { permissionGate } from '../../lib/permissions.mjs';
import { objectSchema, toolResult } from '../../lib/tasks.mjs';

const editor = fileURLToPath(new URL('../../app-editor/', import.meta.url));
const string = {type: 'string'};

export default function (pi: ExtensionAPI, gate: ReturnType<typeof permissionGate>) {
  pi.registerTool({
    name: 'list_apps', label: 'List apps', description: 'List Ming mini apps with name, HTML size in bytes, and modification time.',
    parameters: objectSchema({}),
    async execute() { return toolResult(listApps()); },
  });

  pi.registerTool({
    name: 'delete_app', label: 'Delete app', description: 'Permanently delete a Ming mini app after Sentinel approval.',
    executionMode: 'sequential',
    parameters: objectSchema({ app_id: string }),
    async execute(id, input, signal) {
      gate.require(id, 'delete_app', input, signal);
      return toolResult(deleteApp(input.app_id));
    },
  });

  pi.registerTool({
    name: 'create_app', label: 'Create app', description: 'Create a Ming mini app from the basic template.',
    executionMode: 'sequential',
    parameters: objectSchema({ name: string, template: {type: 'string', enum: ['basic']} }),
    async execute(id, input, signal) {
      gate.require(id, 'create_app', input, signal);
      return toolResult(createApp(input.name, input.template));
    },
  });

  pi.registerTool({
    name: 'edit_app', label: 'Edit app', description: 'Replace a mini app with a complete HTML document.',
    executionMode: 'sequential',
    parameters: objectSchema({ app_id: string, code: string }),
    async execute(id, input, signal) {
      gate.require(id, 'edit_app', input, signal);
      return toolResult({ app_id: input.app_id, ...editApp(input.app_id, input.code) });
    },
  });

  pi.registerTool({
    name: 'preview_app', label: 'Preview app', description: 'Open the mini app in the Ming editor and sandboxed preview.',
    executionMode: 'sequential',
    parameters: objectSchema({ app_id: string }),
    async execute(id, input, signal) {
      gate.require(id, 'preview_app', input, signal);
      readApp(input.app_id);
      const binary = join(editor, 'node_modules', '.bin', 'electron');
      await access(binary);
      await access(join(editor, 'dist', 'editor-ui.js'));
      const budget = memory_budget(availableMemory());
      if (!budget.allowEditor) throw new Error(budget.reason);
      const env = { ...process.env };
      for (const variable of ['SILICONFLOW_API_KEY', 'MING_AGENT_MOBILE_TOKEN', 'ELECTRON_RUN_AS_NODE', 'ELECTRON_DISABLE_SANDBOX', 'NODE_OPTIONS']) {
        delete env[variable];
      }
      const child = spawn(process.execPath, [binary, editor, input.app_id], { env, cwd: editor, stdio: 'ignore', detached: true });
      await new Promise<void>((resolve, reject) => { child.once('spawn', resolve); child.once('error', reject); });
      child.unref();
      return toolResult({ app_id: input.app_id, editor_started: true });
    },
  });
}
