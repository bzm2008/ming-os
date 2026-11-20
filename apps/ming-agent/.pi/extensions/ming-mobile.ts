import type { ExtensionAPI } from '@earendil-works/pi-coding-agent';
import { startMobileServer } from '../../lib/mobile.mjs';

export default function (pi: ExtensionAPI) {
  let stop: ReturnType<typeof startMobileServer> | undefined;
  pi.on('session_start', (_event, ctx) => {
    if (process.env.MING_AGENT_MOBILE !== '1' || stop) return;
    stop = startMobileServer((error) => ctx.ui.notify(`Ming mobile channel: ${error.message}`, 'error'));
  });
  pi.on('session_shutdown', async () => { await stop?.(); stop = undefined; });
}
