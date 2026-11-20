import { createHash, randomUUID } from 'node:crypto';
import { constants, closeSync, fstatSync, lstatSync, mkdirSync, openSync, readFileSync, renameSync, rmSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';
import { stateDirectory } from './state.mjs';

const slug = /^[a-z0-9](?:[a-z0-9-]{0,38}[a-z0-9])?$/;
const appId = /^[a-z0-9](?:[a-z0-9-]{0,38}[a-z0-9])?-[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/;
const maxSize = 256 * 1024;
const revision = (code) => createHash('sha256').update(code).digest('hex');

function appDirectory(id) {
  if (typeof id !== 'string' || !appId.test(id)) throw new Error('Invalid app ID.');
  const directory = join(stateDirectory(), 'apps', id);
  for (const path of [join(directory, '..'), directory]) {
    const info = lstatSync(path, { throwIfNoEntry: false });
    if (info && (!info.isDirectory() || info.uid !== process.getuid() || (info.mode & 0o077))) {
      throw new Error('App storage must use private, owned directories.');
    }
  }
  return directory;
}

export function validateCode(code) {
  if (typeof code !== 'string' || Buffer.byteLength(code) > maxSize) throw new Error('App code must be HTML up to 256 KiB.');
  return code;
}

export function createApp(name, template) {
  if (typeof name !== 'string' || !slug.test(name) || template !== 'basic') {
    throw new Error('Use a lowercase name with letters, digits or hyphens and the basic template.');
  }
  const id = `${name}-${randomUUID()}`;
  const directory = appDirectory(id);
  const source = readFileSync(new URL('./basic.html', import.meta.url), 'utf8').replaceAll('MING_APP_NAME', name);
  mkdirSync(join(directory, '..'), { recursive: true, mode: 0o700 });
  mkdirSync(directory, { mode: 0o700 });
  try { writeFileSync(join(directory, 'index.html'), source, { flag: 'wx', mode: 0o600 }); }
  catch (error) { rmSync(directory, { recursive: true, force: true }); throw error; }
  return { app_id: id, name };
}

export function readApp(id) {
  const file = openSync(join(appDirectory(id), 'index.html'), constants.O_RDONLY | constants.O_NOFOLLOW | constants.O_NONBLOCK);
  try {
    const info = fstatSync(file);
    if (!info.isFile() || info.size > maxSize) throw new Error('Invalid app document.');
    const code = validateCode(readFileSync(file, 'utf8'));
    return { code, revision: revision(code) };
  } finally { closeSync(file); }
}

export function editApp(id, code, expectedRevision) {
  validateCode(code);
  const directory = appDirectory(id);
  const lock = join(directory, '.write-lock');
  let locked;
  try { locked = openSync(lock, 'wx', 0o600); }
  catch (error) {
    if (error.code === 'EEXIST') throw new Error('App is being saved by another process.');
    throw error;
  }
  try {
    const current = readApp(id);
    if (expectedRevision !== undefined && current.revision !== expectedRevision) {
      throw new Error('App changed on disk. Reopen the editor before saving.');
    }
    const temp = join(directory, `.${randomUUID()}.tmp`);
    try {
      writeFileSync(temp, code, { flag: 'wx', mode: 0o600 });
      renameSync(temp, join(directory, 'index.html'));
    } finally { rmSync(temp, { force: true }); }
    return { revision: revision(code) };
  } finally { closeSync(locked); rmSync(lock, { force: true }); }
}
