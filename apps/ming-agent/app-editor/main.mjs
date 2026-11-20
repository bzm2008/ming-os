import { app, BrowserWindow, dialog, ipcMain, protocol, session, WebContentsView } from 'electron';
import { randomUUID } from 'node:crypto';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { editApp, readApp, validateCode } from '../lib/apps.mjs';
import { injectPreviewShim } from './preview-client.mjs';
import { appHeaders, appOrigin, appRoute, bridgeRoute, previewOrigin, shellPage, shellRoute } from './preview-security.mjs';

const appId = process.argv.at(-1);
const editorOrigin = 'ming-editor://ui';
const editorUrl = `${editorOrigin}/index.html`;
const protocolRoute = `${previewOrigin}/preview-protocol.mjs`;
const toolbarHeight = 80;
const webPreferences = { sandbox: true, contextIsolation: true, nodeIntegration: false, webviewTag: false, devTools: false };
const jsHeaders = { 'Content-Type': 'text/javascript; charset=utf-8', 'X-Content-Type-Options': 'nosniff' };
const shellHeaders = {
  ...appHeaders,
  'Content-Security-Policy': `default-src 'none'; script-src 'self'; style-src 'unsafe-inline'; frame-src ${appOrigin}; base-uri 'none'; form-action 'none'`,
};

protocol.registerSchemesAsPrivileged(['ming-editor', 'ming-preview'].map((scheme) => ({
  scheme, privileges: { standard: true, secure: true, supportFetchAPI: true },
})));

function editorAsset({ url, method }) {
  const { pathname, search, hash } = new URL(url);
  if (method !== 'GET' || search || hash || url !== `${editorOrigin}${pathname}` ||
      !/^\/(index\.html|editor\.css|dist\/(editor-ui\.(js|css)|editor\.worker\.js|[\w-]+\.ttf))$/.test(pathname)) {
    return new Response(null, { status: 404 });
  }
  const contentTypes = { html: 'text/html; charset=utf-8', css: 'text/css; charset=utf-8', js: 'text/javascript', ttf: 'font/ttf' };
  try {
    const data = readFileSync(new URL(`.${pathname}`, import.meta.url));
    return new Response(data, { headers: { 'Content-Type': contentTypes[pathname.split('.').at(-1)] } });
  } catch { return new Response(null, { status: 404 }); }
}

function browserGuards(contents, allowsNavigation = () => false) {
  contents.setWindowOpenHandler(() => ({ action: 'deny' }));
  contents.on('will-attach-webview', (event) => event.preventDefault());
  contents.on('will-redirect', (event) => event.preventDefault());
  contents.on('will-frame-navigate', (event) => {
    if (!allowsNavigation(event)) event.preventDefault();
  });
}

