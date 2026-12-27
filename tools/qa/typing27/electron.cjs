/* Installed Electron runtime, local fixture only; no external navigation or renderer Node. */
'use strict';
const fs = require('node:fs');
const path = require('node:path');
const root = '/home/mingtester/.cache/ming-typing-vm/electron';
const sha = process.argv[2];
const uid = process.getuid();
const read = p => fs.readFileSync(p, 'utf8').trim();
const build = JSON.parse(read('/etc/ming-os-build.json'));
if (!/^[0-9a-f]{40}$/.test(sha) || build.source_commit !== sha ||
    build.version !== '27.0.0-rc.2' || build.profile !== 'vm-test' || build.release_eligible !== false ||
    build.architecture !== 'amd64' || uid < 1000 || uid >= 60000 || process.geteuid() !== uid ||
    read('/sys/class/dmi/id/sys_vendor') !== 'QEMU' || read('/sys/class/dmi/id/product_name') !== 'MingQATyping' ||
    fs.readdirSync('/sys/class/net').join() !== 'lo' || fs.existsSync('/run/live/medium') ||
    read('/etc/ming-ota-slot') !== 'A' || fs.statSync(root).uid !== uid || fs.realpathSync(root) !== root) {
  process.exit(1);
}
const {app, BrowserWindow, session} = require('electron');
app.setPath('userData', path.join(root, 'profile'));
app.enableSandbox();
app.whenReady().then(async () => {
  session.defaultSession.webRequest.onBeforeRequest({urls: ['http://*/*', 'https://*/*']},
    (_, done) => done({cancel: true}));
  session.defaultSession.setPermissionRequestHandler((_, _permission, done) => done(false));
  const win = new BrowserWindow({width: 580, height: 300, title: 'MingTyping-Electron', autoHideMenuBar: true,
    show: false, webPreferences: {nodeIntegration: false, contextIsolation: true, sandbox: true}});
  win.webContents.setWindowOpenHandler(() => ({action: 'deny'}));
  win.webContents.on('will-navigate', event => event.preventDefault());
  const html = '<!doctype html><meta charset="utf-8"><title>MingTyping-Electron</title>' +
    '<meta http-equiv="Content-Security-Policy" content="default-src &#39;none&#39;; style-src &#39;unsafe-inline&#39;">' +
    '<style>body{font:22px sans-serif;padding:20px;color:#173c32}textarea{font:20px sans-serif;width:95%;height:100px}</style>' +
    '<p>MING TYPING ELECTRON</p><textarea id="editor" autofocus aria-label="Synthetic document"></textarea>';
  await win.loadURL('data:text/html;charset=utf-8,' + encodeURIComponent(html));
  await win.webContents.executeJavaScript(`
    window.mingTypingComposing = false;
    const editor = document.querySelector('#editor');
    editor.addEventListener('compositionstart', () => { window.mingTypingComposing = true; });
    editor.addEventListener('compositionend', () => { window.mingTypingComposing = false; });
    true
  `);
  win.show();
  win.focus();
  const timer = setInterval(async () => {
    if (win.isDestroyed()) return;
    try {
      const state = await win.webContents.executeJavaScript(
        '({text:document.querySelector("#editor").value,focused:document.activeElement.id==="editor" && document.hasFocus(),composing:window.mingTypingComposing})');
      const tmp = path.join(root, 'state.tmp');
      fs.writeFileSync(tmp, JSON.stringify(state), {mode: 0o600});
      fs.renameSync(tmp, path.join(root, 'state.json'));
    } catch (_) { clearInterval(timer); app.exit(1); }
  }, 110);
  win.on('closed', () => clearInterval(timer));
});
app.on('window-all-closed', () => app.quit());
