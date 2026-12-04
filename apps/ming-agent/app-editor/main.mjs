import { app, BrowserWindow, dialog, ipcMain, protocol, session, WebContentsView } from 'electron';
import { randomUUID } from 'node:crypto';
import { readFileSync, writeSync } from 'node:fs';
import { readFile, stat } from 'node:fs/promises';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { editApp, readApp, readAppData, validateCode, writeAppData } from '../lib/apps.mjs';
import { checkEditorAssets, editorStartupTimeout, managedLaunchFlag } from './launch.mjs';
import { injectPreviewShim } from './preview-client.mjs';
import { previewProtocolVersion } from './preview-protocol.mjs';
import { appHeaders, appOrigin, appRoute, bridgeRoute, previewOrigin, shellPage, shellRoute } from './preview-security.mjs';

const appId = process.argv.at(-1);
const managedLaunch = process.argv.at(-2) === managedLaunchFlag;
const selfTestIndex = process.argv.indexOf('--self-test-preview', 1);
const selfTest = selfTestIndex !== -1;
const selfTestStarted = selfTest ? performance.now() : undefined;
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

let testTimeout;
if (selfTest) {
  testTimeout = setTimeout(() => finishSelfTest({ ok: false, error: 'Preview self-test exceeded 30 seconds.' }), 30_000);
  app.disableHardwareAcceleration();
  app.commandLine.appendSwitch('disable-background-networking');
  if (process.platform === 'darwin') app.setActivationPolicy('accessory');
}

function finishSelfTest(report) {
  clearTimeout(testTimeout);
  writeSync(process.stdout.fd, `${JSON.stringify(report)}\n`);
  app.exit(report.ok ? 0 : 1);
}

function notifyLauncher(result) {
  if (managedLaunch) writeSync(3, `${JSON.stringify({ appId, ...result })}\n`);
}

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
  if (selfTest) editorSession.webRequest.onBeforeRequest(({ url }, callback) => {
    callback({ cancel: !url.startsWith(`${editorOrigin}/`) });
  });
  await previewSession.setProxy({ mode: 'fixed_servers', proxyRules: 'http://127.0.0.1:9', proxyBypassRules: '<-loopback>' });
  const bridge = readFileSync(new URL('./preview-bridge.mjs', import.meta.url), 'utf8');
  const messageProtocol = readFileSync(new URL('./preview-protocol.mjs', import.meta.url), 'utf8');
  let code = '';
  let version = randomUUID();
  let preview;
  let frameNavigationAllowed = false;
  let disabled = false;
  const firstPreview = Promise.withResolvers();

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
    show: false, ...(selfTest ? { focusable: false } : {}),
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
      const view = new WebContentsView({ webPreferences: { ...webPreferences, session: previewSession, disableDialogs: true,
        preload: fileURLToPath(new URL('./preview-preload.cjs', import.meta.url)) } });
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
        if (!selfTest) firstPreview.reject(new Error('Ming App Editor preview renderer stopped during startup.'));
        window.webContents.send('editor:preview-stopped');
        setImmediate(() => { if (preview === view) removePreview(true); });
      };
      view.webContents.on('preload-error', (_event, _path, error) => {
        if (!selfTest && preview === view) firstPreview.reject(error);
      });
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
  function isPreviewShell(event) {
    const contents = preview?.webContents;
    return contents && event.sender === contents && event.senderFrame === contents.mainFrame &&
      event.senderFrame.url === shellRoute(version);
  }
  ipcMain.on('preview:ready', (event) => {
    if (!selfTest && isPreviewShell(event) &&
        event.senderFrame.frames.some((frame) => frame.url === appRoute(version))) firstPreview.resolve();
  });
  ipcMain.handle('preview:storage', (event, method, data) => {
    if (selfTest || !isPreviewShell(event)) throw new Error('Preview storage is unavailable.');
    try {
      if (method === 'storage.get' && data === undefined) return readAppData(appId);
      if (method === 'storage.set') return writeAppData(appId, data);
      throw new Error('Unsupported preview storage request.');
    } catch (error) {
      if (error.code) throw new Error('Could not access app preview data.');
      throw error;
    }
  });
  register('editor:read', () => ({ app_id: appId, ...readApp(appId) }));
  register('editor:save', (source, revision) => {
    if (typeof revision !== 'string' || !/^[a-f0-9]{64}$/.test(revision)) throw new Error('Invalid editor revision.');
    return editApp(appId, source, revision);
  });
  register('editor:preview', async (source) => {
    try {
      const live = await showPreview(source);
      if (!live) firstPreview.reject(new Error('Ming App Editor could not load the initial preview.'));
      return live;
    } catch (error) {
      firstPreview.reject(error);
      throw error;
    }
  });
  register('editor:reset-preview', (source) => {
    validateCode(source);
    removePreview(true);
    disabled = false;
    return showPreview(source);
  });

  window.on('resize', layout);
  window.on('close', () => removePreview(true));
  if (!selfTest) {
    const painted = Promise.withResolvers();
    const contents = window.webContents;
    const failed = Promise.withResolvers();
    const timer = setTimeout(() => failed.reject(new Error('Ming App Editor startup timed out.')), editorStartupTimeout);
    const onClosed = () => failed.reject(new Error('Ming App Editor closed before it was ready.'));
    const onGone = (_event, details) => failed.reject(new Error(`Editor renderer stopped: ${details.reason}.`));
    const onPreloadError = (_event, _path, error) => failed.reject(error);
    const onConsole = ({ level, message, sourceId }) => {
      if (level === 'error' && sourceId?.startsWith(`${editorOrigin}/`)) failed.reject(new Error(message));
    };
    window.once('ready-to-show', painted.resolve);
    window.once('closed', onClosed);
    contents.once('render-process-gone', onGone);
    contents.once('preload-error', onPreloadError);
    contents.on('console-message', onConsole);
    try {
      await Promise.race([
        Promise.all([window.loadURL(editorUrl), painted.promise, firstPreview.promise]),
        failed.promise,
      ]);
      window.show();
    } finally {
      clearTimeout(timer);
      window.off('ready-to-show', painted.resolve);
      window.off('closed', onClosed);
      contents.off('render-process-gone', onGone);
      contents.off('preload-error', onPreloadError);
      contents.off('console-message', onConsole);
    }
  }
  return { showPreview, getAppFrame: () => preview?.webContents.mainFrame.frames.find((frame) => frame.url === appRoute(version)),
    getPreviewContents: () => preview?.webContents };
}