async function createWindow() {
  const previewSession = session.fromPartition(`ming-preview-${randomUUID()}`);
  const editorSession = session.fromPartition(`ming-editor-${randomUUID()}`);
  editorSession.protocol.handle('ming-editor', editorAsset);
  await previewSession.setProxy({ mode: 'fixed_servers', proxyRules: 'http://127.0.0.1:9', proxyBypassRules: '<-loopback>' });
  const bridge = readFileSync(new URL('./preview-bridge.mjs', import.meta.url), 'utf8');
  const messageProtocol = readFileSync(new URL('./preview-protocol.mjs', import.meta.url), 'utf8');
  let code = '';
  let version = randomUUID();
  let preview;
  let frameNavigationAllowed = false;
  let disabled = false;

  previewSession.setPermissionCheckHandler(() => false);
  previewSession.setPermissionRequestHandler((_contents, _permission, callback) => callback(false));
  previewSession.setDevicePermissionHandler(() => false);
  previewSession.on('will-download', (event) => event.preventDefault());
  previewSession.webRequest.onBeforeRequest((request, callback) => {
    callback({ cancel: ![shellRoute(version), appRoute(version), bridgeRoute, protocolRoute].includes(request.url) });
  });
  previewSession.protocol.handle('ming-preview', ({ url, method }) => {
    if (method === 'GET') {
      if (url === shellRoute(version)) return new Response(shellPage(version), { headers: shellHeaders });
      if (url === appRoute(version)) {
        let html = code;
        try { html = injectPreviewShim(code); }
        catch (error) { console.error('Ming preview: could not install the client shim.', error); }
        return new Response(html, { headers: appHeaders });
      }
      if (url === bridgeRoute) return new Response(bridge, { headers: jsHeaders });
      if (url === protocolRoute) return new Response(messageProtocol, { headers: jsHeaders });
    }
    return new Response(null, { status: 404 });
  });

  const window = new BrowserWindow({ width: 1280, height: 820, minWidth: 720, minHeight: 460, backgroundColor: '#131b1d',
    webPreferences: { ...webPreferences, session: editorSession, preload: fileURLToPath(new URL('./preload.cjs', import.meta.url)) } });
  window.removeMenu();
  browserGuards(window.webContents);

  function layout() {
    if (!preview) return;
    const [width, height] = window.getContentSize();
    const split = Math.floor(width / 2);
    preview.setBounds({ x: split + 1, y: toolbarHeight, width: width - split - 1, height: Math.max(1, height - toolbarHeight) });
  }

  function removePreview(crash = false) {
    if (!preview) return;
    const { webContents } = preview;
    window.contentView.removeChildView(preview);
    preview = undefined;
    if (webContents.isDestroyed()) return;
    if (crash && !webContents.isCrashed()) webContents.forcefullyCrashRenderer();
    webContents.close({ waitForBeforeUnload: false });
  }

  function showPreview(source) {
    code = validateCode(source);
    if (disabled) return false;
    if (!preview) {
      const view = new WebContentsView({ webPreferences: { ...webPreferences, session: previewSession, disableDialogs: true } });
      view.webContents.setWebRTCIPHandlingPolicy('disable_non_proxied_udp');
      browserGuards(view.webContents, (event) => {
        if (!frameNavigationAllowed || event.isMainFrame || event.url !== appRoute(version) ||
            event.initiator?.url !== shellRoute(version)) return false;
        frameNavigationAllowed = false;
        return true;
      });
      const fail = () => {
        if (preview !== view) return;
        disabled = true;
        window.webContents.send('editor:preview-stopped');
        setImmediate(() => { if (preview === view) removePreview(true); });
      };
      view.webContents.on('render-process-gone', fail);
      view.webContents.on('unresponsive', fail);
      preview = view;
      window.contentView.addChildView(view);
      layout();
    }
    version = randomUUID();
    frameNavigationAllowed = true;
    const latest = version;
    const contents = preview.webContents;
    return contents.loadURL(shellRoute(latest)).then(() => !disabled, () => {
      if (latest !== version || preview?.webContents !== contents) return !disabled;
      disabled = true;
      removePreview(true);
      return false;
    });
  }

  function register(channel, handler) {
    ipcMain.handle(channel, (event, ...args) => {
      if (event.sender !== window.webContents || event.senderFrame !== window.webContents.mainFrame ||
          event.senderFrame.url !== editorUrl) throw new Error('Editor IPC denied.');
      return handler(...args);
    });
  }
  register('editor:read', () => ({ app_id: appId, ...readApp(appId) }));
  register('editor:save', (source, revision) => {
    if (typeof revision !== 'string' || !/^[a-f0-9]{64}$/.test(revision)) throw new Error('Invalid editor revision.');
    return editApp(appId, source, revision);
  });
  register('editor:preview', showPreview);
  register('editor:reset-preview', (source) => {
    validateCode(source);
    removePreview(true);
    disabled = false;
    return showPreview(source);
  });

  window.on('resize', layout);
  window.on('close', () => removePreview(true));
  return window.loadURL(editorUrl);
}

app.whenReady().then(() => {
  if (process.getuid() === 0 || process.env.ELECTRON_DISABLE_SANDBOX || app.commandLine.hasSwitch('no-sandbox')) {
    throw new Error('Run the editor as a regular user with the Electron sandbox enabled.');
  }
  readApp(appId);
  return createWindow();
}).catch((error) => {
  dialog.showErrorBox('Ming App Editor', error.message);
  app.quit();
});
app.on('window-all-closed', () => app.quit());
