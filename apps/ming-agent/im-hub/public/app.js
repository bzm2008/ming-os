import { insertRecord, conversationRows, createConversationView, conversationPet } from './conversation-state.mjs';
import { mountPet } from './pet.mjs';
import { clientErrorMessage } from './error-utils.mjs';
import { matchNestedCorners } from './nested-corners.mjs';
import { normalizeHosts, hostLabel, routingSummary, hostsFailure, verifiedDesktopRelease, desktopHosts, cloudHostPlaceholder } from './hosts-state.mjs';

matchNestedCorners(document.documentElement, '.composer, .settings, .pet-card, .connection-card, .feed-preferences, .feed-unit, .collection-card, .starter-example, .goal-proposal, .goal-steps, .archive-dialog, .file-card');

const chatView = createConversationView();
const MAIN_SESSION_ID = 'main';
const MAIN_SESSION_TITLE = '与铭荼的对话';
const $ = id => document.getElementById(id);
const reducedMotion = window.matchMedia('(prefers-reduced-motion: reduce)');
const scrollBehavior = () => reducedMotion.matches ? 'auto' : 'smooth';
const shell = $('shell');
const pet = mountPet($('pet-slot'), {onLocate: ({taskId}) => {
  const target = [...document.querySelectorAll('.event')].find(item => item.dataset.taskId === taskId);
  target?.scrollIntoView({block: 'nearest', behavior: scrollBehavior()});
}, onOpenInspector: () => setInspector(true)});
const pageLabels = {chat: MAIN_SESSION_TITLE, feed: '资讯', ideas: '点子', goals: '目标', resources: '资源库'};
const scaOrigin = 'https://sca-hub.cn';
const deviceEndpoint = scaOrigin + '/api/ming-agent/auth/device';
const modelEndpoint = scaOrigin + '/api/dev-api/software-auto/v1';
const updateManifestUrl = 'https://sca-hub.cn/api/ming-tea/update';
const releasePublicKey = document.querySelector('meta[name="ming-release-public-key"]')?.content || '';
const androidDownloadUrl = document.querySelector('meta[name="ming-android-download"]')?.content || '/downloads/ming-assistant.apk';
let accountId;
let knownSessions = [{id: MAIN_SESSION_ID, title: MAIN_SESSION_TITLE}];
let activeSession = MAIN_SESSION_ID;
let messagesBySession = {};
let seqBySession = {};
// Only completed HTTP pages are safe resume points. Live events can skip a gap.
let historyCursors = {};
let outbox = {};
let workspace = {};
let page = 'chat';
let socket;
let scaToken;
let hubEndpoint;
let hubToken;
let hubTokenExpiresAt = 0;
let ticketRequest;
let loginDevice;
let loginPollTimer;
let reconnectTimer;
let refreshTimer;
let ticketTimer;
let reconnectAttempt = 0;
let connectionEpoch = 0;
let accountEpoch = 0;
let relayOnline = false;
let workspaceBusy = false;
let notice = '';
let creating = false;
let currentWorkspaceActionId;
let speech;
let pendingAttachments = [];
let sendingFiles;
const previews = new Map();
const visibleImages = new IntersectionObserver(entries => {
  for (const entry of entries) {
    if (!entry.isIntersecting) continue;
    visibleImages.unobserve(entry.target);
    entry.target.loadThumbnail();
  }
}, {rootMargin: '160px'});
let accountMetadata;
let accountRequest;
const modelRoles = [['main', '主模型', '按任务难度选择'], ['child', '子代理', '由主模型分派'], ['grandchild', '孙代理', '由子代理分派']];
const effortOptions = [['auto', 'Auto'], ['low', '低'], ['medium', '中'], ['high', '高']];
function restorePolicy(saved = {}) {
  return Object.fromEntries(modelRoles.map(([role]) => {
    const row = saved.policy?.[role];
    const model = row?.model ?? (role === 'main' && saved.selectedModel !== 'free' ? saved.selectedModel : undefined);
    const effort = effortOptions.some(([id]) => id === row?.effort) ? row.effort : 'auto';
    return [role, {model: typeof model === 'string' && model ? model : 'auto', effort}];
  }));
}
let policy = restorePolicy();
let archiveRequest;
let archiveSession;
let archiveCursor = 0;
let hostState = {state: 'unknown', defaultHostId: null, hosts: []};
let hostRequest = 0;
let hostSwitching = false;
let updateChecking = false;
let renderedPage;

function readJson(key, fallback) {
  try { return JSON.parse(localStorage.getItem(key)) ?? fallback; } catch { return fallback; }
}
function writeJson(key, value) {
  try { localStorage.setItem(key, JSON.stringify(value)); } catch { /* Offline caches are optional. */ }
}
function setLargeFont(large) {
  document.documentElement.classList.toggle('large-font', large);
  const toggle = $('font-toggle');
  if (toggle) toggle.setAttribute('aria-pressed', String(large));
  try { localStorage.setItem('ming.im.largeFont', String(large)); } catch { /* Ignore storage failures. */ }
}
function normalizeSessions(list) {
  const items = Array.isArray(list) ? list.filter(item => item && typeof item.id === 'string') : [];
  const mainEntry = items.find(item => item.id === MAIN_SESSION_ID);
  const rawTitle = typeof mainEntry?.title === 'string' ? mainEntry.title.trim() : '';
  const mainTitle = !rawTitle || ['新的对话', '新会话', '主会话', '主对话'].includes(rawTitle) ? MAIN_SESSION_TITLE : rawTitle;
  const mainSession = {...mainEntry, id: MAIN_SESSION_ID, title: mainTitle};
  const others = items.filter(item => item.id !== MAIN_SESSION_ID);
  return [mainSession, ...others];
}
function cacheKey() { return `ming.im.user.${encodeURIComponent(accountId)}`; }
let persistTimer;
function schedulePersist() {
  persistTimer ??= setTimeout(persist, 400);
}
function persist() {
  clearTimeout(persistTimer);
  persistTimer = undefined;
  if (!accountId) return;
  writeJson(cacheKey(), {sessions: knownSessions, activeSession: activeSession || MAIN_SESSION_ID, messages: messagesBySession, sequences: seqBySession, historyCursors, outbox, workspace, policy});
}
function restoreAccount(id) {
  if (accountId === id) return;
  if (accountId) {
    persist();
    cancelSpeech();
    sendingFiles?.abort();
    clearFilePreviews();
    $('archive-dialog').close();
    $('body').value = '';
  }
  pendingAttachments = [];
  renderAttachments();
  accountEpoch++;
  accountId = id;
  librarySearch = '';
  libraryFilter = feedFilter = 'all';
  topicExpanded = undefined;
  topicDraft = undefined;
  $('page-view').replaceChildren();
  const saved = readJson(cacheKey(), {});
  knownSessions = normalizeSessions(saved.sessions);
  activeSession = MAIN_SESSION_ID;
  messagesBySession = saved.messages && typeof saved.messages === 'object' ? saved.messages : {};
  seqBySession = saved.sequences && typeof saved.sequences === 'object' ? saved.sequences : {};
  historyCursors = saved.historyCursors && typeof saved.historyCursors === 'object' ? saved.historyCursors : {};
  outbox = saved.outbox && typeof saved.outbox === 'object' ? saved.outbox : {};
  workspace = saved.workspace && typeof saved.workspace === 'object' ? saved.workspace : {};
  policy = restorePolicy(saved);
  notice = '';
  currentWorkspaceActionId = undefined;
  hostState = {state: 'unknown', defaultHostId: null, hosts: []};
  hostRequest++;
  renderHosts();
  renderMessages();
  render();
}
function sessionMessages(id = activeSession || MAIN_SESSION_ID) { return messagesBySession[id] ||= []; }
function pendingMessages(id = activeSession || MAIN_SESSION_ID) { return outbox[id] ||= []; }
function node(tag, className, text) {
  const result = document.createElement(tag);
  if (className) result.className = className;
  if (text !== undefined) result.textContent = text;
  return result;
}
function button(text, action, className = 'small-button') {
  const result = node('button', className, text);
  result.type = 'button';
  result.addEventListener('click', action);
  return result;
}
function formatTime(value, date = false) {
  const instant = new Date(value);
  return Number.isFinite(instant.getTime()) ? new Intl.DateTimeFormat('zh-CN', date ? {month: 'long', day: 'numeric', hour: '2-digit', minute: '2-digit'} : {hour: '2-digit', minute: '2-digit'}).format(instant) : '';
}
function setConnectionState(text, online = false) {
  $('connection-label').textContent = text;
  $('connection-toggle').setAttribute('aria-label', `SCA 账户，${text}`);
  $('connection-dot').dataset.online = String(online);
  $('view-state').textContent = text;
  $('connection-card').replaceChildren(
    node('strong', '', text),
    node('p', '', online
      ? routingSummary(hostState).text
      : '登录 SCA 账户后自动连接主对话。')
  );
  updateComposer();
}
function onlineLabel() {
  if (hostState.state === 'ok') {
    const host = desktopHosts(hostState.hosts).find(item => item.id === hostState.defaultHostId);
    if (host) return host.online ? `${hostLabel(host, hostState.hosts)} 在线` : `已连接云端 · ${hostLabel(host, hostState.hosts)} 离线`;
    return '已连接云端 · 未选择桌面电脑';
  }
  return relayOnline ? '运行主机在线' : '已连接云端 · 等待运行主机';
}

function applyHosts(value, state = 'ok') {
  hostState = {state, ...normalizeHosts(value)};
  renderHosts();
  if (connected()) setConnectionState(onlineLabel(), true);
  else updateComposer();
}
async function refreshHosts() {
  if (!scaToken || !accountId) return;
  const request = ++hostRequest;
  const epoch = accountEpoch;
  try {
    const target = await ensureHubTicket();
    const response = await fetch(new URL('/api/hosts', target.endpoint), {
      headers: {Authorization: `Bearer ${target.token}`}, cache: 'no-store', redirect: 'error', signal: AbortSignal.timeout(10_000),
    });
    const value = await response.json().catch(() => ({}));
    if (request !== hostRequest || epoch !== accountEpoch) return;
    if (response.ok) { applyHosts(value); return; }
    if (response.status === 401) hubTokenExpiresAt = 0;
    const failure = hostsFailure(response.status, value);
    hostState = {...hostState, state: failure.state === 'ok' ? hostState.state : failure.state};
    renderHosts(failure.message);
  } catch {
    if (request !== hostRequest || epoch !== accountEpoch) return;
    hostState = {...hostState, state: 'offline'};
    renderHosts();
  }
  if (connected()) setConnectionState(onlineLabel(), true);
}
async function switchHost(hostId) {
  if (hostSwitching || hostId === hostState.defaultHostId || !desktopHosts(hostState.hosts).some(item => item.id === hostId)) return;
  hostSwitching = true;
  renderHosts('正在切换运行主机…');
  const epoch = accountEpoch;
  try {
    const target = await ensureHubTicket();
    const response = await fetch(new URL('/api/hosts', target.endpoint), {
      method: 'PUT', body: JSON.stringify({hostId}),
      headers: {Authorization: `Bearer ${target.token}`, 'content-type': 'application/json'},
      cache: 'no-store', redirect: 'error', signal: AbortSignal.timeout(10_000),
    });
    const value = await response.json().catch(() => ({}));
    if (epoch !== accountEpoch) return;
    hostSwitching = false;
    if (response.ok) {
      applyHosts(value);
      const host = hostState.hosts.find(item => item.id === hostState.defaultHostId);
      setNotice(host?.id === hostId ? `主对话已改由 ${hostLabel(host, hostState.hosts)} 运行。` : '运行主机未按预期更新，请刷新后重试。', host?.id !== hostId);
      void refreshSessions().catch(() => {});
      return;
    }
    const failure = hostsFailure(response.status, value);
    if (failure.state !== 'ok') hostState = {...hostState, state: failure.state};
    renderHosts(failure.message);
    setNotice(failure.message, true);
    if (response.status === 404 && value?.error === 'host_not_found') void refreshHosts();
  } catch {
    if (epoch !== accountEpoch) return;
    hostSwitching = false;
    renderHosts('切换失败：无法连接云端工作区，运行主机未改变。');
  }
}
function renderHosts(message = '') {
  const summary = routingSummary(hostState);
  const chip = $('host-chip');
  chip.hidden = !accountId;
  chip.dataset.tone = summary.tone;
  $('host-chip-label').textContent = hostState.state === 'ok'
    ? (desktopHosts(hostState.hosts).some(item => item.id === hostState.defaultHostId) ? onlineLabel().replace(/^已连接云端 · /u, '') : '未选择电脑')
    : hostState.state === 'unsupported' ? '旧版服务' : hostState.state === 'offline' ? '主机状态未知' : '读取主机…';
  $('host-summary').textContent = message || summary.text;
  const list = $('host-list');
  list.replaceChildren();
  const selectable = hostState.state === 'ok';
  for (const host of desktopHosts(hostState.hosts)) {
    const row = node('label', 'host-row');
    const input = node('input');
    input.type = 'radio';
    input.name = 'ming-host';
    input.value = host.id;
    input.checked = host.id === hostState.defaultHostId;
    input.disabled = !selectable || hostSwitching;
    input.addEventListener('change', () => { if (input.checked) void switchHost(host.id); });
    const text = node('span', 'host-text');
    text.append(node('strong', '', hostLabel(host, hostState.hosts)),
      node('small', '', `桌面电脑 · ${host.online ? '在线' : '离线'}${host.lastSeenAt ? ' · 最近 ' + formatTime(host.lastSeenAt, true) : ''}`));
    const dot = node('i', 'connection-dot');
    dot.dataset.online = String(host.online);
    row.append(input, text, dot);
    list.append(row);
  }
  if (accountId) {
    const cloud = node('label', 'host-row');
    cloud.setAttribute('aria-disabled', 'true');
    const input = node('input');
    input.type = 'radio';
    input.name = 'ming-host';
    input.disabled = true;
    const text = node('span', 'host-text');
    text.append(node('strong', '', cloudHostPlaceholder), node('small', '', '暂未开放'));
    cloud.append(input, text);
    list.append(cloud);
  }
  $('refresh-hosts').disabled = hostSwitching || !accountId;
}

