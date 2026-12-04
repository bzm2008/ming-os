#!/usr/bin/env node
import assert from 'node:assert/strict';
import { spawn, spawnSync } from 'node:child_process';
import { createServer } from 'node:https';
import { createReadStream, createWriteStream } from 'node:fs';
import { mkdtemp, mkdir, readFile, readdir, stat, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';

const [oldPackageArg, newPackageArg, manifestArg, certificateArg, keyArg, evidenceArg] = process.argv.slice(2);
if (![oldPackageArg, newPackageArg, manifestArg, certificateArg, keyArg, evidenceArg].every(Boolean)) {
  throw new Error('Usage: verify-macos-ota.mjs OLD.pkg NEW.pkg latest.json tls.crt tls.key EVIDENCE_DIR');
}
if (process.platform !== 'darwin' || process.arch !== 'arm64') throw new Error('Run this verifier on macOS arm64.');

const oldPackage = resolve(oldPackageArg);
const newPackage = resolve(newPackageArg);
const manifest = resolve(manifestArg);
const evidence = resolve(evidenceArg);
const appPath = '/Applications/Ming Tea.app';
const appExecutable = join(appPath, 'Contents', 'MacOS', 'Electron');
const state = await mkdtemp(join(tmpdir(), 'ming-ota-state-'));
const profile = await mkdtemp(join(tmpdir(), 'ming-ota-profile-'));
const port = Number(process.env.MING_OTA_QA_PORT || await reservePort());
const debugPort = await reservePort();
const downloads = new Map([
  ['/latest.json', manifest],
  ['/Ming-Tea.pkg', newPackage],
]);
const server = createServer({
  cert: await readFile(resolve(certificateArg)),
  key: await readFile(resolve(keyArg)),
}, async (request, response) => {
  const file = downloads.get(new URL(request.url, 'https://127.0.0.1').pathname);
  if (!file) {
    response.writeHead(404).end();
    return;
  }
  const fileInfo = await stat(file);
  const contentType = file.endsWith('.json') ? 'application/json' : 'application/octet-stream';
  response.writeHead(200, {'content-type': contentType, 'content-length': String(fileInfo.size)});
  createReadStream(file).pipe(response);
});
server.listen(port, '127.0.0.1');
await new Promise(resolveListen => server.once('listening', resolveListen));

const result = { platform: 'darwin-aarch64', oldVersion: '26.4.2', newVersion: '26.4.3', stateDirectory: state };
let appProcess;
try {
  await mkdir(evidence, {recursive: true});
  await install(oldPackage);
  assert.equal(await installedVersion(), '26.4.2');
  appProcess = launchApp(port, debugPort, state, profile, 'old');
  const before = await evaluate(port, `async () => {
    const listed = await window.mingChat.listSessions();
    const sessions = Array.isArray(listed) ? listed : listed.sessions;
    const session = sessions[0] || await window.mingChat.createSession();
    const refreshed = await window.mingChat.listSessions();
    const refreshedSessions = Array.isArray(refreshed) ? refreshed : refreshed.sessions;
    return {sessionId: session.id, sessionIds: refreshedSessions.map(item => item.id)};
  }`);
  assert.ok(before.sessionId && before.sessionIds.includes(before.sessionId), 'old app must create a persistent session');
  result.sessionId = before.sessionId;
  result.beforeInstall = {version: await installedVersion(), sessionId: before.sessionId};

  const discovered = await evaluate(port, 'async () => window.mingChat.checkUpdate()');
  assert.equal(discovered.status, 'update_available', 'old app must discover a newer version');
  assert.equal(discovered.currentVersion, '26.4.2');
  assert.equal(discovered.latestVersion, '26.4.3');
  assert.equal(discovered.target, 'darwin-aarch64');
  result.discovery = discovered;

  const downloadStartedAt = Date.now();
  await evaluate(port, `() => {
    window.mingChat.downloadUpdate('${discovered.latestVersion}').catch(error => console.error(error));
    return 'download-started';
  }`);
  await waitForExit(appProcess);
  appProcess = undefined;
  const downloaded = await findDownloadedPackage(tmpdir(), downloadStartedAt);
  const downloadHash = spawnSync('shasum', ['-a', '256', downloaded], {encoding: 'utf8'});
  assert.equal(downloadHash.status, 0, downloadHash.stderr);
  result.download = {path: downloaded, sha256: downloadHash.stdout.trim().split(/\s+/u)[0], size: (await stat(downloaded)).size};
  assert.equal(result.download.sha256, discovered.sha256, 'download SHA-256 must match the signed manifest');
  assert.equal(result.download.size, discovered.size, 'download size must match the signed manifest');

  await install(downloaded);
  assert.equal(await installedVersion(), '26.4.3');
  appProcess = launchApp(port, debugPort, state, profile, 'new');
  const after = await evaluate(port, `async () => {
    const listed = await window.mingChat.listSessions();
    const sessions = Array.isArray(listed) ? listed : listed.sessions;
    return {version: (await window.mingChat.checkUpdate()).currentVersion, sessionIds: sessions.map(item => item.id)};
  }`);
  assert.equal(after.version, '26.4.3');
  assert.ok(after.sessionIds.includes(result.sessionId), 'new app must retain the old session');
  result.afterInstall = after;
  result.status = 'passed';
  await mkdir(evidence, {recursive: true});
  await writeFile(join(evidence, 'macos-ota-result.json'), JSON.stringify(result, null, 2) + '\n');
  await writeFile(join(evidence, 'macos-ota-installed-version.txt'), `${await installedVersion()}\n`);
  console.log(JSON.stringify(result, null, 2));
} catch (error) {
  result.status = 'failed';
  result.error = error instanceof Error ? error.message : String(error);
  await mkdir(evidence, {recursive: true});
  await writeFile(join(evidence, 'macos-ota-result.json'), JSON.stringify(result, null, 2) + '\n');
  throw error;
} finally {
  await stopApp(appProcess);
  server.close();
}

async function reservePort() {
  const { createServer: createTcpServer } = await import('node:net');
  const probe = createTcpServer();
  await new Promise((resolveListen, reject) => probe.listen(0, '127.0.0.1', resolveListen).once('error', reject));
  const { port: value } = probe.address();
  await new Promise(resolveClose => probe.close(resolveClose));
  return value;
}

async function install(file) {
  const installed = spawnSync('sudo', ['-n', '/usr/sbin/installer', '-pkg', file, '-target', '/'], {encoding: 'utf8'});
  await writeFile(join(evidence, `installer-${file === oldPackage ? 'old' : 'new'}.log`), installed.stdout + installed.stderr);
  assert.equal(installed.status, 0, `macOS installer failed: ${installed.stderr}`);
}

async function installedVersion() {
  const version = spawnSync('/usr/libexec/PlistBuddy', ['-c', 'Print :CFBundleShortVersionString', join(appPath, 'Contents', 'Info.plist')], {encoding: 'utf8'});
  assert.equal(version.status, 0, version.stderr);
  return version.stdout.trim();
}

function launchApp(updatePort, rendererDebugPort, stateDirectory, userProfile, label) {
  const log = createWriteStream(join(evidence, `app-${label}.log`), {flags: 'a'});
  const child = spawn(appExecutable, [
    `--remote-debugging-port=${rendererDebugPort}`,
    `--user-data-dir=${userProfile}`,
  ], {
    env: {
      ...process.env,
      ELECTRON_RUN_AS_NODE: '',
      MING_AGENT_STATE_DIR: stateDirectory,
      MING_TEA_UPDATE_URLS: JSON.stringify([`https://127.0.0.1:${updatePort}/latest.json`]),
    },
    stdio: ['ignore', 'pipe', 'pipe'],
  });
  child.stdout.pipe(log);
  child.stderr.pipe(log);
  child.once('exit', () => log.end());
  return child;
}

async function evaluate(_updatePort, source) {
  const expression = `(async () => {
    const deadline = Date.now() + 20000;
    while ((!window.mingChat || document.readyState === 'loading') && Date.now() < deadline) {
      await new Promise(resolve => setTimeout(resolve, 100));
    }
    if (!window.mingChat) throw new Error('Ming Tea preload API did not initialize');
    return await (${source})();
  })()`;
  let lastError;
  for (let attempt = 0; attempt < 4; attempt += 1) {
    let socket;
    try {
      const deadline = Date.now() + 30000;
      let webSocketUrl;
      while (Date.now() < deadline && !webSocketUrl) {
        try {
          const tabs = await (await fetch(`http://127.0.0.1:${debugPort}/json/list`)).json();
          webSocketUrl = tabs.find(tab => tab.url === 'ming-chat://ui/index.html')?.webSocketDebuggerUrl;
        } catch {}
        if (!webSocketUrl) await delay(200);
      }
      assert.ok(webSocketUrl, 'Ming Tea renderer did not start');
      socket = new WebSocket(webSocketUrl);
      await new Promise((resolveOpen, reject) => {
        socket.addEventListener('open', resolveOpen, {once: true});
        socket.addEventListener('error', reject, {once: true});
      });
      const value = await new Promise((resolveValue, reject) => {
        const timeout = setTimeout(() => reject(new Error('Ming Tea IPC timed out')), 30000);
        socket.addEventListener('message', event => {
          const message = JSON.parse(event.data);
          if (message.id !== 1) return;
          clearTimeout(timeout);
          if (message.error || message.result.exceptionDetails) reject(new Error(JSON.stringify(message.error || message.result.exceptionDetails)));
          else resolveValue(message.result.result.value);
        }, {once: false});
        socket.send(JSON.stringify({id: 1, method: 'Runtime.evaluate', params: {expression, awaitPromise: true, returnByValue: true}}));
      });
      socket.close();
      return value;
    } catch (error) {
      lastError = error;
      socket?.close();
      if (!String(error?.message || error).includes('Execution context was destroyed')) throw error;
      await delay(500);
    }
  }
  throw lastError;
}

async function waitForExit(child) {
  if (child.exitCode !== null || child.signalCode !== null) return;
  await Promise.race([
    new Promise(resolveExit => child.once('exit', resolveExit)),
    delay(30000).then(() => { throw new Error('Ming Tea did not exit after opening the update installer'); }),
  ]);
}

async function stopApp(child) {
  if (!child || child.exitCode !== null || child.signalCode !== null) return;
  if (child.exitCode === null && child.signalCode === null) child.kill('SIGTERM');
  await Promise.race([
    new Promise(resolveExit => child.once('exit', resolveExit)),
    delay(5000),
  ]);
  if (child.exitCode === null && child.signalCode === null) child.kill('SIGKILL');
}

async function findDownloadedPackage(root, notBefore) {
  const deadline = Date.now() + 15000;
  while (Date.now() < deadline) {
    const found = await findNamedFile(root, 'Ming-Tea.pkg', 7, notBefore);
    if (found) return found;
    await delay(250);
  }
  throw new Error('Downloaded Ming-Tea.pkg was not found in the system temporary directory');
}

async function findNamedFile(directory, name, depth, notBefore) {
  if (depth < 0) return null;
  let entries;
  try { entries = await readdir(directory, {withFileTypes: true}); } catch { return null; }
  for (const entry of entries) {
    const path = join(directory, entry.name);
    let modifiedAt = 0;
    if (entry.isFile() || entry.isDirectory()) {
      try { modifiedAt = (await stat(path)).mtimeMs; } catch { continue; }
    }
    if (modifiedAt < notBefore && entry.isFile()) continue;
    if (entry.isFile() && entry.name === name) return path;
    if (entry.isDirectory() && modifiedAt >= notBefore - 1000) {
      const nested = await findNamedFile(path, name, depth - 1, notBefore);
      if (nested) return nested;
    }
  }
  return null;
}

function delay(milliseconds) {
  return new Promise(resolveDelay => setTimeout(resolveDelay, milliseconds));
}
