import {randomUUID} from 'node:crypto';
import {setTimeout as delay} from 'node:timers/promises';

// Runs in Chromium's isolated world. References retain the actual node, never a selector from the model.
function pageOperation(origin, command) {
  if (location.origin !== origin || !document.body) return {error:'页面尚未就绪。'};
  const {action, item, text, direction} = command;
  if (location.href.length > 4096) return {error:'页面地址过长，无法绑定控件。'};
  const concise = value => (value || '').replace(/\s+/g, ' ').trim().slice(0, 120);
  function describe(node) {
    if (!(node instanceof HTMLElement) || !node.isConnected || node.matches(':disabled,[aria-disabled=true]') ||
        node.closest('[hidden],[inert],[aria-hidden=true]') || !node.checkVisibility({visibilityProperty:true, opacityProperty:true})) return;
    const rect = node.getBoundingClientRect();
    if (!rect.width || !rect.height || rect.bottom <= 0 || rect.top >= innerHeight || rect.right <= 0 || rect.left >= innerWidth) return;
    const role = concise(node.getAttribute('role') || node.type || node.localName);
    const label = concise(node.getAttribute('aria-label') || node.labels?.[0]?.innerText || node.innerText ||
      node.placeholder || node.title || (node.type === 'submit' && node.value) || node.name || node.id);
    if (!label) return;
    const entry = node.matches('textarea,input') && !['checkbox','radio','submit','button'].includes(node.type);
    if (entry && (node.readOnly || !['text','search','textarea','url','email','number','tel'].includes(node.type) ||
        /pass(word|code)?|secret|token|otp|one-time|cc-|cvc|cvv|验证码|密码|银行卡/i.test([node.autocomplete,node.id,node.name,label].join(' ')))) return;
    if (node.form && (node.form.action.length > 1200 || !node.form.action.startsWith(origin + '/'))) return;
    if (node instanceof HTMLAnchorElement && (node.href.length > 1200 || !node.href.startsWith(origin + '/') || node.hasAttribute('download') || node.target === '_blank')) return;
    return {role, label, action:entry ? 'fill' : 'click', checked:node.matches('input[type=checkbox],input[type=radio]') ? node.checked : undefined,
      destination:node.href || node.form?.action || '', page:location.href};
  }
  if (action === 'click' || action === 'fill') {
    const node = globalThis.mingNodes?.get(item.key);
    const live = describe(node);
    if (!live || live.action !== action || live.role !== item.role || live.label !== item.label || live.page !== item.page ||
        live.destination !== item.destination || live.checked !== item.checked) return {error:'控件已变化，操作已取消。'};
    globalThis.mingNodes.clear();
    if (action === 'click') node.click();
    else {
      node.value = text;
      node.dispatchEvent(new Event('input', {bubbles:true}));
      node.dispatchEvent(new Event('change', {bubbles:true}));
      if (node.value !== text) return {error:'无法确认填写结果。'};
    }
    return {sent:true};
  }
  if (action === 'scroll') {
    window.scrollBy({top:(direction === 'up' ? -1 : 1) * innerHeight * 0.8, behavior:'instant'});
    return {sent:true};
  }
  const controls = [];
  globalThis.mingNodes = new Map();
  const nodes = document.querySelectorAll('a[href],button,input,textarea,[role=button],[role=link]');
  for (const node of nodes) {
    const info = describe(node);
    if (!info) continue;
    info.key = crypto.randomUUID();
    controls.push(info);
    globalThis.mingNodes.set(info.key, node);
    if (controls.length === 80) break;
  }
  const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  const range = document.createRange();
  let visible = '';
  let visited = 0;
  while (walker.nextNode() && ++visited <= 30000 && visible.length < 6000) {
    const node = walker.currentNode;
    if (!node.data.trim() || node.parentElement.closest('textarea,script,style,[hidden],[aria-hidden=true]')) continue;
    range.selectNode(node);
    const rect = range.getBoundingClientRect();
    if (rect.width && rect.height && rect.bottom > 0 && rect.top < innerHeight && rect.right > 0 && rect.left < innerWidth &&
        getComputedStyle(node.parentElement).visibility === 'visible') visible += node.data.trim().slice(0, 6000) + '\n';
  }
  return {title:document.title.slice(0,160), text:visible.slice(0,6000), controls,
    truncated:controls.length === 80 || visited > 30000 || visible.length >= 6000 || scrollY + innerHeight < document.documentElement.scrollHeight};
}

export function openWeb(url, signal, {BrowserWindow, session}) {
  const {origin} = new URL(url);
  const allowed = destination => {
    const parsed = URL.parse(destination);
    return parsed?.protocol === 'https:' && parsed.origin === origin && !parsed.username && !parsed.password;
  };
  const profile = session.fromPartition(`ming-computer-${randomUUID()}`, {cache:false});
  profile.setPermissionCheckHandler(() => false);
  profile.setPermissionRequestHandler((_contents, _permission, callback) => callback(false));
  profile.on('will-download', event => event.preventDefault());
  profile.webRequest.onBeforeRequest((request, done) => done({cancel:!allowed(request.url)}));
  const win = new BrowserWindow({show:false, width:1080, height:760, autoHideMenuBar:true,
    title:`铭荼 · ${origin}`, webPreferences:{session:profile, sandbox:true, contextIsolation:true, nodeIntegration:false,
      webviewTag:false, devTools:false, disableDialogs:true, webSecurity:true}});
  win.removeMenu();
  win.on('page-title-updated', event => event.preventDefault());
  const contents = win.webContents;
  contents.setWindowOpenHandler(() => ({action:'deny'}));
  contents.on('will-attach-webview', event => event.preventDefault());
  contents.on('login', event => event.preventDefault());
  for (const eventName of ['will-navigate','will-redirect','will-frame-navigate']) {
    contents.on(eventName, (event, destination) => {
      if (!allowed(event.url || destination)) event.preventDefault();
    });
  }
  function close() {
    if (!win.isDestroyed()) win.destroy();
  }
  win.once('closed', () => {
    signal.removeEventListener('abort', close);
    profile.webRequest.onBeforeRequest(null);
    void profile.clearStorageData().catch(() => {});
  });
  signal.addEventListener('abort', close, {once:true});
  let initial = true;
  async function evaluate(command) {
    if (win.isDestroyed() || !allowed(contents.getURL())) throw new Error('操作窗口已关闭或页面已离开授权站点。');
    const code = `(${pageOperation.toString()})(${JSON.stringify(origin)},${JSON.stringify(command)})`;
    const result = await contents.executeJavaScriptInIsolatedWorld(1001, [{code}]);
    if (result.error) throw new Error(result.error);
    return result;
  }
  return {close, async run(command, cancel) {
    if (initial) {
      initial = false;
      try { await win.loadURL(url); }
      catch { throw new Error('网页加载失败。独立窗口只允许在已授权的同一站点内访问。'); }
      if (!win.isDestroyed()) win.showInactive();
    }
    cancel.throwIfAborted();
    if (command.action !== 'inspect') {
      await evaluate(command);
      await delay(300, undefined, {signal:cancel});
    }
    while (!win.isDestroyed() && contents.isLoadingMainFrame()) await delay(100, undefined, {signal:cancel});
    return evaluate({action:'inspect'});
  }};
}