async function checkUpdate({showDownloads = false} = {}) {
  if (!releasePublicKey || updateChecking) return;
  updateChecking = true;
  const panel = $('update-panel');
  const status = $('update-status');
  const assets = $('update-assets');
  $('check-update').disabled = true;
  status.textContent = '正在连接 Scallion 更新服务器…';
  assets.replaceChildren();
  try {
    const response = await fetch(updateManifestUrl, {headers: {accept: 'application/json'}, cache: 'no-store', redirect: 'error', signal: AbortSignal.timeout(10_000)});
    if (response.status === 404) {
      panel.hidden = true;
      return;
    }
    if (!response.ok) throw new Error(`更新服务器返回 HTTP ${response.status}。`);
    const summary = await verifiedDesktopRelease(await response.json(), releasePublicKey);
    panel.hidden = !summary;
    if (!summary) return;
    status.textContent = summary.text;
    if (!showDownloads) return;
    for (const asset of summary.assets) {
      const item = node('li');
      const link = node('a', '', `${asset.label} 安装包`);
      link.href = asset.url;
      link.rel = 'noopener noreferrer';
      link.target = '_blank';
      item.append(link, node('small', 'update-hash', `SHA-256 ${asset.sha256}`));
      assets.append(item);
    }
    if (summary.notes) assets.append(node('li', 'update-notes', summary.notes));
  } catch (error) {
    status.textContent = error instanceof SyntaxError ? '更新清单格式无效。' : error instanceof TypeError ? '无法直接读取 Scallion 更新服务器（网络中断或未允许跨域访问）。' : clientErrorMessage(error, '暂时无法检查更新。');
  } finally {
    updateChecking = false;
    $('check-update').disabled = false;
  }
}

function drawModels() {
  const catalog = accountMetadata?.models ?? [];
  const models = [{id: 'auto', name: accountMetadata?.mode === 'free' ? 'Free（默认）' : 'Auto'}, ...catalog.filter(item => item.id !== 'auto')];
  const summary = () => {
    $('model-summary').textContent = models.find(item => item.id === policy.main.model)?.name ?? policy.main.model;
  };
  summary();
  $('model-roles').replaceChildren(...modelRoles.map(([role, name, hint]) => {
    const row = node('section', 'model-role');
    row.append(node('strong', '', name), node('small', '', hint));
    const model = node('select');
    const effort = node('select');
    const choices = models.slice();
    if (!choices.some(item => item.id === policy[role].model)) {
      choices.push({id: policy[role].model, name: policy[role].model, available: false});
    }
    for (const item of choices) {
      const option = new Option(item.name + (item.available === false ? ' · 暂不可用' : ''), item.id);
      option.disabled = item.available === false;
      model.add(option);
    }
    for (const [id, text] of effortOptions) effort.add(new Option(text, id));
    for (const [control, key, label] of [[model, 'model', '模型'], [effort, 'effort', '思考强度']]) {
      control.value = policy[role][key];
      control.setAttribute('aria-label', name + ' · ' + label);
      control.addEventListener('change', () => {
        policy[role][key] = control.value;
        summary();
        persist();
      });
      const field = node('label', '', label);
      field.append(control);
      row.append(field);
    }
    return row;
  }));
}

function drawAccount(status = '') {
  const loggedIn = Boolean(scaToken && accountId);
  $('welcome-login').hidden = loggedIn;
  $('account-summary').hidden = !loggedIn;
  $('account-status').hidden = !status;
  $('account-status').textContent = status;
  if (loggedIn) {
    $('settings').hidden = false;
    $('connection-toggle').setAttribute('aria-expanded', 'true');
  }
  if (loggedIn) drawModels();
  const usage = accountMetadata?.usage ?? {};
  const paid = usage.mode === 'paid';
  const quota = usage.quota ?? usage;
  const used = paid ? numberValue(quota.used_rmb, quota.used) : numberValue(quota.monthly_used, quota.used);
  const limit = paid ? numberValue(quota.budget_rmb, quota.limit) : numberValue(quota.monthly_limit, quota.limit);
  const remaining = paid ? numberValue(quota.remaining_rmb, quota.remaining) : numberValue(quota.monthly_remaining, quota.remaining);
  const money = new Intl.NumberFormat('zh-CN', {style: 'currency', currency: 'CNY', maximumFractionDigits: 4});
  const planName = (usage.tier ?? usage.plan)?.name || (accountMetadata ? (paid ? '付费套餐' : '基础套餐') : '读取中…');
  const data = [
    ['主站账户', accountId || '未登录'],
    ['当前套餐', planName],
    ['已用额度', paid ? quota.used_rmb : quota.monthly_used],
    ['可用额度', paid ? quota.remaining_rmb : quota.monthly_remaining],
    ['月度额度', paid ? quota.budget_rmb : quota.monthly_limit],
    ['Auto 免费次数剩余', usage.auto_free?.remaining],
  ];
  $('account-usage').replaceChildren(...data.flatMap(([label, value], index) => {
    if (typeof value !== 'string' && !Number.isFinite(value)) return [];
    const display = paid && index >= 2 && index <= 4 && Number.isFinite(value) ? money.format(value) : String(value);
    return [node('dt', '', label), node('dd', '', display)];
  }));
  const meter = $('usage-meter');
  const track = $('usage-track');
  const bar = $('usage-meter-bar');
  const meterValue = $('usage-meter-value');
  const hasMeter = Number.isFinite(used) && Number.isFinite(limit) && limit > 0;
  meter.hidden = !loggedIn;
  if (hasMeter) {
    const ratio = Math.min(1, Math.max(0, used / limit));
    const percent = Math.round(ratio * 100);
    $('usage-meter-label').textContent = paid ? '本期额度用量' : '本月用量';
    meterValue.textContent = paid ? `${money.format(used)} / ${money.format(limit)} (${percent}%)` : `${used} / ${limit} (${percent}%)`;
    bar.style.width = `${percent}%`;
    track.dataset.state = 'ready';
    track.setAttribute('aria-valuenow', String(percent));
    track.setAttribute('aria-valuetext', `${percent}%`);
  } else {
    $('usage-meter-label').textContent = '套餐用量';
    bar.style.width = '0%';
    track.dataset.state = 'unknown';
    track.setAttribute('aria-valuenow', '0');
    meterValue.textContent = Number.isFinite(remaining) ? `剩余 ${paid ? money.format(remaining) : remaining}` : (accountMetadata ? '无固定上限' : '等待同步');
  }
  const download = $('android-download');
  if (download) download.href = androidDownloadUrl;
}

function numberValue(...values) {
  return values.find(value => Number.isFinite(value));
}

async function prepareAndroidDownload() {
  const link = $('android-download');
  const status = $('android-download-status');
  const target = new URL(androidDownloadUrl, window.location.href);
  if (target.origin !== window.location.origin || !target.pathname.toLowerCase().endsWith('.apk')) {
    status.textContent = 'Android 安装包尚未发布。';
    return;
  }
  try {
    const response = await fetch(target.href, {
      method: 'HEAD', cache: 'no-store', redirect: 'error', signal: AbortSignal.timeout(5000),
    });
    const contentType = (response.headers.get('content-type') || '').split(';', 1)[0].trim().toLowerCase();
    if (!response.ok || !['application/vnd.android.package-archive', 'application/octet-stream'].includes(contentType)) {
      throw new Error('android_package_unavailable');
    }
    link.href = target.href;
    link.hidden = false;
    status.hidden = true;
  } catch {
    status.textContent = 'Android 安装包尚未发布。';
  }
}

async function refreshAccount() {
  const token = scaToken;
  if (!token || !accountId || accountRequest?.token === token) return;
  const request = {token};
  accountRequest = request;
  const active = () => accountRequest === request && scaToken === token;
  $('refresh-account').disabled = true;
  try {
    const read = async name => {
      const response = await fetch(modelEndpoint + '/' + name, {
        headers: {Authorization: `Bearer ${token}`}, cache: 'no-store', redirect: 'error', signal: AbortSignal.timeout(12_000),
      });
      if (!response.ok) throw new Error('sca_metadata_unavailable');
      return response.json();
    };
    const [catalog, usage] = await Promise.all([read('models'), read('usage')]);
    if (!Array.isArray(catalog.data)) throw new Error('invalid_model_catalog');
    if (!active()) return;
    const models = catalog.data.slice(0, 100).filter(model => typeof model?.id === 'string' && model.id.length <= 256)
      .map(model => ({id: model.id, name: String(model.display_name || model.id).slice(0, 256), available: model.available !== false}));
    if (!models.length) models.push({id: 'auto', name: 'Auto'});
    const mode = usage.mode ?? catalog.software_auto?.mode ?? usage.tier?.key ?? usage.plan?.key;
    accountMetadata = {models, usage, mode};
    drawAccount();
  } catch {
    if (active()) drawAccount(accountMetadata ? '刷新失败，当前显示上次读取的结果。' : '主站套餐与模型暂时无法读取。');
  } finally {
    if (accountRequest === request) {
      accountRequest = undefined;
      $('refresh-account').disabled = false;
    }
  }
}
function setPetState(phase, status, caption, event = {}) {
  pet.update({phase, statusText: status, taskKind: event.taskKind, toolName: event.toolName, taskId: event.taskId || event.runId});
  $('pet-caption').textContent = caption;
  syncPetDock();
}
function connected() { return socket?.readyState === WebSocket.OPEN; }
function updateComposer() {
  const session = activeSession || MAIN_SESSION_ID;
  const hostUnavailable = knownSessions.find(item => item.id === session)?.hostAvailable === false ||
    session === MAIN_SESSION_ID && hostState.state === 'ok' && !routingSummary(hostState).canSend;
  const hasFiles = pendingAttachments.length > 0;
  $('send-button').disabled = (!$('body').value.trim() && !hasFiles) || !scaToken || !accountId || !session ||
    Boolean(sendingFiles) || hostUnavailable && !hasFiles;
  $('attachment-button').disabled = !scaToken || !accountId || Boolean(sendingFiles);
  $('stop-button').hidden = !chatView(sessionMessages(session)).active && !pendingMessages(session).length;
  const mic = $('mic-button');
  const recording = speech?.recorder?.state === 'recording';
  mic.disabled = !scaToken || !session || Boolean(speech && !recording);
  mic.setAttribute('aria-pressed', String(recording));
  mic.setAttribute('aria-label', recording ? '结束录音' : '开始语音输入');
}

