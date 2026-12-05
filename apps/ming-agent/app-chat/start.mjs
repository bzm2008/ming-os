import { spawn } from 'node:child_process';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';

try {
  const requireEditor = createRequire(new URL('../app-editor/package.json', import.meta.url));
  const env = { ...process.env };
  delete env.ELECTRON_RUN_AS_NODE;
  const child = spawn(requireEditor('electron'), [fileURLToPath(new URL('.', import.meta.url)), ...process.argv.slice(2)], { env, stdio: 'inherit' });
  child.on('error', error => {
    console.error(error.message);
    process.exitCode = 1;
  });
  child.on('exit', (code, signal) => { process.exitCode = code ?? (signal ? 0 : 1); });
  for (const signal of ['SIGINT', 'SIGTERM']) process.on(signal, () => child.kill(signal));
} catch (error) {
  console.error('无法启动Ming 助手。请确认应用编辑器的 Electron 已安装。', error.message);
  process.exitCode = 1;
}
