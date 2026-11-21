import { spawn } from 'node:child_process';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';
import { availableMemory, memory_budget } from '../lib/memory.mjs';

const budget = memory_budget(availableMemory());
if (!budget.allowEditor) {
  console.error(budget.reason);
  process.exitCode = 1;
} else {
  try {
    const require = createRequire(import.meta.url);
    const env = { ...process.env };
    delete env.ELECTRON_RUN_AS_NODE;
    const child = spawn(require('electron'), [fileURLToPath(new URL('.', import.meta.url)), ...process.argv.slice(2)], {
      env, stdio: 'inherit',
    });
    child.on('error', (error) => { console.error(error.message); process.exitCode = 1; });
    child.on('exit', (code) => { process.exitCode = code ?? 1; });
    for (const signal of ['SIGINT', 'SIGTERM']) process.on(signal, () => child.kill(signal));
  } catch (error) {
    console.error(error.message);
    process.exitCode = 1;
  }
}
