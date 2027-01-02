import { spawn } from 'node:child_process';
import { existsSync } from 'node:fs';

const launcher = '/usr/bin/papyrus-workbench';
const valid = new Set(['render-docx','list','get','create','propose','export','design-list','design-get','design-create','design-revise','design-asset','design-reuse','design-export']);
export function available() { return existsSync(launcher); }
export const papyrusToolNames = Object.freeze([
  'papyrus_create', 'papyrus_export', 'papyrus_list', 'papyrus_propose', 'papyrus_read',
]);
export function installedPapyrusTools(isAvailable = available) {
  return isAvailable() ? [...papyrusToolNames] : [];
}

export async function callPapyrus(action, data, signal, run = spawn) {
  if (!valid.has(action) || signal?.aborted) throw new Error('Papyrus request not allowed.');
  const input = JSON.stringify(data);
  if (Buffer.byteLength(input) > 240_000) throw new Error('Papyrus request is too large.');
  const environment = {};
  for (const name of ['HOME','XDG_DATA_HOME','LANG','LC_ALL','LC_CTYPE']) {
    if (process.env[name]) environment[name] = process.env[name];
  }
  environment.PATH = '/usr/bin:/bin';
  return new Promise((resolve, reject) => {
    const child = run(launcher, [action], {
      stdio: ['pipe','pipe','ignore'], env:environment, timeout:action==='design-export'?70_000:15_000, signal,
    });
    let size = 0;
    const output = [];
    child.on('error', reject);
    child.stdout.on('data', (chunk) => {
      size += chunk.length;
      if (size > 512_000) {
        child.kill();
        reject(new Error('Papyrus response is too large.'));
      } else output.push(chunk);
    });
    child.stdin.on('error', reject);
    child.on('close', (code) => {
      try {
        const result = JSON.parse(Buffer.concat(output).toString('utf8'));
        if (result.version !== 1 || code !== 0 || result.ok !== true) {
          throw new Error(result.error || 'Papyrus rejected the request.');
        }
        resolve(result.result);
      } catch (error) { reject(error); }
    });
    child.stdin.end(input);
  });
}
