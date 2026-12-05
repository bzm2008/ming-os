import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import { once } from 'node:events';
import { createReadStream, createWriteStream } from 'node:fs';
import { mkdir, readFile, stat, writeFile } from 'node:fs/promises';
import { createServer } from 'node:https';
import { join, resolve } from 'node:path';
import { setTimeout as delay } from 'node:timers/promises';
import { pathToFileURL } from 'node:url';

assert.equal(process.platform, 'win32');
assert.equal(process.arch, 'x64');
const root = resolve(process.argv[2]);
const evidence = join(root, 'evidence');
const oldVersion = '26.4.2';
const newVersion = '26.4.3';
const installed = join(process.env.LOCALAPPDATA, 'Programs', 'Ming Tea');
const agent = join(installed, 'apps', 'ming-agent');
const app = join(agent, 'app-chat');
const electron = join(agent, 'app-editor', 'node_modules', 'electron', 'dist', 'electron.exe');
const installer = version => join(root, 'packages', version, 'Ming-Tea-' + version + '-windows-x86_64-setup.exe');
const temp = join(root, 'downloads');
const tls = {key: await readFile(join(root, 'tls-key.pem')), cert: await readFile(join(root, 'tls-cert.pem'))};
const report = { oldVersion, newVersion, platform: process.platform, arch: process.arch };
let manifest;
const server = createServer(tls, (request, response) => {
  if (request.url === '/latest.json' && manifest) {
    response.writeHead(200, {'content-type': 'application/json'}).end(manifest);
  } else if (request.url === '/Ming-Tea-setup.exe') {
    const stream = createReadStream(installer(newVersion));
    stream.on('error', error => response.destroy(error));
    stream.pipe(response);
  } else {
    response.writeHead(503).end();
  }
});

const children = new Set();
function start(command, args, options = {}) {
  const child = spawn(command, args, {stdio: ['ignore', 'pipe', 'pipe'], ...options});
  children.add(child);
  const ended = once(child, 'exit').then(([code, signal]) => {
    assert.equal(code, 0, command + ' exited with ' + (signal ?? code));
  }).finally(() => children.delete(child));
  void ended.catch(() => {});
  return {child, ended};
}

async function launch(version, env) {
  const running = start(electron, [app, '--remote-debugging-address=127.0.0.1', '--remote-debugging-port=0',
    '--user-data-dir=' + join(root, 'profile-' + version)], {env});
  const log = createWriteStream(join(evidence, 'electron-' + version + '.log'));
  running.child.stdout.pipe(log, {end: false});
  running.child.stderr.pipe(log, {end: false});
  running.child.once('close', () => log.end());
  const portFile = join(root, 'profile-' + version, 'DevToolsActivePort');
  for (let attempt = 0; attempt < 150; attempt++) {
    if (running.child.exitCode !== null) throw new Error('Electron exited before loading the desktop UI.');
    try {
      const port = Number((await readFile(portFile, 'utf8')).split('\n')[0]);
      const pages = await (await fetch('http://127.0.0.1:' + port + '/json/list')).json();
      const page = pages.find(entry => entry.url === 'ming-chat://ui/index.html');
      if (page) return {...running, port, debuggerUrl: page.webSocketDebuggerUrl};
    } catch {}
    await delay(200);
  }
  throw new Error('Desktop UI did not load on ' + version);
}

async function cdp(url, method, params = {}, closing = false) {
  const socket = new WebSocket(url);
  try {
    const signal = AbortSignal.timeout(30_000);
    await once(socket, 'open', {signal});
    const reply = once(socket, closing ? 'close' : 'message', {signal});
    socket.send(JSON.stringify({id: 1, method, params}));
    const [event] = await reply;
    if (closing) return;
    const result = JSON.parse(event.data);
    if (result.error || result.result.exceptionDetails) {
      throw new Error(JSON.stringify(result.error ?? result.result.exceptionDetails));
    }
    return result.result.result.value;
  } finally {
    socket.close();
  }
}

const evaluate = (desktop, expression) => cdp(desktop.debuggerUrl, 'Runtime.evaluate', {
  expression: `(async () => {
    const deadline = Date.now() + 20_000;
    while (!window.mingChat && Date.now() < deadline) {
      await new Promise(resolve => setTimeout(resolve, 100));
    }
    if (!window.mingChat) throw new Error('Ming Tea preload API did not initialize');
    return await (${expression});
  })()`,
  awaitPromise: true,
  returnByValue: true,
});

