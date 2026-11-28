import { createHash, randomUUID } from 'node:crypto';
import { constants, closeSync, fstatSync, lstatSync, mkdirSync, openSync, readdirSync, readFileSync, renameSync, rmSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';
import { spawn } from 'node:child_process';
import { checkEditorAssets, editorDirectory, managedLaunchFlag, resolveEditorElectron, waitForEditor } from '../app-editor/launch.mjs';
import { maxPreviewDataBytes } from '../app-editor/preview-protocol.mjs';
import { availableMemory, memory_budget } from './memory.mjs';
import { stateDirectory } from './state.mjs';

const slug = /^[a-z0-9](?:[a-z0-9-]{0,38}[a-z0-9])?$/;
const appId = /^([a-z0-9](?:[a-z0-9-]{0,38}[a-z0-9])?)-[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/;
const maxSize = 256 * 1024;
const revision = (code) => createHash('sha256').update(code).digest('hex');

export function appApprovalSummary(operation, input) {
  if (operation === 'create_app' && typeof input?.name === 'string' && slug.test(input.name)) {
    return `小程序名称：${input.name}`;
  }
  if (['edit_app', 'delete_app', 'preview_app'].includes(operation) &&
      typeof input?.app_id === 'string' && appId.test(input.app_id)) {
    return `小程序 ID：${input.app_id}`;
  }
  return undefined;
}

function isPrivateDirectory(info) {
  return info?.isDirectory() && info.uid === process.getuid() && !(info.mode & 0o077);
}

function requirePrivateDirectory(path) {
  const info = lstatSync(path, { throwIfNoEntry: false });
  if (info && !isPrivateDirectory(info)) {
    throw new Error('App storage must use private, owned directories.');
  }
  return info;
}

function appDirectory(id) {
  if (typeof id !== 'string' || !appId.test(id)) throw new Error('Invalid app ID.');
  const root = join(stateDirectory(), 'apps');
  requirePrivateDirectory(root);
  const directory = join(root, id);
  requirePrivateDirectory(directory);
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

export function listApps() {
  const root = join(stateDirectory(), 'apps');
  if (!requirePrivateDirectory(root)) return [];
  const apps = [];
  for (const entry of readdirSync(root, { withFileTypes: true })) {
    const match = appId.exec(entry.name);
    if (!match || !entry.isDirectory()) continue;
    const directory = join(root, entry.name);
    if (!isPrivateDirectory(lstatSync(directory, { throwIfNoEntry: false }))) continue;
    const info = lstatSync(join(directory, 'index.html'), { throwIfNoEntry: false });
    if (!info?.isFile() || info.size > maxSize) continue;
    apps.push({ app_id: entry.name, name: match[1], size_bytes: info.size, modified_at: info.mtime.toISOString() });
  }
  return apps.sort((first, second) => second.modified_at.localeCompare(first.modified_at) || first.app_id.localeCompare(second.app_id));
}

function withWriteLock(directory, action) {
  const lock = join(directory, '.write-lock');
  let locked;
  try { locked = openSync(lock, 'wx', 0o600); }
  catch (error) {
    if (error.code === 'EEXIST') throw new Error('Another process is modifying the app.');
    throw error;
  }
  try { return action(); }
  finally { closeSync(locked); rmSync(lock, { force: true }); }
}

function replaceAppFile(directory, filename, data) {
  const temp = join(directory, `.${randomUUID()}.tmp`);
  try {
    writeFileSync(temp, data, { flag: 'wx', mode: 0o600 });
    renameSync(temp, join(directory, filename));
  } finally { rmSync(temp, { force: true }); }
}

export function editApp(id, code, expectedRevision) {
  validateCode(code);
  const directory = appDirectory(id);
  return withWriteLock(directory, () => {
    const current = readApp(id);
    if (expectedRevision !== undefined && current.revision !== expectedRevision) {
      throw new Error('App changed on disk. Reopen the editor before saving.');
    }
    replaceAppFile(directory, 'index.html', code);
    return { revision: revision(code) };
  });
}

export function deleteApp(id) {
  const directory = appDirectory(id);
  return withWriteLock(directory, () => {
    const pendingDeletion = join(directory, '..', `.deleting-${randomUUID()}`);
    renameSync(directory, pendingDeletion);
    rmSync(pendingDeletion, { recursive: true });
    return { app_id: id, deleted: true };
  });
}

export function readAppData(id) {
  const directory = appDirectory(id);
  if (!requirePrivateDirectory(directory)) throw new Error('App does not exist.');
  let file;
  try {
    file = openSync(join(directory, 'preview-data.json'), constants.O_RDONLY | constants.O_NOFOLLOW | constants.O_NONBLOCK);
  } catch (error) {
    if (error.code === 'ENOENT') return null;
    throw error;
  }
  try {
    const info = fstatSync(file);
    if (!info.isFile() || info.nlink !== 1 || info.uid !== process.getuid() || (info.mode & 0o077) ||
        info.size > maxPreviewDataBytes) {
      throw new Error('Invalid app preview data.');
    }
    return readFileSync(file, 'utf8');
  } finally { closeSync(file); }
}

export function writeAppData(id, data) {
  if (typeof data !== 'string' || Buffer.byteLength(data) > maxPreviewDataBytes) {
    throw new Error('App preview data must be JSON up to 64 KiB.');
  }
  try { JSON.parse(data); } catch { throw new Error('Invalid JSON for app preview data.'); }
  const directory = appDirectory(id);
  return withWriteLock(directory, () => {
    readApp(id);
    replaceAppFile(directory, 'preview-data.json', data);
    return true;
  });
}

export async function openAppEditor(id, signal) {
  readApp(id);
  const budget = memory_budget(availableMemory());
  if (!budget.allowEditor) throw new Error(budget.reason);
  checkEditorAssets();
  const bundled = process.env.MING_AGENT_BUNDLED_ELECTRON;
  const binary = bundled || resolveEditorElectron();
  const env = { ...process.env, MING_AGENT_STATE_DIR: stateDirectory() };
  for (const variable of ['SILICONFLOW_API_KEY', 'MING_SCA_SESSION_KEY', 'MING_AGENT_MOBILE_TOKEN',
    'ELECTRON_RUN_AS_NODE', 'ELECTRON_DISABLE_SANDBOX', 'NODE_OPTIONS']) delete env[variable];
  signal?.throwIfAborted();
  const child = spawn(binary, [...(bundled ? [] : [editorDirectory]), managedLaunchFlag, id], {
    env, cwd: editorDirectory, stdio: ['ignore', 'ignore', 'ignore', 'pipe'], detached: true,
  });
  await waitForEditor(child, id, signal);
  return { app_id: id, editor_started: true };
}
