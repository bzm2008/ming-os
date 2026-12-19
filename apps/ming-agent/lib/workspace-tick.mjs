import { getAccount } from './sca-account.mjs';
import { DesktopController } from './desktop-controller.mjs';
import { attachWorkspace } from './workspace-runtime.mjs';

const controller = new DesktopController({account: getAccount});
const runtime = attachWorkspace(controller);
const { workspace } = runtime;

const cancel = () => { void runtime.close().catch(error => console.error(error.code || error.name)); };
process.once('SIGTERM', cancel);
process.once('SIGINT', cancel);
try {
  await workspace.tick();
} catch (error) {
  console.error('无法执行工作区定时目标。', error.code || error.name);
  process.exitCode = 1;
} finally {
  process.off('SIGTERM', cancel);
  process.off('SIGINT', cancel);
  await runtime.close();
}
