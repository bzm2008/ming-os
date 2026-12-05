import { accessSync, constants, readFileSync, statSync } from 'node:fs';
import { createRequire } from 'node:module';
import { dirname, isAbsolute, join, normalize, sep } from 'node:path';
import { fileURLToPath } from 'node:url';

export const editorDirectory = fileURLToPath(new URL('.', import.meta.url));
export const managedLaunchFlag = '--ming-editor-managed';
export const editorStartupTimeout = 20_000;

export function resolveEditorElectron() {
  try {
    const require = createRequire(import.meta.url);
    const directory = dirname(require.resolve('electron/package.json'));
    const executable = normalize(readFileSync(join(directory, 'path.txt'), 'utf8').trim());
    if (executable === '.' || executable === '..' || isAbsolute(executable) || executable.startsWith(`..${sep}`)) {
      throw new Error('Invalid executable in Electron path.txt.');
    }
    const binary = join(directory, 'dist', executable);
    if (!statSync(binary).isFile()) throw new Error('Electron executable is not a regular file.');
    accessSync(binary, constants.X_OK);
    return binary;
  } catch (error) {
    throw new Error(`Ming App Editor requires its installed Electron executable. ${error.message}`, { cause: error });
  }
}

export function checkEditorAssets() {
  for (const asset of ['editor-ui.js', 'editor-ui.css', 'editor.worker.js']) {
    accessSync(join(editorDirectory, 'dist', asset), constants.R_OK);
  }
}

export function waitForEditor(child, appId, signal, timeout = editorStartupTimeout) {
  return new Promise((resolve, reject) => {
    const pipe = child.stdio[3];
    let buffer = '';
    let settled = false;
    const timer = setTimeout(() => finish(new Error('Ming App Editor startup timed out.')), timeout);
    const onExit = (code, reason) => finish(new Error(`Ming App Editor exited before it was ready (${reason ?? code}).`));
    const onAbort = () => finish(signal.reason);

    function finish(error) {
      if (settled) return;
      settled = true;
      clearTimeout(timer);
      signal?.removeEventListener('abort', onAbort);
      child.off('close', onExit);
      pipe.destroy();
      if (error) {
        if (child.exitCode === null && child.signalCode === null) child.kill();
        reject(error);
      } else {
        child.unref();
        resolve();
      }
    }

    function onData(chunk) {
      buffer += chunk;
      if (buffer.length > 4096) return finish(new Error('Invalid Ming App Editor readiness response.'));
      const newline = buffer.indexOf('\n');
      if (newline === -1) return;
      let message;
      try { message = JSON.parse(buffer.slice(0, newline)); } catch {}
      if (message?.appId !== appId) return finish(new Error('Invalid Ming App Editor readiness response.'));
      if (typeof message.error === 'string' && message.error) return finish(new Error(message.error));
      if (message.ready !== true) return finish(new Error('Invalid Ming App Editor readiness response.'));
      finish();
    }

    child.once('close', onExit);
    child.once('error', finish);
    pipe.once('error', finish);
    pipe.setEncoding('utf8');
    pipe.on('data', onData);
    signal?.addEventListener('abort', onAbort, { once: true });
    if (signal?.aborted) onAbort();
  });
}
