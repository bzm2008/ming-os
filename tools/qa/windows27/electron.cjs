/* Exercise an already installed, sandboxed Electron. No downloads or URL access. */
'use strict';
const {app, BrowserWindow, session} = require('electron');
const custom = process.argv.includes('--ming-custom-window');
app.enableSandbox();
app.whenReady().then(async () => {
  session.defaultSession.webRequest.onBeforeRequest({urls: ['http://*/*', 'https://*/*']},
    (_, done) => done({cancel: true}));
  const title = custom ? 'Window27-electron-custom' : 'Window27-electron';
  const win = new BrowserWindow({width: 520, height: 340, x: 208, y: 160,
    title, frame: !custom, autoHideMenuBar: true, show: false,
    webPreferences: {nodeIntegration: false, contextIsolation: true, sandbox: true}});
  const body = '<!doctype html><meta charset="utf-8"><title>' + title + '</title>' +
    '<style>body{margin:0;font:18px sans-serif;color:#153b34}header{padding:14px;background:#e8f6f1;-webkit-app-region:drag}p{margin:28px}</style>' +
    (custom ? '<header>青岚流光 · 自绘标题栏</header>' : '') + '<p>Electron · 本地测试文档</p>';
  await win.loadURL('data:text/html;charset=utf-8,' + encodeURIComponent(body));
  win.show();
});
app.on('window-all-closed', () => app.quit());
