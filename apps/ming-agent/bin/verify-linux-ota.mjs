#!/usr/bin/env node
import assert from 'node:assert/strict';
import { spawn, spawnSync } from 'node:child_process';
import { createServer } from 'node:https';
import { createReadStream, createWriteStream } from 'node:fs';
import { mkdir, mkdtemp, readFile, stat, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';
import { pathToFileURL } from 'node:url';
import { setTimeout as delay } from 'node:timers/promises';

export function assertMingOsTarget({platform = process.platform, arch = process.arch, osRelease = ''} = {}) {
  assert.equal(platform, 'linux', 'Linux Ming OS OTA verifier must run on Linux.');
  assert.ok(['x64', 'amd64'].includes(arch), 'Ming OS OTA verifier requires amd64.');
  const id = String(osRelease).match(/^ID=(?:"([^"]+)"|([^\n]+))/mu)?.slice(1).find(Boolean)?.trim();
  assert.equal(id, 'ming-os', 'Ming OS OTA verifier must run on an installed Ming OS target.');
  return true;
}

const [oldPackageArg, newPackageArg, manifestArg, certificateArg, keyArg, evidenceArg] = process.argv.slice(2);
const root = resolve(evidenceArg || '.');
const oldPackage = oldPackageArg && resolve(oldPackageArg);
const newPackage = newPackageArg && resolve(newPackageArg);
const manifest = manifestArg && resolve(manifestArg);
const evidence = root;

async function main() {
  if (![oldPackage, newPackage, manifest, certificateArg, keyArg, evidenceArg].every(Boolean)) {
    throw new Error('Usage: verify-linux-ota.mjs OLD.deb NEW.deb latest.json tls.crt tls.key EVIDENCE_DIR');
  }
  assertMingOsTarget({osRelease: await readFile('/etc/os-release', 'utf8')});
  await mkdir(evidence, {recursive: true});
  const state = await mkdtemp(join(tmpdir(), 'ming-ota-state-'));
  const profile = await mkdtemp(join(tmpdir(), 'ming-ota-profile-'));
  const port = Number(process.env.MING_OTA_QA_PORT || await reservePort());
  const debugPort = await reservePort();
  const server = createServer({cert: await readFile(resolve(certificateArg)), key: await readFile(resolve(keyArg))}, async (request, response) => {
    const path = new URL(request.url, 'https://127.0.0.1').pathname;
    const file = path === '/latest.json' ? manifest : path === '/Ming-Tea.deb' ? newPackage : null;
    if (!file) return response.writeHead(404).end();
    const info = await stat(file);
    response.writeHead(200, {'content-type': path.endsWith('.json') ? 'application/json' : 'application/vnd.debian.binary-package', 'content-length': String(info.size)});
    createReadStream(file).pipe(response);
  });
  await new Promise(resolveListen => server.listen(port, '127.0.0.1', resolveListen));
  const env = {...process.env, NODE_EXTRA_CA_CERTS: resolve(certificateArg), MING_AGENT_STATE_DIR: state,
    MING_TEA_UPDATE_URLS: JSON.stringify([`https://127.0.0.1:${port}/latest.json`])};
  const result = {platform: 'linux-x86_64', oldVersion: '26.4.2', newVersion: '26.4.3', stateDirectory: state};
  let appProcess;
  try {
    await install(oldPackage, evidence, 'old');
    assert.equal(await installedVersion(), result.oldVersion);
    appProcess = launchApp(debugPort, profile, 'old', env, evidence);
    const before = await evaluate(debugPort, `(async () => ({session: await window.mingChat.createSession(), update: await window.mingChat.checkUpdate()}))()`);
    result.beforeInstall = {version: result.oldVersion, sessionId: before.session.id};
    result.discovery = before.update;
    assert.equal(before.update.status, 'update_available');
    assert.equal(before.update.currentVersion, result.oldVersion);
    assert.equal(before.update.target, 'linux-x86_64');
    assert.equal(before.update.latestVersion, result.newVersion);
    const update = await evaluate(debugPort, `async () => window.mingChat.checkUpdate()`);
    const updateModule = await import(pathToFileURL(join('/usr/lib/ming-tea/app-chat', 'ming-update.mjs')));
    const downloaded = await updateModule.downloadMingUpdate(update, tmpdir(), {fetchImpl: fetch});
    const hash = spawnSync('sha256sum', [downloaded], {encoding: 'utf8'});
    assert.equal(hash.status, 0, hash.stderr);
    result.download = {path: downloaded, sha256: hash.stdout.trim().split(/\s+/u)[0], size: (await stat(downloaded)).size};
    assert.equal(result.download.sha256, update.sha256);
    assert.equal(result.download.size, update.size);
    await stopApp(appProcess);
    appProcess = undefined;
    await install(downloaded, evidence, 'new');
    assert.equal(await installedVersion(), result.newVersion);
    appProcess = launchApp(debugPort, profile, 'new', env, evidence);
    result.afterInstall = await evaluate(debugPort, `(async () => ({version: (await window.mingChat.checkUpdate()).currentVersion, sessions: await window.mingChat.listSessions()}))()`);
    assert.equal(result.afterInstall.version, result.newVersion);
    assert.ok(result.afterInstall.sessions.some(session => session.id === result.beforeInstall.sessionId));
    result.status = 'passed';
  } catch (error) {
    result.status = 'failed';
    result.error = error?.stack || String(error);
    throw error;
  } finally {
    await stopApp(appProcess);
    server.close();
    await writeFile(join(evidence, 'linux-ota-result.json'), JSON.stringify(result, null, 2) + '\n');
  }
  console.log(JSON.stringify(result, null, 2));
}

async function install(file, outputDir, label) {
  const useSudo = process.env.MING_OTA_INSTALL_WITH_SUDO === '1';
  const command = process.getuid?.() === 0 ? '/usr/bin/apt-get' : useSudo ? '/usr/bin/sudo' : '/usr/bin/pkexec';
  const args = process.getuid?.() === 0 ? ['install', '--yes', '--', file] : useSudo
    ? ['-n', '/usr/bin/apt-get', 'install', '--yes', '--', file]
    : ['/usr/bin/apt-get', 'install', '--yes', '--', file];
  const result = spawnSync(command, args, {encoding: 'utf8'});
  await writeFile(join(outputDir, `installer-${label}.log`), (result.stdout || '') + (result.stderr || ''));
  assert.equal(result.status, 0, `Linux package installation failed: ${result.stderr || result.stdout}`);
}

async function installedVersion() {
  const result = spawnSync('/usr/bin/dpkg-query', ['-W', '-f=${Version}', 'ming-tea'], {encoding: 'utf8'});
  assert.equal(result.status, 0, result.stderr);
  return result.stdout.trim().replace(/^[^:]+:/u, '');
}

function launchApp(debugPort, profile, label, env, outputDir) {
  const log = createWriteStream(join(outputDir, `app-${label}.log`), {flags: 'a'});
  const child = spawn('/usr/lib/ming-tea/app-editor/node_modules/electron/dist/electron', [
    `--remote-debugging-port=${debugPort}`, `--user-data-dir=${profile}`, '/usr/lib/ming-tea/app-chat',
  ], {detached: true, env, stdio: ['ignore', 'pipe', 'pipe']});
  child.stdout.pipe(log); child.stderr.pipe(log); child.once('exit', () => log.end());
  return child;
}

async function evaluate(debugPort, expression) {
  const deadline = Date.now() + 45_000;
  let lastError;
  while (Date.now() < deadline) {
    try {
      const pages = await (await fetch(`http://127.0.0.1:${debugPort}/json/list`)).json();
      const page = pages.find(item => item.url === 'ming-chat://ui/index.html');
      if (!page) throw new Error('Ming Tea renderer has not started');
      const socket = new WebSocket(page.webSocketDebuggerUrl);
      await new Promise((resolveOpen, reject) => { socket.addEventListener('open', resolveOpen, {once: true}); socket.addEventListener('error', reject, {once: true}); });
      const value = await new Promise((resolveValue, reject) => {
        const timeout = setTimeout(() => reject(new Error('Ming Tea IPC timed out')), 30_000);
        socket.addEventListener('message', event => {
          const message = JSON.parse(event.data); if (message.id !== 1) return;
          clearTimeout(timeout); socket.close();
          if (message.error || message.result.exceptionDetails) reject(new Error(JSON.stringify(message.error || message.result.exceptionDetails)));
          else resolveValue(message.result.result.value);
        });
        socket.send(JSON.stringify({id: 1, method: 'Runtime.evaluate', params: {expression: `(async () => { while (!window.mingChat) await new Promise(r => setTimeout(r, 100)); return await (${expression}); })()`, awaitPromise: true, returnByValue: true}}));
      });
      return value;
    } catch (error) { lastError = error; await delay(250); }
  }
  throw lastError || new Error('Ming Tea renderer did not start');
}

async function stopApp(child) {
  if (!child || child.exitCode !== null || child.signalCode !== null) return;
  try { process.kill(-child.pid, 'SIGTERM'); } catch { child.kill('SIGTERM'); }
  await Promise.race([new Promise(resolveExit => child.once('exit', resolveExit)), delay(5_000)]);
  if (child.exitCode === null && child.signalCode === null) {
    try { process.kill(-child.pid, 'SIGKILL'); } catch { child.kill('SIGKILL'); }
  }
}

async function reservePort() {
  const {createServer: createTcpServer} = await import('node:net');
  const probe = createTcpServer();
  await new Promise((resolveListen, reject) => probe.listen(0, '127.0.0.1', resolveListen).once('error', reject));
  const value = probe.address().port;
  await new Promise(resolveClose => probe.close(resolveClose));
  return value;
}

if (import.meta.url === pathToFileURL(resolve(process.argv[1] || '')).href) await main();