function renderAttachments() {
  const list = $('attachment-list');
  list.replaceChildren();
  list.hidden = pendingAttachments.length === 0;
  pendingAttachments.forEach((attachment, index) => {
    const chip = node('span', 'attachment-chip', attachment.name);
    const remove = button('×', () => {
      pendingAttachments.splice(index, 1);
      renderAttachments();
      updateComposer();
    });
    remove.disabled = Boolean(sendingFiles);
    remove.setAttribute('aria-label', `移除附件 ${attachment.name}`);
    chip.append(remove);
    list.append(chip);
  });
}

function addAttachments(files) {
  const selected = [...files];
  if (pendingAttachments.length + selected.length > 5 || selected.some(file => file.size < 1 || file.size > 50 * 1024 * 1024)) {
    setNotice('附件最多 5 个，单个文件最大 50 MB，空文件无法发送。', true);
    return;
  }
  pendingAttachments.push(...selected.map(file => ({
    id: crypto.randomUUID(), file, size: file.size,
    name: file.name.replace(/[\\/:*?"<>|\x00-\x1f\x7f]/gu, '_').slice(0, 178)
      .replace(/^[. ]+|[. ]+$/gu, '') || '附件',
  })));
  renderAttachments();
  updateComposer();
}

async function submitComposer() {
  const composer = $('body');
  const initialText = composer.value;
  const body = initialText.trim() || '请查看附件。';
  const sessionId = activeSession;
  const epoch = accountEpoch;
  const draft = pendingAttachments;
  const selection = structuredClone(policy);
  if (accountMetadata?.mode === 'free') {
    for (const row of Object.values(selection)) if (row.model === 'auto') row.model = 'free';
  }
  const abort = new AbortController();
  const current = () => epoch === accountEpoch && sessionId === activeSession && !abort.signal.aborted;
  if (draft.length) {
    sendingFiles = abort;
    renderAttachments();
    updateComposer();
    setNotice('正在上传附件…');
  }
  try {
    const attachments = [];
    for (const entry of draft) {
      if (!entry.file) { attachments.push(entry); continue; }
      const response = await fileRequest(attachmentPath(entry.id, sessionId), {
        method: 'POST', body: entry.file, signal: abort.signal, headers: {
          'Content-Type': entry.file.type || 'application/octet-stream',
          'X-Ming-Filename': encodeURIComponent(entry.name), 'X-Ming-File-Size': String(entry.size),
        },
      });
      const uploaded = await response.json();
      if (uploaded.id !== entry.id || uploaded.size !== entry.size) throw new Error('附件上传回执无效，请重试。');
      attachments.push(uploaded);
    }
    if (!current()) return;
    const clientId = crypto.randomUUID();
    liveRows.add(clientId);
    pendingMessages(sessionId).push({client_msg_id: clientId, body, attachments,
      model_id: selection.main.model, model_policy: selection, created_at: Date.now()});
    persist();
    sendPending();
    renderMessages();
    if (!chatView(sessionMessages()).active) {
      setPetState(relayOnline ? 'acknowledged' : 'offline', relayOnline ? '已发送，等待主机接收' : '等待运行主机', '消息已经保留在当前会话中。');
    }
    if (composer.value === initialText) composer.value = '';
    pendingAttachments = [];
    if (draft.length) setNotice(relayOnline ? '' : '附件已上传，等待运行主机连接。');
  } catch (error) {
    if (current()) setNotice(error.message || '附件未发出，请重试。', true);
  } finally {
    if (sendingFiles === abort) sendingFiles = undefined;
    renderAttachments();
    updateComposer();
  }
}

function attachmentPath(id, sessionId, hostId) {
  const query = new URLSearchParams({session_id: sessionId});
  if (hostId) query.set('host_id', hostId);
  return `/api/files/${encodeURIComponent(id)}?${query}`;
}

async function fileRequest(path, init = {}) {
  const epoch = accountEpoch;
  const target = await ensureHubTicket();
  if (epoch !== accountEpoch) throw new Error('账户已切换。');
  const response = await fetch(new URL(path, target.endpoint), {
    ...init, headers: {Authorization: `Bearer ${target.token}`, ...init.headers}, cache: 'no-store', redirect: 'error',
    signal: AbortSignal.any([AbortSignal.timeout(120_000), ...(init.signal ? [init.signal] : [])]),
  });
  if (epoch !== accountEpoch) {
    await response.body?.cancel();
    throw new Error('账户已切换。');
  }
  if (!response.ok) {
    if (response.status === 401) hubTokenExpiresAt = 0;
    const value = await response.json().catch(() => ({}));
    throw new Error(value.message || '暂时无法访问附件，请稍后重试。');
  }
  return response;
}

async function downloadAttachment(file, sessionId, signal) {
  const epoch = accountEpoch;
  const response = await fileRequest(attachmentPath(file.id, sessionId, file.hostId), {signal});
  const blob = await response.blob();
  if (epoch !== accountEpoch) throw new Error('账户已切换。');
  if (blob.size !== file.size) throw new Error('附件下载不完整，请重试。');
  return blob;
}

function clearFilePreviews() {
  $('file-dialog').close();
  releaseFileDialog();
  visibleImages.disconnect();
  for (const preview of previews.values()) {
    preview.abort.abort();
    if (preview.url) URL.revokeObjectURL(preview.url);
  }
  previews.clear();
}

async function loadThumbnail(image, file, sessionId) {
  if (!image.isConnected || !accountId || file.size > 5 * 1024 * 1024) return;
  const key = `${sessionId}:${file.id}`;
  let cached = previews.get(key);
  if (!cached) {
    const abort = new AbortController();
    const entry = {abort};
    entry.done = downloadAttachment(file, sessionId, abort.signal).then(blob => {
      if (previews.get(key) === entry && blob.type === file.mimeType) entry.url = URL.createObjectURL(blob);
    }).catch(() => {
      if (previews.get(key) === entry) previews.delete(key);
    });
    previews.set(key, entry);
    cached = entry;
    if (previews.size > 12) {
      const [oldKey, old] = previews.entries().next().value;
      previews.delete(oldKey);
      old.abort.abort();
      if (old.url) URL.revokeObjectURL(old.url);
    }
  }
  await cached.done;
  if (image.isConnected && cached.url) {
    image.src = cached.url;
    image.hidden = false;
  }
}

let filePreview;
function releaseFileDialog() {
  filePreview?.abort.abort();
  if (filePreview?.url) URL.revokeObjectURL(filePreview.url);
  filePreview = undefined;
  $('file-preview').replaceChildren();
  $('file-preview-download').removeAttribute('href');
}

async function openAttachment(file, sessionId, download = false) {
  const epoch = accountEpoch;
  const dialog = $('file-dialog');
  const view = $('file-preview');
  const link = $('file-preview-download');
  const status = $('file-preview-status');
  releaseFileDialog();
  const current = {abort: new AbortController()};
  filePreview = current;
  $('file-title').textContent = file.name;
  link.hidden = true;
  status.textContent = '正在读取附件…';
  if (!dialog.open) dialog.showModal();
  try {
    const blob = await downloadAttachment(file, sessionId, current.abort.signal);
    if (filePreview !== current || epoch !== accountEpoch || !dialog.open) return;
    current.url = URL.createObjectURL(blob);
    link.href = current.url;
    link.download = file.name;
    link.hidden = false;
    status.textContent = '';
    if (download) { link.click(); return; }
    if (previewableImage(file) && blob.type === file.mimeType) {
      const image = node('img');
      image.src = current.url;
      image.alt = file.name;
      view.append(image);
    } else if (previewableVideo(file) && blob.type === file.mimeType) {
      const video = node('video');
      video.src = current.url;
      video.controls = true;
      video.playsInline = true;
      video.preload = 'metadata';
      video.addEventListener('error', () => { status.textContent = '此浏览器无法播放该视频，可以下载原文件。'; });
      view.append(video);
    } else if (file.mimeType === 'application/pdf' && blob.type === 'application/pdf' &&
        navigator.pdfViewerEnabled && (await blob.slice(0, 5).text()) === '%PDF-') {
      if (filePreview !== current || epoch !== accountEpoch || !dialog.open) return;
      const pdf = node('iframe');
      pdf.src = current.url;
      pdf.title = file.name;
      view.append(pdf);
    } else {
      status.textContent = '可以下载后使用设备上的应用打开。';
    }
  } catch (error) {
    if (filePreview === current && epoch === accountEpoch && dialog.open) status.textContent = error.message || '附件读取失败。';
  }
}

const previewableImage = file => ['image/png', 'image/jpeg', 'image/gif', 'image/webp', 'image/avif'].includes(file.mimeType);
const previewableVideo = file => ['video/mp4', 'video/webm', 'video/quicktime'].includes(file.mimeType);

function attachmentCard(file, sessionId, showLibrary = true) {
  const card = node('div', 'file-card');
  const media = previewableImage(file) || previewableVideo(file) || file.mimeType === 'application/pdf';
  const label = node('div', 'file-label');
  const size = file.size >= 1024 * 1024 ? (file.size / (1024 * 1024)).toFixed(1) + ' MB' :
    file.size >= 1024 ? (file.size / 1024).toFixed(1) + ' KB' : file.size + ' B';
  label.append(node('strong', '', file.name), node('span', 'page-caption', size));
  const actions = node('div', 'file-actions');
  if (previewableImage(file) && file.size <= 5 * 1024 * 1024) {
    const image = node('img', 'file-thumbnail');
    image.alt = '';
    image.hidden = true;
    const thumbnail = button('', () => void openAttachment(file, sessionId), 'file-thumbnail-button');
    thumbnail.setAttribute('aria-label', `预览 ${file.name}`);
    thumbnail.append(image);
    thumbnail.loadThumbnail = () => void loadThumbnail(image, file, sessionId);
    visibleImages.observe(thumbnail);
    actions.append(thumbnail);
  }
  if (media) actions.append(button(previewableVideo(file) ? '播放' : '预览', () => void openAttachment(file, sessionId)));
  actions.append(button('下载', () => void openAttachment(file, sessionId, true)));
  if (showLibrary) actions.append(button('在资源库查看', async () => {
    librarySearch = '';
    libraryFilter = 'all';
    page = 'resources';
    renderPage();
    await refreshWorkspace();
    if (page === 'resources') document.getElementById('resource-' + file.id)?.scrollIntoView({block: 'center'});
  }));
  card.append(label, actions);
  return card;
}

function stopSpeechTracks(recording) {
  recording.stream?.getTracks().forEach(track => track.stop());
  clearTimeout(recording.timer);
}

function cancelSpeech() {
  if (!speech) return;
  speech.abort.abort();
  stopSpeechTracks(speech);
  speech = undefined;
  updateComposer();
}

async function recordSpeech() {
  if (speech?.recorder?.state === 'recording') {
    speech.recorder.stop();
    updateComposer();
    return;
  }
  if (speech || !scaToken || !activeSession) return;
  if (!navigator.mediaDevices?.getUserMedia || !window.MediaRecorder) {
    setNotice('当前浏览器无法使用麦克风。', true);
    return;
  }
  const recording = {abort: new AbortController(), chunks: [], sessionId: activeSession};
  speech = recording;
  updateComposer();
  try {
    recording.stream = await navigator.mediaDevices.getUserMedia({audio: true});
    if (speech !== recording) { stopSpeechTracks(recording); return; }
    const mimeType = ['audio/webm;codecs=opus', 'audio/ogg', 'audio/mp4']
      .find(type => MediaRecorder.isTypeSupported(type));
    const recorder = new MediaRecorder(recording.stream, mimeType ? {mimeType} : undefined);
    recording.recorder = recorder;
    recorder.addEventListener('dataavailable', event => { if (event.data.size) recording.chunks.push(event.data); });
    recorder.addEventListener('stop', () => void transcribeSpeech(recording), {once: true});
    recorder.start();
    recording.timer = setTimeout(() => { if (recorder.state === 'recording') recorder.stop(); }, 30_000);
    setNotice('正在录音，点击话筒结束。');
    updateComposer();
  } catch (error) {
    if (speech !== recording) return;
    cancelSpeech();
    setNotice(error.name === 'NotAllowedError' ? '请允许网页访问麦克风。' : '无法开始录音。', true);
  }
}

async function transcribeSpeech(recording) {
  stopSpeechTracks(recording);
  if (speech !== recording) return;
  updateComposer();
  setNotice('正在转写录音…');
  const token = scaToken;
  try {
    const type = recording.recorder.mimeType || recording.chunks[0]?.type || 'audio/webm';
    const audio = new Blob(recording.chunks, {type});
    if (!audio.size) throw new Error('没有录到声音。');
    if (audio.size > 1024 * 1024) throw new Error('录音过大，请录一段较短的内容。');
    const response = await fetch(scaOrigin + '/api/ming-agent/auth/speech/transcribe', {
      method: 'POST', headers: {Authorization: `Bearer ${token}`}, body: audio, cache: 'no-store',
      signal: AbortSignal.any([recording.abort.signal, AbortSignal.timeout(35_000)]),
    });
    const result = await response.json().catch(() => ({}));
    if (speech !== recording || token !== scaToken || activeSession !== recording.sessionId) return;
    if (!response.ok || typeof result.text !== 'string' || !result.text.trim()) {
      throw new Error(result.error || '语音转写暂时不可用。');
    }
    const composer = $('body');
    composer.value = [composer.value.trimEnd(), result.text].filter(Boolean).join(' ').slice(0, composer.maxLength);
    if (page === 'chat') composer.focus();
    setNotice('');
  } catch (error) {
    if (speech === recording && token === scaToken) setNotice(clientErrorMessage(error, '语音转写暂时不可用，请重试。'), true);
  } finally {
    if (speech === recording) { speech = undefined; updateComposer(); }
  }
}
function setNotice(text, isError = false) {
  notice = text;
  const bar = $('workspace-notice');
  bar.textContent = text;
  bar.hidden = !text;
  if (isError) bar.dataset.kind = 'error';
  else delete bar.dataset.kind;
}

function clearSavedScaToken() {
  try { sessionStorage.removeItem('ming.im.sca'); } catch { /* Storage may be unavailable. */ }
  try { localStorage.removeItem('ming.im.sca'); } catch { /* Storage may be unavailable. */ }
}

function saveScaToken(token) {
  try { sessionStorage.setItem('ming.im.sca', token); } catch { /* Ignore */ }
  try { localStorage.setItem('ming.im.sca', token); } catch { /* Ignore */ }
}

async function exchangeScaToken() {
  if (!scaToken) throw new Error('请先登录 SCA 账户。');
  const epoch = accountEpoch;
  const token = scaToken;
  const response = await fetch(scaOrigin + '/api/ming-agent/auth/im/session', {
    method: 'POST', headers: {Authorization: `Bearer ${token}`}, cache: 'no-store', signal: AbortSignal.timeout(15000),
  });
  const value = await response.json().catch(() => ({}));
  if (token !== scaToken || epoch !== accountEpoch) throw new Error('账户已切换。');
  if (!response.ok || typeof value.hubUrl !== 'string' || typeof value.token !== 'string') {
    if (response.status === 401 || response.status === 403 && response.headers?.get('www-authenticate')?.includes('invalid_token')) {
      scaToken = hubToken = undefined;
      hubTokenExpiresAt = 0;
      clearSavedScaToken();
      $('login').hidden = false;
      $('logout').hidden = true;
      $('settings').hidden = false;
      $('connection-toggle').setAttribute('aria-expanded', 'true');
      $('login-note').textContent = 'SCA 登录已过期，请重新登录。';
      accountMetadata = undefined;
      policy = restorePolicy();
      drawAccount();
      throw new Error('SCA 登录已过期，请重新登录。');
    }
    throw new Error(value.error || '无法连接个人 IM 工作区。');
  }
  const target = new URL(value.hubUrl);
  if (target.protocol !== 'https:' && !(target.protocol === 'http:' && ['127.0.0.1', 'localhost', '[::1]'].includes(target.hostname)) ||
      target.username || target.password || target.search || target.hash) throw new Error('SCA 返回的 IM 服务地址无效。');
  const id = String(value.user?.id || '');
  if (!/^[A-Za-z0-9_-]{1,160}$/u.test(id)) throw new Error('SCA 返回的账户身份无效。');
  restoreAccount(id);
  hubEndpoint = target.origin;
  hubToken = value.token;
  hubTokenExpiresAt = Date.now() + Math.max(1, Number(value.expiresIn) || 300) * 1000;
  $('login').hidden = true;
  $('logout').hidden = false;
  $('settings').hidden = false;
  $('connection-toggle').setAttribute('aria-expanded', 'true');
  $('login-note').textContent = value.user?.username ? `已登录 ${value.user.username} · 共用主对话` : '已登录 SCA 账户 · 共用主对话';
  drawAccount();
  void refreshAccount();
}
async function ensureHubTicket() {
  if (!hubToken || Date.now() > hubTokenExpiresAt - 30000) {
    ticketRequest ||= exchangeScaToken().finally(() => { ticketRequest = undefined; });
    await ticketRequest;
  }
  return {endpoint: hubEndpoint, token: hubToken};
}
async function hubRequest(path, init = {}) {
  const epoch = accountEpoch;
  const target = await ensureHubTicket();
  const response = await fetch(new URL(path, target.endpoint), {
    ...init, headers: {Authorization: `Bearer ${target.token}`, ...(init.body ? {'content-type': 'application/json'} : {}), ...init.headers},
    cache: 'no-store', signal: AbortSignal.timeout(15000),
  });
  const value = await response.json().catch(() => ({}));
  if (epoch !== accountEpoch) throw new Error('账户已切换。');
  if (!response.ok) {
    if (response.status === 401) hubTokenExpiresAt = 0;
    throw new Error(value.message || value.error || '工作区暂时无法响应。');
  }
  return value;
}
function cancelDeviceLogin() {
  clearTimeout(loginPollTimer);
  loginDevice = undefined;
  $('login-pending').hidden = true;
  $('login').hidden = Boolean(scaToken);
}
async function pollDeviceLogin() {
  const device = loginDevice;
  if (!device) return;
  try {
    const response = await fetch(`${deviceEndpoint}/${encodeURIComponent(device.deviceCode)}`, {cache: 'no-store', signal: AbortSignal.timeout(15000)});
    const result = await response.json();
    if (device !== loginDevice) return;
    if (result.status === 'approved' && typeof result.token === 'string') {
      scaToken = result.token;
      saveScaToken(scaToken);
      cancelDeviceLogin();
      activeSession = MAIN_SESSION_ID;
      await connect();
      return;
    }
    if (['expired', 'denied'].includes(result.status)) {
      cancelDeviceLogin();
      const reason = result.status === 'expired' ? 'SCA 授权已过期，请重新点击登录。' : 'SCA 授权已拒绝。';
      setConnectionState(result.status === 'expired' ? 'SCA 授权已过期' : 'SCA 授权已拒绝');
      setNotice(reason, true);
      return;
    }
  } catch { $('login-note').textContent = '正在等待 SCA 授权响应…'; }
  if (device === loginDevice) loginPollTimer = setTimeout(pollDeviceLogin, Math.max(2, device.interval || 3) * 1000);
}
async function startDeviceLogin() {
  $('login').disabled = true;
  $('login-note').textContent = '正在向 SCA 申请设备授权…';
  try {
    const response = await fetch(deviceEndpoint, {method: 'POST', cache: 'no-store', signal: AbortSignal.timeout(15000)});
    const value = await response.json();
    if (!response.ok || typeof value.deviceCode !== 'string' || typeof value.verificationUrl !== 'string') throw new Error(value.error || '暂时无法开始 SCA 授权。');
    const url = new URL(value.verificationUrl);
    if (url.origin !== scaOrigin) throw new Error('SCA 返回了非官方授权地址。');
    loginDevice = value;
    $('login-code').textContent = value.userCode || '';
    $('login-pending').hidden = false;
    $('login').hidden = true;
    $('login-note').textContent = '授权完成后会自动连接主对话。';
    loginPollTimer = setTimeout(pollDeviceLogin, Math.max(1, value.interval || 3) * 1000);
  } catch (error) {
    const msg = clientErrorMessage(error, '暂时无法开始 SCA 授权，请稍后重试。');
    $('login-note').textContent = msg;
    setNotice(msg, true);
  }
  finally { $('login').disabled = false; }
}

function renderSessions() {
  const list = $('sessions');
  list.replaceChildren();
  $('open-archive').hidden = !accountId;
  knownSessions = normalizeSessions(knownSessions);
  for (const item of knownSessions) {
    const row = button('', () => selectSession(item.id), 'session-row');
    if (item.id === activeSession && page === 'chat') row.setAttribute('aria-current', 'page');
    row.title = item.title;
    row.append(node('span', '', item.title));
    if (item.id === MAIN_SESSION_ID) row.append(node('span', 'session-badge', '主对话'));
    list.append(row);
  }
}
async function loadArchive(sessionId, cursor = 0) {
  const dialog = $('archive-dialog');
  const request = {};
  archiveRequest = request;
  const search = $('archive-search');
  const more = $('archive-more');
  const status = $('archive-status');
  const active = () => dialog.open && archiveRequest === request;
  search.disabled = more.disabled = true;
  status.textContent = '正在读取旧版会话…';
  try {
    const limit = 50;
    const query = new URLSearchParams({session: sessionId, after: String(cursor), limit: String(limit)});
    const result = await hubRequest('/api/history/archive?' + query);
    if (!active()) return;
    const rows = conversationRows(result.messages);
    const messages = $('archive-messages');
    if (!cursor) messages.replaceChildren();
    for (const item of rows) {
      const article = node('article', 'message');
      article.dataset.sender = item.role;
      const avatar = item.role === 'user' ? node('span', 'message-avatar', '我') : node('img', 'message-avatar');
      if (item.role !== 'user') { avatar.src = '/assets/ming-tea-idle.webp'; avatar.alt = '铭荼'; }
      const meta = node('div', 'message-meta');
      meta.append(node('strong', '', item.role === 'user' ? '我' : '铭荼'), node('time', '', formatTime(item.at, true)));
      const main = node('div', 'message-main');
      main.append(meta, node('div', 'message-body', item.text));
      article.append(avatar, main);
      messages.append(article);
    }
    archiveSession = sessionId;
    archiveCursor = Number(result.next_seq);
    more.hidden = result.messages.length < limit || !Number.isSafeInteger(archiveCursor) || archiveCursor <= cursor;
    status.textContent = messages.childElementCount ? more.hidden ? '已读到最后一条。' : '找到旧版记录。' : '这个会话没有可显示的记录。';
  } catch (error) {
    if (active()) status.textContent = clientErrorMessage(error, '暂时无法读取旧版会话。');
  } finally {
    if (active()) search.disabled = more.disabled = false;
  }
}
// Scope reusable elements to the active identity and session, including callbacks.
let renderedRecords;
const historyPageSize = 120;
let historyLimit = historyPageSize;
const liveRows = new Set();
const earlier = button('加载更早的消息', () => {
  const anchor = $('messages').firstElementChild;
  const top = anchor?.getBoundingClientRect().top;
  historyLimit += historyPageSize;
  renderMessages();
  if (anchor?.isConnected) $('chat-view').scrollTop += anchor.getBoundingClientRect().top - top;
}, 'history-earlier');
$('messages').before(earlier);
let messageNodes = new Map();
function renderMessages() {
  const target = $('messages');
  const viewport = $('chat-view');
  const records = sessionMessages();
  const switched = records !== renderedRecords;
  const follow = switched || !target.childElementCount || viewport.scrollHeight - viewport.scrollTop - viewport.clientHeight < 120;
  if (switched) {
    historyLimit = historyPageSize;
    liveRows.clear();
    renderedRecords = records;
    visibleImages.disconnect();
    target.replaceChildren();
    messageNodes.clear();
  }
  const {rows, hasEarlier, active: running} = chatView(records, pendingMessages(), historyLimit);
  earlier.hidden = !hasEarlier;
  $('welcome').hidden = rows.length > 0;
  const next = new Map();
  let cursor = target.firstElementChild;
  for (const item of rows) {
    const key = item.id;
    const canSave = Boolean(item.messageId && accountId && item.runId !== running);
    const delivery = item.pending ? (connected() ? '正在发送…' : '等待连接后发送') : '';
    const goalStatus = item.goalProposal && workspace.goals?.find(goal => goal.id === item.goalProposal.id)?.status;
    let entry = messageNodes.get(key);
    if (!entry || entry.canSave !== canSave || entry.delivery !== delivery || entry.goalStatus !== goalStatus ||
        entry.item.at !== item.at || entry.item.role !== item.role || entry.item.messageId !== item.messageId ||
        entry.item.attachments?.length !== item.attachments?.length || Boolean(entry.item.text) !== Boolean(item.text)) {
      const article = messageArticle(item, canSave, delivery);
      if (!entry && liveRows.has(key) && !reducedMotion.matches && !document.hidden) {
        article.classList.add('arriving');
        article.addEventListener('animationend', () => article.classList.remove('arriving'), {once: true});
      }
      entry = {article, item, canSave, delivery, goalStatus};
    } else {
      messageNodes.delete(key);
      if (item.text !== entry.item.text) {
        entry.article.querySelector('.message-body').textContent = item.text;
        entry.item = item;
      }
    }
    if (entry.article === cursor) cursor = cursor.nextElementSibling;
    else target.insertBefore(entry.article, cursor);
    next.set(key, entry);
  }
  for (const {article} of messageNodes.values()) {
    for (const image of article.querySelectorAll('.file-thumbnail-button')) visibleImages.unobserve(image);
    article.remove();
  }
  messageNodes = next;
  liveRows.clear();
  if (follow) viewport.scrollTop = viewport.scrollHeight;
  updateComposer();
}
function messageArticle(item, canSave, delivery) {
  const article = node('article', 'message');
  article.dataset.sender = item.role;
  const avatar = item.role === 'user' ? node('span', 'message-avatar', '我') : node('img', 'message-avatar');
  if (item.role !== 'user') { avatar.src = '/assets/ming-tea-idle.webp'; avatar.alt = '铭荼'; }
  const main = node('div', 'message-main');
  const meta = node('div', 'message-meta');
  meta.append(node('strong', '', item.role === 'user' ? '我' : '铭荼'));
  const timeText = formatTime(item.at);
  if (timeText) meta.append(node('time', '', timeText));
  if (delivery) meta.append(node('span', 'message-delivery', delivery));
  if (canSave) {
    meta.append(button('存入资源库', () => void workspaceAction('resource.save', {sessionId: activeSession, messageId: item.messageId}), 'message-action'));
  }
  main.append(meta);
  if (item.text) main.append(node('div', 'message-body', item.text));
  for (const file of item.attachments || []) main.append(attachmentCard(file, activeSession));
  if (item.goalProposal) main.append(goalProposalCard(item.goalProposal));
  article.append(avatar, main);
  return article;
}
function goalProposalCard(proposal) {
  const card = node('section', 'goal-proposal');
  const current = workspace.goals?.find(goal => goal.id === proposal.id);
  const status = current?.status || proposal.status;
  card.append(node('span', 'collection-kind', '目标提案'), node('h3', '', proposal.title || '长期目标'),
    node('p', '', proposal.condition || ''));
  if (proposal.steps?.length) {
    const steps = node('ol', 'goal-proposal-steps');
    for (const step of proposal.steps) steps.append(node('li', '', step.title || step));
    card.append(steps);
  }
  if (status === 'proposed') {
    const actions = node('div', 'card-actions');
    actions.append(button('确认并追踪', () => void workspaceAction('goal.confirm', {id: proposal.id})),
      button('忽略提案', () => void workspaceAction('goal.dismiss', {id: proposal.id})));
    card.append(actions);
  } else card.append(node('p', 'page-caption', status === 'active' ? '已确认，正在追踪。' : '已忽略。'));
  return card;
}
const statusLabels = {running: '进行中', queued: '排队中', completed: '已完成', failed: '失败', stopped: '已停止', waiting: '等待系统确认', allowed: '已允许', denied: '已拒绝', timeout: '已超时'};
let renderedSteps;
let receipt;
function renderEvents() {
  const view = chatView(sessionMessages());
  const {steps} = view;
  if (!relayOnline) setPetState('offline', '等待运行主机', '主机重新上线后可以继续处理。');
  else if (!view.active && pendingMessages().length) setPetState('acknowledged', '等待主机接收', '消息已保留在当前会话');
  else setPetState(...conversationPet(view, receipt?.session === activeSession ? receipt : null));
  if (steps === renderedSteps) return;
  renderedSteps = steps;
  const list = $('event-list');
  list.replaceChildren();
  $('event-empty').hidden = steps.length > 0;
  for (const step of steps) {
    const row = node('div', 'event');
    row.dataset.taskId = step.taskId || step.runId || '';
    row.dataset.kind = ['failed', 'denied', 'timeout'].includes(step.status) ? 'error' : 'message';
    const content = node('div');
    const label = step.kind === 'approval' ? '系统审批' : step.kind === 'artifact' ? '小程序已生成' : step.kind === 'end' ? '本轮处理' : step.title || step.toolName || '任务';
    content.append(node('div', 'event-title', `${label} · ${statusLabels[step.status] || step.status || ''}`));
    if (step.detail) content.append(node('p', 'event-detail', step.detail));
    if (step.kind === 'approval' && step.status === 'waiting') content.append(node('p', 'event-detail', '请在桌面主机的系统弹窗中确认。'));
    if (step.appId) content.append(node('p', 'event-detail', `小程序 ${step.appId}，可在桌面资源库打开。`));
    content.append(node('div', 'event-meta', formatTime(step.at)));
    row.append(node('i', 'event-mark'), content);
    list.append(row);
  }

}
function emptyState(parent, title, description) {
  const empty = node('section', 'empty-state');
  empty.append(node('strong', '', title), node('p', '', description));
  parent.append(empty);
}
function contentHeader(parent, title, description) {
  parent.append(node('h2', 'page-title', title), node('p', 'page-caption', description));
}
const workspaceActionLabels = {'feed.prompt': '保存资讯主题', 'feed.generate': '编写资讯版次', 'feed.read': '记录资讯已读', 'feed.react': '更新资讯反馈',
  'idea.accept': '接受点子', 'idea.dismiss': '移除点子', 'resource.pin': '更新资源置顶', 'resource.save': '保存资源'};
function mergeWorkspaceActions(items) {
  const records = new Map((workspace.actions || []).map(item => [item.id, item]));
  for (const item of items) {
    if (!item.id || !['queued', 'completed', 'failed'].includes(item.status)) continue;
    const previous = records.get(item.id);
    if (previous && previous.status !== 'queued' && item.status === 'queued') continue;
    records.set(item.id, {...previous, ...item});
  }
  workspace.actions = [...records.values()].sort((left, right) => Number(right.createdAt || 0) - Number(left.createdAt || 0)).slice(0, 32);
  const current = records.get(currentWorkspaceActionId);
  if (current) {
    const label = workspaceActionLabels[current.action] || '工作区操作';
    const isError = current.status === 'failed';
    const message = isError ? `${label}失败，${current.error || '请稍后重试。'}` : current.status === 'completed' ?
      current.action === 'feed.generate' ? '桌面已接收编写请求。' : `${label}已完成。` : `${label}已排队，${relayOnline ? '正在等待桌面处理。' : '桌面主机连接后会继续处理。'}`;
    setNotice(message, isError);
  }
}
async function workspaceAction(action, payload) {
  if (!accountId) { $('settings').hidden = false; setNotice('请先登录 SCA 账户。', true); return; }
  const id = crypto.randomUUID();
  const epoch = accountEpoch;
  currentWorkspaceActionId = id;
  setNotice('正在提交工作区操作…');
  try {
    const result = await hubRequest('/api/workspace/action', {method: 'POST', body: JSON.stringify({action, payload, client_msg_id: id})});
    if (epoch !== accountEpoch) return;
    mergeWorkspaceActions([{id, action, status: 'queued', createdAt: Date.now(), ...result}]);
    schedulePersist();
    if (page !== 'chat') renderPage();
    else renderMessages();
    void refreshWorkspace();
  } catch (error) { if (epoch === accountEpoch) setNotice(`提交状态暂未确认，${clientErrorMessage(error)}`, true); }
}
function renderWorkspaceActions(parent) {
  const items = workspace.actions || [];
  if (!items.length) return;
  const section = node('section', 'workspace-actions');
  section.setAttribute('aria-label', '工作区操作记录');
  section.append(node('h3', '', '操作记录'));
  for (const item of items.slice(0, 8)) {
    const row = node('div', 'workspace-action');
    row.dataset.status = item.status;
    const state = item.action === 'feed.generate' && item.status === 'completed' ? '桌面已接收' :
      {queued: '排队中', completed: '已完成', failed: '失败'}[item.status] || item.status;
    row.append(node('strong', '', workspaceActionLabels[item.action] || '工作区操作'), node('span', '', state));
    if (item.status === 'failed') row.append(node('p', 'error-text', item.error || '操作未能完成，请重新尝试。'));
    section.append(row);
  }
  parent.append(section);
}
let feedFilter = 'all';
let libraryFilter = 'all';
let librarySearch = '';
let topicExpanded;
let topicDraft;

function workspaceDraft(text) {
  const input = $('body');
  input.value = [input.value, text].filter(Boolean).join('\n');
  page = 'chat';
  renderPage();
  updateComposer();
  input.focus();
}

function filterBar(options, selected, apply) {
  const bar = node('div', 'reading-filters');
  for (const [key, title] of options) {
    const choice = button(title, () => {
      apply(key);
      renderPage();
      $('page-view').querySelector('.reading-filters [aria-pressed=true]')?.focus({preventScroll: true});
    });
    choice.setAttribute('aria-pressed', String(key === selected));
    bar.append(choice);
  }
  return bar;
}

function resourceKind(item) {
  const mime = item.attachment?.mimeType || '';
  if (mime.startsWith('image/')) return 'image';
  if (mime.startsWith('video/')) return 'video';
  if (item.attachment) return 'file';
  const kind = item.type || item.kind;
  return kind === 'space' ? 'app' : kind;
}

function resourceTools(parent, items) {
  const search = node('input', 'library-search');
  search.type = 'search';
  search.placeholder = '搜索名称、文件名或摘要';
  search.setAttribute('aria-label', '搜索资源库');
  search.value = librarySearch;
  const empty = node('p', 'page-caption', '没有匹配的资源，试试其他关键词或分类。');
  const filter = () => {
    librarySearch = search.value;
    const query = librarySearch.trim().toLowerCase();
    let count = 0;
    parent.querySelectorAll('[data-collection="resources"]').forEach((card, i) => {
      const item = items[i];
      const matches = libraryFilter === 'all' || (libraryFilter === 'pinned' ? item.pinned : resourceKind(item) === libraryFilter);
      card.hidden = !matches || ![item.title, item.name, item.attachment?.name, item.summary, item.description]
        .some(value => (value || '').toLowerCase().includes(query));
      if (!card.hidden) count++;
    });
    empty.hidden = count > 0;
  };
  search.addEventListener('input', filter);
  parent.append(search, filterBar([['all', '全部'], ['pinned', '置顶'], ['app', '小程序'], ['file', '文件'],
    ['image', '图片'], ['video', '视频'], ['result', '对话成果']], libraryFilter, key => { libraryFilter = key; }), empty);
  return filter;
}

function renderFeed(parent, openUnits) {
  contentHeader(parent, '资讯', '每一版都围绕你关心的主题编写，随时回来继续读。');
  const guidance = node('details', 'feed-guidance');
  guidance.id = 'feed-guidance';
  guidance.append(node('summary', '', '资讯如何生成'), node('p', '', '告诉铭荼你关心的主题，桌面主机可按需检索并编写资讯版次。展开文章可阅读正文、查看来源并收藏。'));
  guidance.dataset.unitId = 'guide';
  const feed = workspace.feed || {};
  const preferences = feed.preferences || {};
  const form = node('form', 'feed-preferences');
  const label = node('label', '', '每一版关注什么');
  label.htmlFor = 'feed-prompt';
  const prompt = node('textarea');
  prompt.id = 'feed-prompt'; prompt.rows = 3; prompt.maxLength = 2000;
  prompt.placeholder = '例如，人工智能的新进展、家庭理财和周末值得尝试的事情';
  prompt.defaultValue = preferences.prompt || '';
  if (topicDraft?.trim() === prompt.defaultValue) topicDraft = undefined;
  if (topicDraft !== undefined) prompt.value = topicDraft;
  prompt.addEventListener('input', () => { topicDraft = prompt.value; });
  const actions = node('div', 'card-actions');
  const save = button('保存主题', () => {});
  save.type = 'submit';
  const queuedGeneration = (workspace.actions || []).some(item => item.action === 'feed.generate' && item.status === 'queued');
  const generating = queuedGeneration || (feed.editions || []).some(item => item.status === 'writing');
  const generate = button(queuedGeneration ? '已排队，等待编写…' : generating ? '正在编写新版…' : '写一份新版次', () => {
    if (prompt.value.trim() !== (preferences.prompt || '').trim()) {
      setNotice('先保存这次修改的主题，再生成新版次。', true);
      prompt.focus();
      return;
    }
    void workspaceAction('feed.generate', {});
  });
  generate.disabled = generating || !preferences.prompt || !accountId;
  actions.append(save, generate);
  form.append(label, prompt, actions);
  form.addEventListener('submit', event => {
    event.preventDefault();
    const theme = prompt.value.trim();
    if (theme) void workspaceAction('feed.prompt', {prompt: theme});
  });
  const editions = feed.editions || [];
  const settings = node('details', 'reading-topic');
  settings.dataset.unitId = 'topic';
  settings.open = topicExpanded ?? !editions.length;
  settings.addEventListener('toggle', () => { if (settings.isConnected) topicExpanded = settings.open; });
  settings.append(node('summary', '', generating ? '正在编写新版…' : '关注主题与生成设置'), form, guidance);
  parent.append(settings);
  const units = editions.flatMap(edition => edition.units || []);
  if (units.length) parent.append(filterBar([['all', '全部 ' + units.length],
    ['unread', '未读 ' + units.filter(unit => !unit.readAt).length],
    ['saved', '收藏 ' + units.filter(unit => unit.saved).length]], feedFilter, key => { feedFilter = key; }));
  let shown = 0;
  if (!editions.length) emptyState(parent, '开始你的第一份资讯', '写下希望长期关注的主题，铭荼会为你编写内容版次。');
  for (const edition of editions) {
    const section = node('section', 'feed-edition');
    const heading = node('header', 'edition-heading');
    heading.append(node('h3', '', edition.title || '资讯版次'), node('time', '', formatTime(edition.createdAt, true)));
    section.append(heading);
    if (edition.status === 'writing') section.append(node('p', 'page-caption', '铭荼正在编写新版次，内容准备好后会显示在这里。'));
    if (edition.status === 'failed') {
      section.append(node('p', 'error-text', edition.error || '这一版暂时未能完成。'));
      section.append(button('重新编写', () => void workspaceAction('feed.generate', {})));
    }
    for (const unit of edition.units || []) {
      const id = edition.id + ':' + unit.id;
      if (feedFilter === 'saved' && !unit.saved) continue;
      if (feedFilter === 'unread' && unit.readAt && !openUnits.has(id)) continue;
      shown++;
      const card = node('article', 'feed-unit');
      card.dataset.read = String(Boolean(unit.readAt));
      const details = node('details');
      details.dataset.unitId = `${edition.id}:${unit.id}`;
      const summary = node('summary');
      summary.append(node('h4', '', unit.title), node('p', '', unit.summary), node('span', 'unit-read-state', unit.readAt ? '已读' : '未读 · 展开阅读'));
      details.append(summary, node('div', 'feed-content', unit.content));
      const sources = node('div', 'feed-sources');
      for (const source of Array.isArray(unit.sources) ? unit.sources : []) {
        let url;
        try { url = new URL(source.url); } catch { continue; }
        if (url.protocol !== 'https:' || url.username || url.password) continue;
        const link = node('a', '', source.title || url.hostname);
        link.href = url.href;
        link.target = '_blank';
        link.rel = 'noopener noreferrer';
        sources.append(link);
      }
      if (sources.childElementCount) {
        sources.prepend(node('span', 'feed-sources-label', '来源'));
        details.append(sources);
      }
      details.addEventListener('toggle', () => {
        if (details.dataset.restored) { delete details.dataset.restored; return; }
        if (details.open && !unit.readAt) {
          unit.readAt = Date.now();
          card.dataset.read = 'true';
          summary.querySelector('.unit-read-state').textContent = '已读';
          void workspaceAction('feed.read', {editionId: edition.id, unitId: unit.id});
        }
      });
      const reactions = node('div', 'card-actions unit-reactions');
      for (const [code, emoji] of [['like', '👍'], ['love', '❤️'], ['dislike', '👎']]) {
        const reaction = button(emoji, () => void workspaceAction('feed.react', {editionId: edition.id, unitId: unit.id, reaction: unit.reaction === code ? null : code}));
        reaction.addEventListener('click', () => {
          if (!reducedMotion.matches) reaction.animate([{transform: 'scale(1)'}, {transform: 'scale(1.24) rotate(-8deg)'}, {transform: 'scale(1)'}], {duration: 260});
        });
        reaction.setAttribute('aria-label', `对「${unit.title}」回应 ${emoji}`);
        reaction.setAttribute('aria-pressed', String(unit.reaction === code));
        reactions.append(reaction);
      }
      const saveUnit = button(unit.saved ? '已收藏' : '收藏', () => void workspaceAction('feed.react', {editionId: edition.id, unitId: unit.id, saved: !unit.saved}));
      saveUnit.setAttribute('aria-pressed', String(Boolean(unit.saved)));
      reactions.append(saveUnit);
      const next = node('div', 'card-actions article-next');
      const excerpt = '《' + unit.title + '》\n' + (unit.summary || (unit.content || '').slice(0, 500));
      next.append(button('聊聊这篇', () => workspaceDraft('请帮我分析这篇资讯的重点。\n' + excerpt)),
        button('起草目标', () => workspaceDraft('根据这篇资讯，帮我起草一个可跟踪的目标，先和我确认完成条件与时间。\n' + excerpt)));
      details.append(next);
      card.append(details, reactions);
      section.append(card);
    }
    if (section.childElementCount > 1) parent.append(section);
  }
  if (units.length && !shown) parent.append(node('p', 'page-caption', feedFilter === 'saved' ? '还没有收藏的文章。' : '这一批资讯都读完了。'));
  renderWorkspaceActions(parent);
}
function renderCollection(parent) {
  const collections = {
    ideas: ['点子', '从当前工作中发现下一步可以尝试的事。', '暂时没有可用点子'],
    goals: ['目标', '查看已记录的目标和执行状态。', '还没有目标'],
    resources: ['资源库', '随时找回保存的小程序、文件和对话成果。', '资源库还是空的'],
  };
  const [title, description, empty] = collections[page];
  contentHeader(parent, title, description);
  const items = [...(workspace[page] || [])];
  if (page === 'resources') items.sort((a, b) => Number(Boolean(b.pinned)) - Number(Boolean(a.pinned)));
  const applyFilter = page === 'resources' && items.length ? resourceTools(parent, items) : null;
  if (!items.length) {
    emptyState(parent, empty, relayOnline ? '桌面工作区中的内容会自动同步到这里。' : '桌面主机连接后，会同步这个账户的工作区内容。');
    if (page === 'ideas' || page === 'goals') {
      const examples = page === 'ideas' ? [
        ['盯一只股票', '定期查看你关注的股票，并整理重要变化。', '帮我关注一只股票。先问我股票代码、关注周期和需要提醒的价格或事件，再制定跟踪方式。'],
        ['整理邮箱', '按发件人和事项归纳未读邮件，提取待办。', '帮我整理邮箱，先确认邮件连接器和整理范围，再把需要回复或跟进的事项汇总成待办。'],
        ['追踪行业资讯', '把重要新闻整理成简明摘要并附来源。', '帮我追踪我关心的行业资讯。先询问行业和更新频率，再用资讯功能汇总带来源的要闻。'],
      ] : [
        ['目标示例 · 家庭记账', '连续一个月记录家庭收支并完成月度复盘。', '帮我设立一个家庭记账目标，持续一个月记录收支并在月底复盘。请先确认记录方式、提醒频率和完成条件。'],
        ['目标示例 · 邮箱整理', '每周处理重要邮件并维护待办清单。', '帮我设立一个每周邮箱整理目标。先确认邮箱连接器、每周时间和完成条件，再开始追踪。'],
        ['目标示例 · 股票跟踪', '持续跟踪关注标的，按约定周期汇总变化。', '帮我设立一个股票跟踪目标。先询问标的、跟踪周期、信息来源和提醒条件。'],
      ];
      const section = node('section', 'starter-examples');
      section.setAttribute('aria-label', page === 'ideas' ? '点子示例' : '目标示例');
      for (const [name, summary, prompt] of examples) {
        const card = node('button', 'starter-example');
        card.type = 'button';
        card.append(node('strong', '', name), node('span', '', summary), node('span', 'starter-example-action', '带入主对话 →'));
        card.addEventListener('click', () => workspaceDraft(prompt));
        section.append(card);
      }
      parent.append(section);
    }
  }
  for (const item of items) {
    const card = node('article', 'collection-card');
    card.setAttribute('data-collection', page);
    const kind = page === 'resources' ? resourceKind(item) : item.kind;
    if (kind) card.setAttribute('data-kind', kind);
    const kindLabels = {image: '图片', video: '视频', result: '对话成果', artifact: '成果', memory: '记忆', thread: '对话', goal: '目标', file: '文件', space: '空间', app: '小程序'};
    const title = item.title || item.name || (page === 'ideas' ? '新点子' : page === 'goals' ? '未命名目标' : '未命名资源');
    card.append(node('span', 'collection-kind', kindLabels[kind] || (page === 'ideas' ? '可执行点子' : page === 'goals' ? '目标' : '资源')),
      node('h3', '', title));
    const summary = item.summary || item.description || item.rationale || '';
    if (summary) card.append(node('p', page === 'ideas' && item.rationale ? 'collection-reason' : '', summary));
    if (page === 'ideas' && item.rationale && item.rationale !== summary) {
      const reason = node('details', 'idea-reason');
      reason.dataset.unitId = 'idea-' + item.id;
      reason.append(node('summary', '', '为什么推荐'), node('p', '', item.rationale));
      card.append(reason);
    }
    const meta = node('div', 'collection-meta');
    if (item.updatedAt) meta.append(node('time', 'page-caption', `更新于 ${formatTime(item.updatedAt, true)}`));
    if (page === 'ideas' && item.expiresAt) meta.append(node('time', 'page-caption', `有效至 ${formatTime(item.expiresAt, true)}`));
    if (page === 'ideas' && Number.isFinite(Number(item.itemCount)) && Number(item.itemCount) > 1) meta.append(node('span', 'page-caption', `${Number(item.itemCount)} 项行动`));
    if (page === 'goals') {
      const state = {proposed: '等待确认', active: item.dueAt ? '已计划' : '进行中', paused: '已暂停', cancelled: '已取消', completed: '已完成'};
      meta.append(node('span', 'page-caption', state[item.status] || statusLabels[item.status] || '待安排'));
      if (item.dueAt) meta.append(node('time', 'page-caption', `期限 ${formatTime(item.dueAt, true)}`));
      if (Array.isArray(item.steps) && item.steps.length) {
        const complete = item.steps.filter(step => step.done || step.status === 'completed').length;
        meta.append(node('span', 'page-caption', `${complete}/${item.steps.length} 步`));
        const steps = node('div', 'goal-steps');
        for (const step of item.steps) {
          const row = node('div', 'goal-step');
          row.append(node('span', '', `${step.status === 'completed' ? '✓' : '○'} ${step.title}`));
          if (item.status === 'active' || item.status === 'paused') {
            row.append(button(step.status === 'completed' ? '撤销' : '完成', () => void workspaceAction('goal.step', {
              id: item.id, stepId: step.id, status: step.status === 'completed' ? 'pending' : 'completed',
            })));
          }
          steps.append(row);
        }
        const progress = node('progress', 'goal-progress');
        progress.max = item.steps.length;
        progress.value = complete;
        progress.setAttribute('aria-label', title + '完成进度');
        card.append(progress, steps);
      }
    }
    if (meta.childElementCount) card.append(meta);
    const actions = node('div', 'card-actions collection-actions');
    const pending = (workspace.actions || []).some(action => action.targetId === item.id && action.status === 'queued');
    const act = (label, action, extra) => {
      const control = button(label, () => void workspaceAction(action, {id: item.id, ...extra}));
      control.disabled = pending;
      actions.append(control);
    };
    if (page === 'ideas' && item.id && (!item.status || item.status === 'available')) {
      act('立即执行', 'idea.accept', {mode: 'run'});
      act('加入目标', 'idea.accept', {mode: 'goal'});
      act('忽略', 'idea.dismiss');
    } else if (page === 'resources' && item.attachment && item.sourceSessionId) {
      card.id = 'resource-' + item.attachment.id;
      card.append(attachmentCard(item.attachment, item.sourceSessionId, false));
    } else if (page === 'resources' && item.id) {
      act(item.pinned ? '取消置顶' : '置顶', 'resource.pin', {pinned: !item.pinned});
    } else if (page === 'goals' && item.status === 'proposed') {
      act('确认建立目标', 'goal.confirm');
      act('忽略提案', 'goal.dismiss');
    } else if (page === 'goals') {
      actions.append(button('带入主对话', () => workspaceDraft('请继续推进这个目标：' + title)));
    }
    if (item.sourceSessionId) actions.append(button('回到来源对话', () => selectSession(item.sourceSessionId)));
    card.append(actions);
    parent.append(card);
  }
  applyFilter?.();
}
function renderPage() {
  document.querySelectorAll('.nav [data-page]').forEach(item => {
    if (item.dataset.page === page) item.setAttribute('aria-current', 'page');
    else item.removeAttribute('aria-current');
  });
  const sessionTitle = knownSessions.find(item => item.id === activeSession)?.title || pageLabels.chat;
  $('view-title').textContent = page === 'chat' ? sessionTitle : pageLabels[page];
  $('chat-view').hidden = page !== 'chat';
  $('composer-wrap').hidden = page !== 'chat';
  $('page-view').hidden = page === 'chat';
  const changedPage = renderedPage !== page;
  const activeView = page === 'chat' ? $('chat-view') : $('page-view');
  if (renderedPage !== page) {
    activeView.classList.remove('page-transition');
    if (!reducedMotion.matches) requestAnimationFrame(() => activeView.classList.add('page-transition'));
    renderedPage = page;
  }
  if (page === 'chat') { renderMessages(); syncPetDock(); return; }
  syncPetDock();
  const root = $('page-view');
  const focusedPrompt = document.activeElement?.id === 'feed-prompt';
  if (focusedPrompt || document.activeElement?.matches('.library-search')) return;
  const previousTop = changedPage ? 0 : root.scrollTop;
  const previousTopic = root.querySelector('.reading-topic');
  if (previousTopic) topicExpanded = previousTopic.open;
  const openUnits = new Set([...root.querySelectorAll('details[open]')].map(item => item.dataset.unitId));
  root.replaceChildren();
  const inner = node('div', 'page-inner');
  if (page === 'feed') renderFeed(inner, openUnits);
  else renderCollection(inner);
  root.append(inner);
  for (const details of root.querySelectorAll('details')) if (openUnits.has(details.dataset.unitId)) {
    details.dataset.restored = 'true';
    details.open = true;
  }
  root.scrollTop = previousTop;
}
function render() { renderSessions(); renderPage(); renderEvents(); updateComposer(); }
let messageFrame;
function appendMessage(value, sessionId, replay = false) {
  if (!insertRecord(sessionMessages(sessionId), value, sessionId)) return;
  if (!replay && sessionId === activeSession && page === 'chat') {
    const event = value.body?.event;
    const echoed = pendingMessages(sessionId).some(message => message.client_msg_id === value.client_msg_id);
    if (['start', 'user'].includes(event?.kind) && event.status !== 'queued') {
      const current = {session: sessionId, runId: event.runId, hasFiles: Boolean(event.hasFiles || event.attachments?.length)};
      receipt = current;
      setTimeout(() => {
        if (receipt !== current) return;
        receipt = undefined;
        if (sessionId === activeSession && page === 'chat') renderEvents();
      }, 1800);
    }
    if (event?.kind === 'text' || event?.kind === 'file') liveRows.add('run:' + event.runId);
    else if (event?.kind === 'note' || event?.kind === 'user') liveRows.add([event.kind, event.sessionId, event.seq].join(':'));
    else if (!event && !echoed) liveRows.add(value.msg_id || value.seq);
  }
  const seq = Number(value.seq);
  seqBySession[sessionId] = Math.max(Number(seqBySession[sessionId]) || 0, seq);
  if (value.client_msg_id) outbox[sessionId] = pendingMessages(sessionId).filter(item => item.client_msg_id !== value.client_msg_id);
  const eventClientId = value.body?.event?.clientMsgId || value.body?.event?.client_msg_id;
  if (eventClientId) outbox[sessionId] = pendingMessages(sessionId).filter(item => item.client_msg_id !== eventClientId);
  if (!replay && (eventClientId || value.client_msg_id || value.body?.event?.kind === 'end')) persist();
  else schedulePersist();
  if (sessionId !== activeSession || messageFrame != null) return;
  messageFrame = requestAnimationFrame(() => {
    messageFrame = undefined;
    if (page === 'chat') renderMessages();
    renderEvents();
  });
}
async function refreshSessions() {
  const epoch = connectionEpoch;
  const value = await hubRequest('/api/sessions');
  if (epoch !== connectionEpoch) return;
  knownSessions = normalizeSessions(value.sessions);
  relayOnline = value.relayOnline === true;
  if (!activeSession || !knownSessions.some(item => item.id === activeSession)) {
    activeSession = MAIN_SESSION_ID;
  }
  schedulePersist();
  renderSessions();
  updateComposer();
}
async function refreshWorkspace() {
  if (workspaceBusy || !scaToken) return;
  const epoch = accountEpoch;
  workspaceBusy = true;
  try {
    const value = await hubRequest('/api/workspace');
    if (epoch !== accountEpoch) return;
    const previousActions = workspace.actions || [];
    workspace = value;
    relayOnline = value.relayOnline === true;
    mergeWorkspaceActions([...previousActions, ...(value.actions || [])]);
    persist();
    if (page !== 'chat') renderPage();
  } catch (error) { if (page !== 'chat') setNotice(clientErrorMessage(error, '暂时无法读取工作区，请稍后重试。'), true); }
  finally { workspaceBusy = false; }
}
async function loadHistory(sessionId, epoch) {
  const cursor = historyCursors[sessionId];
  let after = Number.isSafeInteger(cursor) && cursor > 0 && cursor <= Number(sessionMessages(sessionId).at(-1)?.seq) ? cursor : 0;
  while (epoch === connectionEpoch) {
    const result = await hubRequest(`/api/history?${new URLSearchParams({session: sessionId, after: String(after), limit: '200'})}`);
    if (epoch !== connectionEpoch) return;
    for (const item of result.messages || []) appendMessage(item, sessionId, true);
    const next = Number(result.next_seq);
    if (!Number.isSafeInteger(next) || next <= after) return;
    historyCursors[sessionId] = next;
    schedulePersist();
    if (!result.has_more) return;
    after = next;
  }
}
function scheduleReconnect() {
  clearTimeout(reconnectTimer);
  if (!scaToken) return;
  const delay = Math.min(30000, 1000 * 2 ** Math.min(reconnectAttempt++, 5));
  reconnectTimer = setTimeout(() => void connect(), delay);
}
function sendPending() {
  if (!connected()) return;
  for (const item of pendingMessages()) {
    const modelId = item.model_id && item.model_id !== 'auto' ? item.model_id : undefined;
    socket.send(JSON.stringify({
      type: 'msg',
      kind: 'text',
      client_msg_id: item.client_msg_id,
      body: item.body,
      ...(item.model_policy ? {model_id: item.model_policy.main.model, model_policy: item.model_policy} : modelId ? {model_id: modelId} : {}),
      ...(item.attachments?.length ? {attachments: item.attachments.map(file => file.id)} : {}),
    }));
  }
}
async function connect() {
  const epoch = ++connectionEpoch;
  clearTimeout(reconnectTimer);
  clearTimeout(ticketTimer);
  const previous = socket;
  socket = undefined;
  previous?.close();
  setConnectionState('正在连接…');
  try {
    const target = await ensureHubTicket();
    if (epoch !== connectionEpoch) return;
    await refreshSessions();
    if (epoch !== connectionEpoch) return;
    void refreshHosts();
    activeSession ||= MAIN_SESSION_ID;
    knownSessions = normalizeSessions(knownSessions);
    persist();
    render();
    await loadHistory(activeSession, epoch);
    if (epoch !== connectionEpoch) return;
    const sessionId = activeSession;
    const base = new URL('/ws', target.endpoint);
    base.protocol = base.protocol === 'https:' ? 'wss:' : 'ws:';
    base.search = new URLSearchParams({session: sessionId, token: target.token}).toString();
    const connection = new WebSocket(base);
    socket = connection;
    connection.onopen = () => {
      if (epoch !== connectionEpoch) { connection.close(); return; }
      connection.send(JSON.stringify({type: 'hello', token: target.token, since_seq: Number(seqBySession[sessionId]) || 0}));
    };
    connection.onmessage = message => {
      if (epoch !== connectionEpoch) return;
      let value;
      try { value = JSON.parse(message.data); } catch { return; }
      if (value.type === 'welcome') {
        reconnectAttempt = 0;
        relayOnline = value.relay_online === true;
        if (Array.isArray(value.hosts)) applyHosts(value);
        setConnectionState(onlineLabel(), true);
        if (notice && /连接|重连|断开|中断/u.test(notice)) setNotice('');
        if (Number(value.last_seq) > (historyCursors[sessionId] || 0)) {
          void loadHistory(sessionId, epoch).catch(() => {
            if (epoch === connectionEpoch) connection.close();
          });
        }
        sendPending();
        ticketTimer = setTimeout(() => { hubTokenExpiresAt = 0; void connect(); }, Math.max(1000, hubTokenExpiresAt - Date.now() - 15000));
        if (relayOnline) renderEvents();
        else setPetState('offline', '等待运行主机', '主机重新上线后可以继续处理。');
        void refreshWorkspace();
      } else if (value.type === 'msg' || value.type === 'runtime') {
        appendMessage(value.type === 'runtime' ? {...value, kind: 'runtime', body: {event: value.event}} : value, sessionId);
        if (Number.isSafeInteger(value.seq)) connection.send(JSON.stringify({type: 'ack', last_seq: value.seq}));
      } else if (value.type === 'sessions') {
        knownSessions = normalizeSessions(value.items);
        persist(); renderSessions(); renderPage(); updateComposer();
      } else if (value.type === 'hosts') applyHosts(value);
      else if (value.type === 'workspace') void refreshWorkspace();
      else if (value.type === 'workspace_action') {
        mergeWorkspaceActions([value]);
        persist();
        if (page !== 'chat') renderPage();
        void refreshWorkspace();
      }
      else if (value.type === 'presence' && value.role === 'relay') {
        relayOnline = value.state === 'online';
        if (relayOnline) renderEvents();
        else setPetState('offline', '等待运行主机', '主机重新上线后可以继续处理。');
        if (sessionId === MAIN_SESSION_ID || hostState.state === 'ok') void refreshHosts();
        setConnectionState(onlineLabel(), true);
      } else if (value.type === 'error') {
        if (value.code === 'host_unavailable' || value.code === 'invalid_attachment') {
          const session = knownSessions.find(item => item.id === sessionId);
          if (session && value.code === 'host_unavailable') session.hostAvailable = false;
          if (sessionId === MAIN_SESSION_ID) void refreshHosts();
          const pending = pendingMessages(sessionId);
          const rejected = pending.findIndex(item => item.client_msg_id === value.client_msg_id);
          if (rejected >= 0) {
            const [item] = pending.splice(rejected, 1);
            const composer = $('body');
            composer.value = [composer.value, item.body].filter(Boolean).join('\n');
            pendingAttachments.push(...(item.attachments || []).filter(file => !pendingAttachments.some(item => item.id === file.id)));
            renderAttachments();
          }
          persist();
          renderMessages();
        }
        setNotice(value.message || '工作区操作失败。', true);
        if (value.code === 'unauthorized') { hubTokenExpiresAt = 0; connection.close(); }
      }
    };
    connection.onclose = event => {
      if (epoch !== connectionEpoch) return;
      socket = undefined;
      if (event?.code === 4401) hubTokenExpiresAt = 0;
      setConnectionState('连接已断开，正在重连…');
      setPetState('offline', '正在重连', '连接恢复后会自动同步消息。');
      setNotice('连接已断开，正在自动重连并恢复历史消息…', true);
      scheduleReconnect();
    };
    connection.onerror = () => {
      if (epoch === connectionEpoch) setConnectionState('连接中断，正在重试…');
    };
  } catch (error) {
    if (epoch !== connectionEpoch) return;
    const msg = clientErrorMessage(error, '暂时无法连接桌面工作区。');
    setConnectionState(msg);
    setNotice(msg, true);
    $('settings').hidden = false;
    $('connection-toggle').setAttribute('aria-expanded', 'true');
    scheduleReconnect();
  }
}
function closeMobilePanels() {
  shell.classList.remove('show-sidebar', 'show-inspector');
  $('mobile-shade').hidden = true;
  $('inspector-toggle').setAttribute('aria-expanded', String(inspectorIsOpen()));
  syncPetDock();
}
function inspectorIsOpen() {
  return window.matchMedia('(min-width:1081px)').matches
    ? !shell.classList.contains('hide-inspector')
    : shell.classList.contains('show-inspector');
}
function syncPetDock() {
  const dock = $('pet-dock-slot');
  if (!dock) return;
  const showDock = page === 'chat' && !inspectorIsOpen();
  dock.hidden = !showDock;
  if (showDock) pet.moveTo($('pet-dock-slot'), {compact: true});
  else pet.moveTo($('pet-slot'), {compact: false});
}
function setInspector(open) {
  if (window.matchMedia('(min-width:1081px)').matches) {
    shell.classList.toggle('hide-inspector', !open);
    shell.classList.remove('show-inspector');
  } else {
    shell.classList.toggle('show-inspector', open);
    shell.classList.remove('show-sidebar');
    $('mobile-shade').hidden = !open;
  }
  $('inspector-toggle').setAttribute('aria-expanded', String(open));
  syncPetDock();
}
function openSettingsDrawer() {
  $('settings').hidden = false;
  $('connection-toggle').setAttribute('aria-expanded', 'true');
  void checkUpdate();
  if (window.matchMedia('(max-width:760px)').matches) {
    shell.classList.remove('show-inspector');
    shell.classList.add('show-sidebar');
    $('mobile-shade').hidden = false;
    $('menu-toggle').setAttribute('aria-expanded', 'true');
    syncPetDock();
  } else {
    shell.classList.remove('hide-sidebar');
    $('menu-toggle').setAttribute('aria-expanded', 'true');
  }
  $('settings').scrollIntoView({block: 'nearest', behavior: scrollBehavior()});
}
function selectSession(id) {
  const targetId = id || MAIN_SESSION_ID;
  page = 'chat';
  if (targetId === activeSession) { renderPage(); closeMobilePanels(); return; }
  cancelSpeech();
  sendingFiles?.abort();
  pendingAttachments = [];
  renderAttachments();
  activeSession = targetId;
  persist(); render(); closeMobilePanels();
  setNotice(knownSessions.find(item => item.id === targetId)?.hostAvailable === false ? '此会话保存在另一台桌面。原主机连接后可以续聊。' : '');
  if (scaToken) void connect();
}
async function createSession() {
  if (!accountId) { openSettingsDrawer(); setNotice('请先使用 SCA 账户登录。', true); return; }
  if (creating) return;
  creating = true;
  try {
    const created = await hubRequest('/api/sessions', {method: 'POST', body: JSON.stringify({title: '新的对话'})});
    knownSessions = normalizeSessions([created, ...knownSessions]);
    selectSession(created.id);
    $('body').focus();
  } catch (error) { setNotice(clientErrorMessage(error, '暂时无法创建对话，请稍后重试。'), true); }
  finally { creating = false; }
}
function logout() {
  cancelSpeech();
  sendingFiles?.abort();
  pendingAttachments = [];
  clearFilePreviews();
  renderAttachments();
  $('archive-dialog').close();
  $('body').value = '';
  persist();
  connectionEpoch++;
  accountEpoch++;
  clearTimeout(reconnectTimer); clearTimeout(ticketTimer);
  cancelDeviceLogin();
  socket?.close(); socket = undefined;
  scaToken = hubEndpoint = hubToken = accountId = undefined;
  activeSession = MAIN_SESSION_ID;
  hubTokenExpiresAt = 0;
  accountMetadata = undefined;
  policy = restorePolicy();
  hostState = {state: 'unknown', defaultHostId: null, hosts: []};
  hostRequest++;
  hostSwitching = false;
  renderHosts();
  drawAccount();
  knownSessions = [{id: MAIN_SESSION_ID, title: MAIN_SESSION_TITLE}];
  messagesBySession = {}; seqBySession = {}; historyCursors = {}; outbox = {}; workspace = {};
  page = 'chat';
  currentWorkspaceActionId = undefined;
  $('page-view').replaceChildren();
  clearSavedScaToken();
  $('logout').hidden = true;
  $('login').hidden = false;
  $('settings').hidden = false;
  $('connection-toggle').setAttribute('aria-expanded', 'true');
  $('login-note').textContent = '授权后自动连接主对话。';
  $('body').value = '';
  setNotice(''); render(); setConnectionState('已退出 SCA 账户');
}

document.querySelectorAll('.nav [data-page]').forEach(item => item.addEventListener('click', () => {
  page = item.dataset.page;
  if (page === 'chat' && activeSession !== MAIN_SESSION_ID) {
    selectSession(MAIN_SESSION_ID);
    return;
  }
  renderPage(); closeMobilePanels();
  if (page !== 'chat') void refreshWorkspace();
}));
$('focus-main-chat')?.addEventListener('click', () => {
  selectSession(MAIN_SESSION_ID);
});
$('new-chat').addEventListener('click', () => void createSession());
$('open-archive').addEventListener('click', () => {
  if (!scaToken || !accountId) {
    openSettingsDrawer();
    setNotice('请先使用 SCA 账户登录。', true);
    return;
  }
  $('archive-id').value = MAIN_SESSION_ID;
  $('archive-messages').replaceChildren();
  $('archive-more').hidden = true;
  $('archive-dialog').showModal();
  void loadArchive(MAIN_SESSION_ID);
});
$('archive-form').addEventListener('submit', event => {
  event.preventDefault();
  void loadArchive($('archive-id').value.trim());
});
$('archive-more').addEventListener('click', () => void loadArchive(archiveSession, archiveCursor));
$('welcome-login').addEventListener('click', () => {
  openSettingsDrawer();
  if (!$('login').hidden && !$('login').disabled) void startDeviceLogin();
});
$('login').addEventListener('click', () => void startDeviceLogin());
$('open-login').addEventListener('click', () => { if (loginDevice?.verificationUrl) window.open(loginDevice.verificationUrl, '_blank', 'noopener,noreferrer'); });
$('cancel-login').addEventListener('click', cancelDeviceLogin);
$('logout').addEventListener('click', logout);
$('refresh-account').addEventListener('click', () => void refreshAccount());
$('refresh-hosts').addEventListener('click', () => void refreshHosts());
$('host-chip').addEventListener('click', openSettingsDrawer);
$('check-update').addEventListener('click', () => void checkUpdate({showDownloads: true}));
$('report-problem-open').addEventListener('click', () => {
  $('problem-status').textContent = '';
  $('problem-status').dataset.error = 'false';
  $('problem-dialog').showModal();
  $('problem-description').focus();
});
$('problem-close').addEventListener('click', () => $('problem-dialog').close());
$('problem-form').addEventListener('submit', async event => {
  event.preventDefault();
  const description = $('problem-description').value.trim();
  if (!description || description.length > 2000) return;
  const submit = $('problem-submit');
  const status = $('problem-status');
  submit.disabled = true;
  status.textContent = '正在提交…';
  status.dataset.error = 'false';
  try {
    const result = await hubRequest('/api/feedback', {method: 'POST', body: JSON.stringify({
      description, platform: 'web', appVersion: 'web',
    })});
    status.textContent = `已提交，反馈编号 ${result.id}。`;
    $('problem-description').value = '';
  } catch (error) {
    status.textContent = clientErrorMessage(error, '提交失败，请检查连接后重试。');
    status.dataset.error = 'true';
  } finally {
    submit.disabled = false;
  }
});
$('reconnect-button')?.addEventListener('click', () => {
  if (!scaToken) { void startDeviceLogin(); return; }
  reconnectAttempt = 0;
  void connect();
});
$('model-reset').addEventListener('click', () => {
  policy = restorePolicy();
  drawModels();
  persist();
});
$('connection-toggle').addEventListener('click', () => {
  $('settings').hidden = !$('settings').hidden;
  $('connection-toggle').setAttribute('aria-expanded', String(!$('settings').hidden));
  if (!$('settings').hidden) void checkUpdate();
});
$('settings-shortcut')?.addEventListener('click', openSettingsDrawer);
$('font-toggle')?.addEventListener('click', () => {
  setLargeFont(!document.documentElement.classList.contains('large-font'));
});
$('menu-toggle').addEventListener('click', () => {
  if (window.matchMedia('(min-width:761px)').matches) {
    shell.classList.toggle('hide-sidebar');
    $('menu-toggle').setAttribute('aria-expanded', String(!shell.classList.contains('hide-sidebar')));
    return;
  }
  shell.classList.remove('show-inspector');
  shell.classList.toggle('show-sidebar');
  $('mobile-shade').hidden = !shell.classList.contains('show-sidebar');
  $('menu-toggle').setAttribute('aria-expanded', String(shell.classList.contains('show-sidebar')));
  syncPetDock();
});
$('inspector-toggle').addEventListener('click', () => {
  setInspector(!inspectorIsOpen());
});
$('inspector-close').addEventListener('click', () => {
  setInspector(false);
  if (window.matchMedia('(max-width:760px)').matches) closeMobilePanels();
});
$('mobile-shade').addEventListener('click', closeMobilePanels);
window.addEventListener('resize', syncPetDock, {passive: true});
$('body').addEventListener('input', updateComposer);
$('attachment-button').addEventListener('click', () => $('attachment-input').click());
$('attachment-input').addEventListener('change', event => {
  addAttachments(event.currentTarget.files);
  event.currentTarget.value = '';
});
$('file-dialog').addEventListener('close', () => {
  if (!$('file-dialog').open) releaseFileDialog();
});
$('mic-button').addEventListener('click', () => void recordSpeech());
$('send').addEventListener('submit', event => {
  event.preventDefault();
  if (!$('send-button').disabled) void submitComposer();
});
$('stop-button').addEventListener('click', () => {
  const runId = chatView(sessionMessages()).active;
  if (!connected()) {
    if (pendingMessages().length && !runId) {
      pendingMessages().length = 0;
      persist();
      renderMessages();
      setNotice('已取消待发送消息。');
      return;
    }
    setNotice('当前未连接，连接恢复后可停止桌面上的运行。', true);
    return;
  }
  socket.send(JSON.stringify({type: 'stop', client_msg_id: crypto.randomUUID(), ...(runId ? {run_id: runId} : {})}));
  setNotice('已请求停止生成，正在等待桌面确认。');
});
$('body').addEventListener('keydown', event => {
  if (event.key === 'Enter' && !event.shiftKey && !event.isComposing) { event.preventDefault(); $('send').requestSubmit(); }
});
document.querySelectorAll('[data-prompt]').forEach(item => item.addEventListener('click', () => { $('body').value = item.dataset.prompt; updateComposer(); $('body').focus(); }));
window.addEventListener('online', () => { if (scaToken) void connect(); });
document.addEventListener('visibilitychange', () => {
  if (document.hidden) {
    if (persistTimer != null) persist();
  } else if (scaToken && !connected()) void connect();
  else if (scaToken) void refreshWorkspace();
});
refreshTimer = setInterval(() => {
  if (scaToken && !document.hidden) {
    void refreshWorkspace();
    if (connected()) {
      const current = activeSession;
      if (hostState.state !== 'unsupported') void refreshHosts();
      void refreshSessions().then(() => {
        if (current !== activeSession) void connect();
      }).catch(() => {});
    }
  }
}, 20000);
window.addEventListener('pagehide', persist);
if ('serviceWorker' in navigator) navigator.serviceWorker.register('/sw.js').catch(() => {});
try { setLargeFont(localStorage.getItem('ming.im.largeFont') === 'true'); } catch { /* Ignore */ }
drawAccount();
renderHosts();
render(); setConnectionState('未连接');
void prepareAndroidDownload();
try { scaToken = sessionStorage.getItem('ming.im.sca') || localStorage.getItem('ming.im.sca') || undefined; } catch { /* Login can stay in memory. */ }
if (scaToken) void connect();
