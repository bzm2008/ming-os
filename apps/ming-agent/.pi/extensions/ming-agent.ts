import type { ExtensionAPI } from '@earendil-works/pi-coding-agent';
import tasks from './ming-tasks.ts';
import permissions from './ming-permissions.ts';
import mobile from './ming-mobile.ts';
import apps from './ming-apps.ts';
import { permissionGate } from '../../lib/permissions.mjs';

export default function (pi: ExtensionAPI) {
  const gate = permissionGate();
  pi.on('model_select', async (event, ctx) => {
    if (event.model.provider === 'ming-siliconcloud') return;
    const model = ctx.modelRegistry.getAll().find((entry) => entry.provider === 'ming-siliconcloud');
    if (model && await pi.setModel(model)) ctx.ui.notify('Ming Agent uses SiliconCloud.', 'warning');
  });
  tasks(pi);
  permissions(pi, gate);
  mobile(pi);
  apps(pi, gate);
}