async function closeDesktop(desktop) {
  const {webSocketDebuggerUrl} = await (await fetch('http://127.0.0.1:' + desktop.port + '/json/version')).json();
  await cdp(webSocketDebuggerUrl, 'Browser.close', {}, true);
  await desktop.ended;
}

await mkdir(temp, {recursive: true});
try {
  server.listen(0, '127.0.0.1');
  await once(server, 'listening');
  const base = 'https://127.0.0.1:' + server.address().port;
  const urls = base + '/unavailable,' + base + '/latest.json';
  const env = {...process.env, MING_TEA_UPDATE_URLS: urls,
    MING_AGENT_STATE_DIR: join(process.env.LOCALAPPDATA, 'Ming-Tea-OTA-QA'),
    MING_AGENT_BUNDLED_NODE: join(agent, 'bin', 'node.exe'), MING_AGENT_BUNDLED_ELECTRON: electron};
  const spec = join(root, 'spec.json');
  const latest = join(root, 'latest.json');
  const keyAcl = start('icacls.exe', [join(root, 'signing-key.pem'), '/inheritance:r', '/grant:r',
    process.env.USERNAME + ':(R)'], {stdio: 'inherit'});
  await keyAcl.ended;
  await writeFile(spec, JSON.stringify({version: newVersion, platforms: {'windows-x86_64': {
    file: installer(newVersion), url: base + '/Ming-Tea-setup.exe',
  }}}));
  await start(process.execPath, [join(import.meta.dirname, 'create-release-manifest.mjs'), spec, latest], {
    env: {...env, MING_TEA_RELEASE_SIGNING_KEY_FILE: join(root, 'signing-key.pem')}, stdio: 'inherit',
  }).ended;
  manifest = await readFile(latest);
  await writeFile(join(evidence, 'latest.json'), manifest);
  await writeFile(join(evidence, 'signing-public.pem'), await readFile(join(root, 'signing-public.pem')));

  await start(installer(oldVersion), ['/S']).ended;
  const oldDesktop = await launch(oldVersion, env);
  const before = await evaluate(oldDesktop, '(async () => ({session: await mingChat.createSession(), update: await mingChat.checkUpdate()}))()');
  report.before = before;
  assert.equal(before.update.status, 'update_available');
  assert.equal(before.update.currentVersion, oldVersion);
  assert.equal(before.update.latestVersion, newVersion);
  assert.equal(before.update.fallbackUsed, true);
  assert.equal(before.update.target, 'windows-x86_64');

  // Use the updater from the installed old version to verify the actual installer bytes before handoff.
  const {checkMingUpdate, downloadMingUpdate, installerArguments} = await import(pathToFileURL(join(app, 'ming-update.mjs')));
  const update = await checkMingUpdate({currentVersion: oldVersion, env});
  assert.deepEqual(update, before.update);
  const downloaded = await downloadMingUpdate(update, temp);
  report.verifiedDownload = {bytes: (await stat(downloaded)).size, sha256: update.sha256};
  const upgrade = start(downloaded, ['/S', ...installerArguments(update.target, oldDesktop.child.pid)]);
  await once(upgrade.child, 'spawn');
  await delay(1500);
  assert.equal(upgrade.child.exitCode, null, 'Installer completed before the old desktop exited');
  assert.equal(JSON.parse(await readFile(join(app, 'package.json'), 'utf8')).version, oldVersion);
  await closeDesktop(oldDesktop);
  await upgrade.ended;
  report.installerExitCode = 0;

  const newDesktop = await launch(newVersion, env);
  const after = await evaluate(newDesktop, '(async () => ({sessions: await mingChat.listSessions(), session: await mingChat.openSession(' +
    JSON.stringify(before.session.id) + '), update: await mingChat.checkUpdate()}))()');
  report.after = after;
  assert.equal(after.update.currentVersion, newVersion);
  assert.equal(after.update.status, 'up_to_date');
  assert.equal(after.session.sessionId, before.session.id);
  assert.ok(after.sessions.some(session => session.id === before.session.id && session.title === before.session.title));
  await closeDesktop(newDesktop);
  report.passed = true;
} catch (error) {
  report.error = error.stack;
  throw error;
} finally {
  for (const child of children) child.kill();
  server.closeAllConnections();
  server.close();
  await writeFile(join(evidence, 'windows-ota.json'), JSON.stringify(report, null, 2) + '\n');
}
