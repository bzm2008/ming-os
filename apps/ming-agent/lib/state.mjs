import { mkdirSync, lstatSync } from 'node:fs';
import { homedir } from 'node:os';
import { join, resolve } from 'node:path';

export function stateDirectory() {
  const directory = resolve(process.env.MING_AGENT_STATE_DIR ||
    join(process.env.XDG_STATE_HOME || join(homedir(), '.local', 'state'), 'ming-agent'));
  mkdirSync(directory, { recursive: true, mode: 0o700 });
  const info = lstatSync(directory);
  if (!info.isDirectory() || info.uid !== process.getuid() || (info.mode & 0o077)) {
    throw new Error('Ming Agent state directory must be owned by you and private (0700).');
  }
  return directory;
}

export const desktopId = /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/;

export function desktopDirectory(name, sessionId) {
  if (!['desktop', 'workspace'].includes(name)) throw new Error('Invalid desktop state directory.');
  if (sessionId !== undefined && (name !== 'workspace' || typeof sessionId !== 'string' || !desktopId.test(sessionId))) {
    throw new Error('Invalid desktop workspace scope.');
  }
  const root = privateDirectory(join(stateDirectory(), name));
  return sessionId ? privateDirectory(join(root, sessionId)) : root;
}

function privateDirectory(directory) {
  mkdirSync(directory, { recursive: true, mode: 0o700 });
  const info = lstatSync(directory);
  if (!info.isDirectory() || info.uid !== process.getuid() || (info.mode & 0o077)) {
    throw new Error('Ming Agent desktop directories must be private (0700).');
  }
  return directory;
}