async function runPreviewSelfTest() {
  const directory = process.argv[selfTestIndex + 1];
  if (!directory || directory.startsWith('--')) throw new Error('Usage: --self-test-preview <app directory> [--invalid-preview-secret]');
  const path = join(directory, 'index.html');
  if (!(await stat(path)).isFile()) throw new Error('Preview self-test requires a regular index.html file.');
  const source = await readFile(path, 'utf8');
  const { showPreview, getAppFrame, getPreviewContents } = await createWindow();
  if (!await showPreview(source)) throw new Error('Could not load the preview webContents.');
  const frame = getAppFrame();
  if (!frame) throw new Error('Could not find the sandboxed preview iframe.');
  const result = await frame.executeJavaScript('window.mingHost.info()');
  if (result?.mode !== 'preview' || result.apiVersion !== previewProtocolVersion) {
    throw new Error('Preview returned an unexpected host.info result.');
  }
  if (process.argv.includes('--invalid-preview-secret', selfTestIndex + 2)) {
    const contents = getPreviewContents();
    const rejection = new Promise((resolve) => {
      contents.on('console-message', ({ sourceId, message }) => {
        if (sourceId === bridgeRoute && message === 'Ming preview: rejected an unauthenticated or invalid v2 message.') resolve();
      });
    });
    await frame.executeJavaScript(`window.parent.postMessage({ type: 'ming:request',
      version: ${previewProtocolVersion}, id: 'missing-secret', method: 'host.info' }, '*')`);
    await rejection;
    return { ok: false, error: 'Preview rejected a request without a frame secret.' };
  }
  return { ok: true, result, elapsedMs: Math.round(performance.now() - selfTestStarted) };
}

app.whenReady().then(() => {
  if (process.getuid?.() === 0 || process.env.ELECTRON_DISABLE_SANDBOX || app.commandLine.hasSwitch('no-sandbox')) {
    throw new Error('Run the editor as a regular user with the Electron sandbox enabled.');
  }
  if (selfTest) return runPreviewSelfTest().then(finishSelfTest);
  checkEditorAssets();
  readApp(appId);
  return createWindow().then(() => notifyLauncher({ ready: true }));
}).catch((error) => {
  if (selfTest) return finishSelfTest({ ok: false, error: error.message });
  if (managedLaunch) {
    try { notifyLauncher({ error: error.message.slice(0, 500) }); } catch {}
  } else {
    dialog.showErrorBox('Ming App Editor', error.message);
  }
  app.exit(1);
});
app.on('window-all-closed', () => app.quit());
