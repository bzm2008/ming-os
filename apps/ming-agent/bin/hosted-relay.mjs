#!/usr/bin/env node
import { getAccount } from '../lib/sca-account.mjs';
import { DesktopController } from '../lib/desktop-controller.mjs';
import { createFeedRuntime } from '../lib/feed-runtime.mjs';
import { DesktopImRelay, ImRelayStore } from '../lib/im-relay.mjs';
import { attachWorkspace } from '../lib/workspace-runtime.mjs';

const hostId = process.env.MING_TEA_OFFICIAL_HOST_ID;
if (process.platform !== 'linux' || process.getuid() === 0 || !/^[A-Za-z0-9_-]{1,160}$/u.test(hostId || '')) {
  throw new Error('The official relay requires Linux, an unprivileged service account, and an enrolled host ID.');
}
process.umask(0o077);
process.env.MING_AGENT_HOSTED = '1';
const store = new ImRelayStore({hostId});
if (store.hostId !== hostId) {
  store.close();
  throw new Error('The enrolled host ID differs from the existing relay state.');
}
const controller = new DesktopController({account: getAccount});
const runtime = attachWorkspace(controller);
const feed = createFeedRuntime();
const feedActions = new Map([
  ['feed.prompt', payload => feed.setPrompt(payload)],
  ['feed.generate', () => feed.startGeneration()],
  ['feed.read', payload => feed.markRead(payload)],
  ['feed.react', payload => feed.react(payload)],
]);
const relay = new DesktopImRelay(controller, {
  store,
  mainSessionId: () => runtime.workspace.mainId(),
  workspaceSnapshot(context) {
    const {days, ...remoteFeed} = feed.snapshot({limit: 10});
    return {feed: remoteFeed, ...runtime.remoteCollections(context)};
  },
  workspaceAction(action, payload, context) {
    return feedActions.has(action) ? feedActions.get(action)(payload) : runtime.remoteAction(action, payload, context);
  },
});
let online;
relay.on('status', status => {
  if (status.online === online) return;
  online = status.online;
  console.log(online ? 'Ming hosted relay connected.' : 'Ming hosted relay disconnected.');
});
await new Promise(resolve => {
  process.once('SIGTERM', resolve);
  process.once('SIGINT', resolve);
  relay.start();
  // The DesktopImRelay timer is unref'd so closing the Electron app is unaffected.
  relay.timer.ref();
});
await Promise.allSettled([relay.close(), feed.close()]);
await runtime.close();
