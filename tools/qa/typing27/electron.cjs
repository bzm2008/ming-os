/* Installed Electron runtime, local fixture only; no external navigation or renderer Node. */
'use strict';
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const root = '/home/mingtester/.cache/ming-typing-vm/electron';
const script = '/usr/local/lib/ming-qa-typing/electron.cjs';
const uid = process.getuid();
const read = p => fs.readFileSync(p, 'utf8').trim();
const build = JSON.parse(read('/etc/ming-os-build.json'));
const user = os.userInfo();
// Refuse before writing even diagnostics unless this is the fresh dedicated
// VM test user's private fixture. No user profile is opened by this process.
if (build.version !== '27.0.0-rc.3' || build.profile !== 'beta-candidate' || build.release_eligible !== true ||
    build.architecture !== 'amd64' || !/^[0-9a-f]{40}$/.test(build.source_commit) ||
    uid < 1000 || uid >= 60000 || process.geteuid() !== uid || user.username !== 'mingtester' ||
    user.homedir !== '/home/mingtester' || process.env.HOME !== user.homedir ||
    read('/sys/class/dmi/id/sys_vendor') !== 'QEMU' || read('/sys/class/dmi/id/product_name') !== 'MingQATyping' ||
    fs.readdirSync('/sys/class/net').join() !== 'lo' || fs.existsSync('/run/live/medium') ||
    read('/proc/cmdline').split(/\s+/).includes('boot=live') || read('/etc/ming-ota-slot') !== 'A' ||
    fs.statSync(root).uid !== uid || (fs.statSync(root).mode & 0o077) !== 0 || fs.realpathSync(root) !== root ||
    fs.realpathSync(script) !== script || fs.statSync(script).uid !== 0 || (fs.statSync(script).mode & 0o022) !== 0 ||
    !/^:[0-9]+(?:\.[0-9]+)?$/.test(process.env.DISPLAY || '') || process.env.WAYLAND_DISPLAY) {
  process.exit(1);
}
let stage = 'script_entered';
let failure = 'none';
function record(next, error = 'none') {
  stage = next;
  failure = error;
  const tmp = path.join(root, 'diagnostic.tmp');
  fs.writeFileSync(tmp, JSON.stringify({stage, failure}), {mode: 0o600});
  fs.renameSync(tmp, path.join(root, 'diagnostic.json'));
}
record('script_entered');
// Match the installed runtime's proven direct script entry sequence.
// Select the single plain source token independently of Electron's argv
// indexing. The launch sequence contains no extra Chromium switches.
const sourceArgs = process.argv.slice(1).filter(arg => /^[0-9a-f]{40}$/.test(arg));
const sha = sourceArgs.length === 1 ? sourceArgs[0] : '';
if (!/^[0-9a-f]{40}$/.test(sha)) {
  record(stage, 'source_argument');
  process.exit(1);
}
if (sha !== build.source_commit) {
  record(stage, 'source_mismatch');
  process.exit(1);
}
record('source_bound');
let app;
let BrowserWindow;
let session;
try {
  ({app, BrowserWindow, session} = require('electron'));
  record('runtime_loaded');
  const profile = path.join(root, 'profile');
  fs.mkdirSync(profile, {mode: 0o700});
  app.setPath('userData', profile);
  app.enableSandbox();
} catch (_) {
  record(stage, 'runtime_setup');
  process.exit(1);
}

function fail(kind) {
  if (failure === 'none') record(stage, kind);
  app.exit(1);
}
process.on('uncaughtException', () => fail('unexpected_exception'));
process.on('unhandledRejection', () => fail('unexpected_rejection'));

record('waiting_ready');
app.whenReady().then(async () => {
  record('app_ready');
  try {
    session.defaultSession.webRequest.onBeforeRequest({urls: ['http://*/*', 'https://*/*']},
      (_, done) => done({cancel: true}));
    session.defaultSession.setPermissionRequestHandler((_, _permission, done) => done(false));
  } catch (_) {
    fail('session_setup');
    return;
  }
  let win;
  try {
    win = new BrowserWindow({width: 580, height: 340, x: 208, y: 160, title: 'MingTyping-Electron',
      frame: true, autoHideMenuBar: true, show: false,
      webPreferences: {nodeIntegration: false, contextIsolation: true, sandbox: true}});
  } catch (_) {
    fail('window_creation');
    return;
  }
  record('window_created');
  win.webContents.setWindowOpenHandler(() => ({action: 'deny'}));
  win.webContents.on('will-navigate', event => event.preventDefault());
  win.webContents.on('did-fail-load', (_event, _code, _description, _url, isMainFrame) => {
    if (isMainFrame) fail('page_load');
  });
  win.webContents.on('render-process-gone', () => fail('renderer_gone'));
  const html = '<!doctype html><meta charset="utf-8"><title>MingTyping-Electron</title>' +
    '<meta http-equiv="Content-Security-Policy" content="default-src &#39;none&#39;; style-src &#39;unsafe-inline&#39;">' +
    '<style>body{font:22px sans-serif;padding:20px;color:#173c32}textarea{font:20px sans-serif;width:95%;height:100px}</style>' +
    '<p>MING TYPING ELECTRON</p><textarea id="editor" autofocus aria-label="Synthetic document"></textarea>';
  record('page_loading');
  try {
    await win.loadURL('data:text/html;charset=utf-8,' + encodeURIComponent(html));
  } catch (_) {
    fail('page_load');
    return;
  }
  if (failure !== 'none') return;
  record('page_loaded');
  try {
    const attached = await win.webContents.executeJavaScript(`
      window.mingTypingComposing = false;
      const editor = document.querySelector('#editor');
      editor.addEventListener('compositionstart', () => { window.mingTypingComposing = true; });
      editor.addEventListener('compositionend', () => { window.mingTypingComposing = false; });
      true
    `);
    if (attached !== true) throw new Error();
  } catch (_) {
    fail('page_script');
    return;
  }
  record('page_script_ready');
  win.show();
  win.focus();
  record('window_shown');
  let reading = false;
  const timer = setInterval(async () => {
    if (win.isDestroyed() || reading) return;
    reading = true;
    try {
      const state = await win.webContents.executeJavaScript(
        '({text:document.querySelector("#editor").value,focused:document.activeElement.id==="editor" && document.hasFocus(),composing:window.mingTypingComposing})');
      const tmp = path.join(root, 'state.tmp');
      fs.writeFileSync(tmp, JSON.stringify(state), {mode: 0o600});
      fs.renameSync(tmp, path.join(root, 'state.json'));
      if (stage !== 'state_ready') record('state_ready');
    } catch (_) {
      clearInterval(timer);
      fail('page_state');
    } finally {
      reading = false;
    }
  }, 110);
  win.on('closed', () => clearInterval(timer));
}, () => fail('ready_rejected'));
app.on('window-all-closed', () => app.quit());
