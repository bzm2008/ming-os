import type { ExtensionAPI } from '@earendil-works/pi-coding-agent';
import { createApp, deleteApp, editApp, listApps, openAppEditor } from '../../lib/apps.mjs';
import type { permissionGate } from '../../lib/permissions.mjs';
import { objectSchema, toolResult } from '../../lib/tasks.mjs';

const string = {type: 'string'};

export default function (pi: ExtensionAPI, gate: ReturnType<typeof permissionGate>) {
  pi.registerTool({
    name: 'list_apps', label: '正在列出小程序...', description: 'List Ming mini apps with name, HTML size in bytes, and modification time.',
    parameters: objectSchema({}),
    async execute() { return toolResult(listApps()); },
  });

  pi.registerTool({
    name: 'delete_app', label: '正在删除小程序...', description: 'Permanently delete a Ming mini app after Sentinel approval.',
    executionMode: 'sequential',
    parameters: objectSchema({ app_id: string }),
    async execute(id, input, signal) {
      gate.require(id, 'delete_app', input, signal);
      return toolResult(deleteApp(input.app_id));
    },
  });

  pi.registerTool({
    name: 'create_app', label: '正在创建小程序...', description: 'Create a Ming mini app from the basic template.',
    executionMode: 'sequential',
    parameters: objectSchema({ name: string, template: {type: 'string', enum: ['basic']} }),
    async execute(id, input, signal) {
      gate.require(id, 'create_app', input, signal);
      return toolResult(createApp(input.name, input.template));
    },
  });

  pi.registerTool({
    name: 'edit_app', label: '正在更新小程序代码...', description: 'Replace a mini app with a complete HTML document.',
    executionMode: 'sequential',
    parameters: objectSchema({ app_id: string, code: string }),
    async execute(id, input, signal) {
      gate.require(id, 'edit_app', input, signal);
      return toolResult({ app_id: input.app_id, ...editApp(input.app_id, input.code) });
    },
  });

  pi.registerTool({
    name: 'preview_app', label: '正在启动编辑器...', description: 'Open the mini app in the Ming editor and sandboxed preview.',
    executionMode: 'sequential',
    parameters: objectSchema({ app_id: string }),
    async execute(id, input, signal) {
      gate.require(id, 'preview_app', input, signal);
      return toolResult(await openAppEditor(input.app_id, signal));
    },
  });
}
