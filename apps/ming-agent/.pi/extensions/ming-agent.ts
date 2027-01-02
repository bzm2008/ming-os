import type { ExtensionAPI } from '@earendil-works/pi-coding-agent';
import tasks from './ming-tasks.ts';
import permissions from './ming-permissions.ts';
import mobile from './ming-mobile.ts';
import apps from './ming-apps.ts';
import search from './ming-search.ts';
import papyrus from './ming-papyrus.ts';
import office from './ming-office.ts';
import { permissionGate } from '../../lib/permissions.mjs';

export default function (pi: ExtensionAPI) {
  const desktop = Boolean(process.env.MING_AGENT_DESKTOP_SESSION);
  const gate = permissionGate(undefined, (event) => {
    if (desktop) pi.events.emit('ming:approval', event);
  });
  pi.on('model_select', async (event, ctx) => {
    const provider = desktop ? 'ming-sca' : 'ming-siliconcloud';
    if (event.model.provider === provider) return;
    const model = ctx.modelRegistry.getAll().find((entry) => entry.provider === provider);
    if (model && await pi.setModel(model)) ctx.ui.notify('Ming Agent uses SiliconCloud.', 'warning');
  });
  tasks(pi);
  permissions(pi, gate);
  mobile(pi);
  apps(pi, gate);
  search(pi);
  office(pi);
  papyrus(pi);
}
