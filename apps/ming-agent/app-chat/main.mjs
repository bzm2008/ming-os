import { app, BrowserWindow, dialog, ipcMain, nativeTheme, protocol, session, shell } from 'electron';
import { spawn } from 'node:child_process';
import { lstat, readFile } from 'node:fs/promises';
import { mkdirSync } from 'node:fs';
import { join } from 'node:path';
import { createHash } from 'node:crypto';
import { desktopDirectory } from '../lib/state.mjs';
import { createFeedRuntime } from '../lib/feed-runtime.mjs';
import { DesktopImRelay } from '../lib/im-relay.mjs';
import { fileURLToPath } from 'node:url';
import { DesktopController } from '../lib/desktop-controller.mjs';
import { attachWorkspace } from '../lib/workspace-runtime.mjs';
import { createFeishuLink } from '../lib/connector-feishu-link.mjs';
import { createConnectorLinks } from '../lib/connector-link.mjs';
import { createConnectorRuntime } from '../lib/connector-runtime.mjs';
import { accountModelId, getAccount, getAccountStatus, getImSession, startLogin, pollLogin, logout, transcribeSpeech, systemAccountManager } from '../lib/sca-account.mjs';
import { normalizeVerification } from './shell-security.mjs';
import { LibraryFiles } from '../lib/library-files.mjs';
import { checkMingUpdate, downloadMingUpdate, installerArguments, linuxInstallerCommand } from './ming-update.mjs';
import { normalizeHosts, hostIdPattern } from './workspace-view.mjs';

const origin = 'ming-chat://ui';
const pageUrl = origin + '/index.html';
const assets = new Map([
  ['/index.html', 'text/html'],
  ['/styles.css', 'text/css'],
  ['/app.js', 'text/javascript'],
  ['/dom.mjs', 'text/javascript'],
  ['/settings.mjs', 'text/javascript'],
  ['/catalog-view.mjs', 'text/javascript'],
  ['/settings.css', 'text/css'],
  ['/conversation.mjs', 'text/javascript'],
  ['/workspace-view.mjs', 'text/javascript'],
  ['/remote-main-view.mjs', 'text/javascript'],
  ['/reactions.mjs', 'text/javascript'],
  ['/reactions.css', 'text/css'],
  ['/pet.mjs', 'text/javascript'],
  ['/pet.css', 'text/css'],
  ['/assets/ming-tea-icon.png', 'image/png'],
  ...['github','feishu','gitee'].map(provider => ['/assets/connector-' + provider + '.png', 'image/png']),
  ...['idle', 'thinking', 'working', 'waiting', 'completed', 'failed']
    .map(phase => ['/assets/ming-tea-' + phase + '.webp', 'image/webp']),
  ...['idle', 'thinking', 'working', 'waiting', 'completed', 'failed', 'acknowledged', 'image', 'video', 'research']
    .flatMap(action => [
      ['/assets/ming-tea-' + action + '.gif', 'image/gif'],
      ['/assets/ming-tea-' + action + '-still.png', 'image/png'],
    ]),
]);
const assetHeaders = {
  'Content-Security-Policy': "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; base-uri 'none'; form-action 'none'; frame-ancestors 'none'",
  'X-Content-Type-Options': 'nosniff',
  'Referrer-Policy': 'no-referrer',
};
protocol.registerSchemesAsPrivileged([{ scheme: 'ming-chat', privileges: { standard: true, secure: true, supportFetchAPI: true } }]);

const controller = new DesktopController();
const runtime = attachWorkspace(controller);
const { workspace } = runtime;
const library = await new LibraryFiles().initialize();
let feed = createFeedRuntime();
const watchFeed = () => feed.on('changed', detail => notify('ming-chat:workspace-changed', detail));
watchFeed();
let feedUserId;
const relay = new DesktopImRelay(controller, {
  mainSessionId: () => workspace.mainId(),
  async onIdentity(userId) {
    if (feedUserId === userId) return;
    if (feedUserId) connectors?.invalidateImProviders();
    const defaultOwner = relay.store.get('feed_default_owner');
    if (!defaultOwner) relay.store.set('feed_default_owner', userId);
    const directory = !defaultOwner || defaultOwner === userId ? desktopDirectory('desktop') :
      join(desktopDirectory('desktop'), 'account-' + createHash('sha256').update(userId).digest('hex').slice(0, 24));
    mkdirSync(directory, {recursive: true, mode: 0o700});
    await feed.close();
    feed = createFeedRuntime({directory});
    feedUserId = userId;
    watchFeed();
    notify('ming-chat:workspace-changed', {scope: 'feed'});
    tickConnectors();
  },
  workspaceSnapshot(context) {
    const {days, ...remoteFeed} = feed.snapshot({limit: 10});
    return {feed: remoteFeed, ...runtime.remoteCollections(context)};
  },
  workspaceAction(action, payload, context) {
    if (action.startsWith('feed.') && workspaceActions.has(action)) return workspaceActions.get(action)(payload);
    const result = runtime.remoteAction(action, payload, context);
    if (action === 'idea.accept') tickWorkspace();
    return result;
  },
});
let relayStatus;
let hostCache = null;
let hostRevision = 0;
relay.on('status', status => {
  const changed = relayStatus?.online !== status.online;
  relayStatus = status;
  if (changed) notify('ming-chat:relay-status', {online: status.online === true});
});

// Reads the account's host routing with the relay's existing short-lived SCA ticket (im:relay may GET, never PUT).
async function readHosts() {
  const revision = hostRevision;
  const selfHostId = relay.store.hostId;
  if (!relay.verifiedOwner() && relayStatus?.online !== false) await relay.tick();
  const current = relay.verifiedOwner() ? relay.session : undefined;
  const cached = hostCache && (!current || hostCache.userId === current.userId) ? hostCache : null;
  const fallback = status => ({status, selfHostId, defaultHostId: cached?.defaultHostId ?? null, hosts: cached?.hosts ?? [], cached: Boolean(cached)});
  if (!current) return fallback(relayStatus ? 'offline' : 'connecting');
  const hub = new URL(current.hubUrl);
  let response;
  try {
    response = await fetch(new URL('/api/hosts', hub), {headers: {Authorization: `Bearer ${current.token}`, accept: 'application/json'},
      cache: 'no-store', redirect: 'error', signal: AbortSignal.timeout(8000)});
  } catch {
    return fallback('offline');
  }
  const value = await response.json().catch(() => ({}));
  if (revision !== hostRevision) {
    return {status: 'connecting', selfHostId, defaultHostId: hostCache?.defaultHostId ?? null, hosts: hostCache?.hosts ?? []};
  }
  if (relay.session?.userId !== current.userId) return fallback('connecting');
  if (response.status === 404 && value?.error === 'not_found') {
    hostCache = null;
    return {status: 'unsupported', selfHostId, defaultHostId: null, hosts: []};
  }
  if (!response.ok) {
    if (response.status === 401) relay.invalidate();
    return fallback('offline');
  }
  hostCache = {userId: current.userId, ...normalizeHosts(value)};
  return {status: 'ok', selfHostId, defaultHostId: hostCache.defaultHostId, hosts: hostCache.hosts,
    ...(hub.protocol === 'https:' ? {switchUrl: hub.origin + '/'} : {})};
}
let connectors;
let signingOut = false;
try {
  connectors = createConnectorRuntime({
    imHubUrl: process.env.MING_IM_HUB_URL || '',
    imHubToken: process.env.MING_IM_HUB_TOKEN || '',
    imSession: getImSession,
    wechat: {
      controller,
      owner: () => signingOut || feedUserId !== relay.verifiedOwner() ? undefined : relay.verifiedOwner(),
      registerSession: (owner, sessionId) => relay.registerLocalSession(owner, sessionId),
    },
    wecom: {
      controller,
      owner: () => signingOut || feedUserId !== relay.verifiedOwner() ? undefined : relay.verifiedOwner(),
      registerSession: (owner, sessionId) => relay.registerLocalSession(owner, sessionId),
    },
    qq: {
      controller,
      owner: () => signingOut || feedUserId !== relay.verifiedOwner() ? undefined : relay.verifiedOwner(),
      registerSession: (owner, sessionId) => relay.registerLocalSession(owner, sessionId),
    },
    feishuBot: {
      controller,
      owner: () => signingOut || feedUserId !== relay.verifiedOwner() ? undefined : relay.verifiedOwner(),
      registerSession: (owner, sessionId) => relay.registerLocalSession(owner, sessionId),
    },
    openExternal: url => shell.openExternal(url),
  });
} catch (error) {
  console.error('无法打开连接器存储。', error.code || error.name);
}
const connectorLinks = connectors ? createConnectorLinks({runtime: connectors}) : null;
const feishuLink = connectors ? createFeishuLink({runtime:connectors}) : null;
let window;
let login;
let loginEpoch = 0;
let systemRevision;
let accountRefresh;
let quitting = false;
let workspaceTimer;

function boundedText(value, limit, label) {
  if (typeof value !== 'string' || !value.trim() || value.length > limit) throw new Error(label);
  return value;
}

const id = value => boundedText(value, 512, '会话或操作标识无效。');
const displayValue = value => typeof value === 'string' || typeof value === 'number' ? value : undefined;

function publicAccount(account, managedBySystem = false) {
  const models = Array.isArray(account.models) ? account.models.slice(0, 100).filter(model =>
    typeof model?.id === 'string' && typeof model?.name === 'string').map(model => ({
      id: model.id, name: model.name, available: model.available !== false,
      ...(Number.isSafeInteger(model.contextTokens) ? {contextTokens: model.contextTokens} : {}),
      ...(typeof model.billingMode === 'string' ? {billingMode: model.billingMode} : {}),
      ...(typeof model.billingHint === 'string' ? {billingHint: model.billingHint} : {}),
      ...(typeof model.billingUnit === 'string' ? {billingUnit: model.billingUnit} : {}),
      ...(typeof model.currency === 'string' ? {currency: model.currency} : {}),
      ...(typeof model.priceBasis === 'string' ? {priceBasis: model.priceBasis} : {}),
      ...(typeof model.requiresTier === 'string' ? {requiresTier: model.requiresTier} : {}),
      ...Object.fromEntries(['paygInputPer1m', 'paygOutputPer1m', 'inputRmbPer1m', 'outputRmbPer1m', 'paygCallPrice', 'callPrice']
        .filter(key => Number.isFinite(model[key]) && model[key] >= 0 && model[key] < 1e12)
        .map(key => [key, model[key]])),
      ...Object.fromEntries(['inputPrice', 'outputPrice', 'callPrice']
        .filter(key => Number.isFinite(model[key]) && model[key] >= 0 && model[key] < 1e12)
        .map(key => [key, model[key]])),
      ...(typeof model.unavailableReason === 'string' ? {unavailableReason: model.unavailableReason} : {}),
    })) : [];
  return {managedBySystem, loggedIn: account.loggedIn === true, username: displayValue(account.username),
    usage: account.usage, plan: account.plan, autoFree: account.autoFree, models,
    error: displayValue(account.error)};
}

function handle(channel, fn) {
  ipcMain.handle('ming-chat:' + channel, (event, ...args) => {
    const contents = window?.webContents;
    const frame = event.senderFrame;
    if (!contents || event.sender !== contents || !frame || frame.parent || frame.url !== pageUrl) {
      throw new Error('此窗口无法调用助理。');
    }
    return fn(...args);
  });
}

handle('list', () => controller.listSessions());
handle('create', () => controller.createSession());
handle('open', sessionId => controller.openSession(id(sessionId)));
handle('send', (sessionId, text, options = {}) => {
  const session = id(sessionId);
  const message = boundedText(text, 40_000, '请输入 40000 字符以内的消息。');
  return controller.send(session, message, options);
});
handle('stop', sessionId => controller.stop(id(sessionId)));

handle('artifact', (sessionId, appId) => controller.openApp(id(sessionId), id(appId)));
handle('detail', (sessionId, runId, toolCallId) => controller.getDetail(id(sessionId), id(runId), id(toolCallId)));

function tickConnectors() {
  if (quitting || !connectors) return;
  void connectors.drainIm().catch(error => console.error('无法更新飞书回复队列。', error?.code || error?.name));
  void connectors.drainImProviders()?.catch(error => console.error('无法更新 IM 消息。', error?.code || error?.name));
}

function tickWorkspace() {
  void workspace.tick().catch(error => console.error('无法检查工作区目标。', error.code || error.name));
}

function notify(channel, value) {
  const contents = window?.webContents;
  if (contents && !contents.isDestroyed() && contents.getURL() === pageUrl) contents.send(channel, value);
}

workspace.on('changed', detail => notify('ming-chat:workspace-changed', detail));

const workspaceReads = new Set([
  'home', 'history.search', 'side.list', 'resource.use', 'resource.list', 'resource.status', 'resource.detail', 'library.list',
  'reaction.list', 'activity.list', 'activity.get', 'idea.list', 'memory.list', 'memory.sources', 'settings.get',
  'feed.list', 'feed.preferences',
]);
const memoryAction = action => payload => runtime.memorySettings(action, payload);
const workspaceActions = new Map([
  ['feed.list', payload => feed.snapshot(payload)],
  ['feed.preferences', () => feed.preferences()],
  ['feed.prompt', payload => feed.setPrompt(payload)],
  ['feed.generate', () => feed.startGeneration()],
  ['feed.read', payload => feed.markRead(payload)],
  ['feed.react', payload => feed.react(payload)],
  ['feed.seen', payload => feed.recordSeen(payload)],
  ['feed.tap', payload => feed.recordTap(payload)],
  ['home', () => workspace.home()],
  ['history.search', ({ query }) => workspace.history(query)],
  ['side.list', ({ sessionId }) => workspace.sides(id(sessionId))],
  ['side.open', payload => workspace.openSide(payload)],
  ['side.return', payload => workspace.returnSide(payload)],
  ['goal.save', payload => workspace.saveGoal(payload)],
  ['goal.status', payload => workspace.goalStatus(payload)],
  ['goal.run', payload => workspace.queueGoal(payload)],
  ['activity.list', payload => workspace.activities(payload)],
  ['activity.get', payload => workspace.getActivity(payload)],
  ['idea.list', payload => workspace.ideas(payload)],
  ['idea.accept', payload => workspace.acceptIdea(payload)],
  ['idea.dismiss', payload => workspace.dismissIdea(payload)],
  ['prefs', payload => workspace.setPrefs(payload)],
  ['resource.list', ({ query }) => workspace.resources(query)],
  ['resource.save', payload => workspace.saveResource(payload)],
  ['resource.status', payload => workspace.resourceStatus(payload)],
  ['resource.detail', payload => workspace.resourceDetail(payload)],
  ['resource.remove', payload => workspace.removeResource(payload)],
  ['resource.pin', payload => workspace.pinResource(payload)],
  ['resource.use', payload => workspace.useResource(payload)],
  ['resource.file', async () => {
    const selected = await dialog.showOpenDialog(window, { properties: ['openFile'] });
    if (selected.canceled || !selected.filePaths[0]) return null;
    return workspace.saveFile(selected.filePaths[0]);
  }],
  ['resource.open', async ({ id: resourceId }) => {
    const record = workspace.getResource(id(resourceId));
    if (record.type === 'app') return controller.openApp(record.sourceSessionId || workspace.mainId(), record.appId);
    if (record.type === 'result') return {
      sessionId: record.sourceSessionId, messageId: record.sourceMessageId,
    };
    if (record.type !== 'file' || !(await lstat(record.path)).isFile()) throw new Error('找不到此文件。');
    const error = await shell.openPath(record.path);
    if (error) throw new Error('无法打开此文件。');
    return true;
  }],
  ['library.list', payload => library.list(payload)],
  ['library.open', async payload => {
    const path = await library.open(payload);
    const error = await shell.openPath(path);
    if (error) throw new Error('无法打开资源库文件。');
    return true;
  }],
  ['library.import', async () => {
    const selected = await dialog.showOpenDialog(window, { properties: ['openFile', 'multiSelections'] });
    if (selected.canceled || !selected.filePaths.length) return null;
    return library.importFiles({ sourcePaths: selected.filePaths, section: 'your_files' });
  }],
  ['library.rename', payload => library.rename(payload)],
  ['library.remove', payload => library.remove(payload)],
  ['reaction.list', payload => runtime.listReaction(payload)],
  ['reaction.set', payload => runtime.setReaction(payload)],
  ...['memory.list', 'memory.sources', 'memory.save', 'memory.update', 'memory.delete', 'settings.get', 'settings.set']
    .map(action => [action, memoryAction(action)]),
]);

handle('workspace', async (action, payload = {}) => {
  if (!workspaceActions.has(action) || !payload || typeof payload !== 'object' || Array.isArray(payload)) {
    throw new Error('工作区操作无效。');
  }
  const result = await workspaceActions.get(action)(payload);
  if (!workspaceReads.has(action) && action !== 'reaction.set') {
    workspace.notifyChanged(action.startsWith('memory.') && typeof payload.sessionId === 'string' ?
      { scope: 'memory', sessionId: payload.sessionId } : undefined);
  }
  if (['goal.save', 'goal.status', 'goal.run', 'idea.accept'].includes(action)) tickWorkspace();
  return result;
});

// Inbound Feishu delivery (receiveFeishu) is never reachable from the renderer.
const connectorActions = new Set([
  'connector.list', 'connector.account.save', 'connector.account.remove', 'connector.method.set', 'connector.invoke',
  'im.bot.list', 'im.bot.save', 'im.bot.remove', 'im.inbox.list', 'im.reply.list',
  'im.reply.preview', 'im.reply.confirm', 'im.health',
  'connector.write.preview', 'connector.write.commit', 'connector.write.status', 'connector.write.revoke',
  'mcp.server.list', 'mcp.server.save', 'mcp.server.remove', 'mcp.tools.list',
  'mcp.call.preview', 'mcp.call.list', 'mcp.call.commit', 'mcp.call.status', 'mcp.call.revoke',
  'mcp.catalog.list', 'mcp.catalog.attach', 'mcp.link.start', 'mcp.link.status', 'mcp.link.disconnect', 'mcp.link.open',
  'im.binding.list', 'im.binding.start', 'im.binding.status', 'im.binding.verify', 'im.binding.cancel', 'im.binding.disconnect',
  'im.bind.list', 'im.bind.start', 'im.bind.status', 'im.bind.cancel', 'im.bind.disconnect',
]);
const connectorMessages = new Map([
  ['invalid_input', '连接器配置无效。'],
  ['not_found', '找不到对应的连接器账号或飞书机器人。'],
  ['permission_denied', '该账号尚未启用或未授权此方法。'],
  ['credentials_unavailable', '无法从系统密钥环读取连接器凭据。'],
  ['unsupported_method', '此连接器不提供该方法。'],
  ['upstream_denied', '服务拒绝了请求，请检查账号权限。'],
  ['rate_limited', '请求过于频繁，请稍后再试。'],
  ['upstream_error', '连接器服务暂时无法响应，请检查地址、权限和网络。'],
  ['response_too_large', '响应内容过大，无法读取。'],
  ['confirmation_required', '请核对详情后确认操作。'],
  ['credentials_unsupported', '该服务需要使用公开访问。'],
  ['closed', '连接器已关闭。'],
  ['unsupported_action', '此连接器操作不可用。'],
  ['authorization_required', '需要先完成授权。'],
  ['authorization_busy', '授权流程正在进行，请稍候。'],
  ['storage_unavailable', '连接器存储暂时不可用。'],
]);

function linkFor(provider) {
  const link = provider === 'github' ? connectorLinks : provider === 'feishu' ? feishuLink : null;
  if (!link) throw new Error('连接器无法启动。');
  return link;
}
handle('connector-link-start', provider => linkFor(provider).start());
handle('connector-link-status', provider => linkFor(provider).status());
handle('connector-link-open', provider => {
  const url = provider === 'github' ? 'https://github.com/login/device' : linkFor(provider).verificationUrl();
  if (!url) throw new Error('授权链接已过期，请重试。');
  return shell.openExternal(url);
});
handle('connector-provider-open', provider => {
  const pages = {feishu: 'https://open.feishu.cn/app', 'feishu-im': 'https://open.feishu.cn/app'};
  if (!pages[provider]) throw new Error('不支持此授权平台。');
  return shell.openExternal(pages[provider]);
});

handle('connector', async (action, payload = {}) => {
  if (!connectorActions.has(action) || !payload || typeof payload !== 'object' || Array.isArray(payload)) {
    throw new Error('连接器操作无效。');
  }
  if (!connectors) throw new Error('连接器存储不可用。');
  try {
    const result = await connectors.dispatch(action, payload);
    if (action === 'im.reply.preview' || action === 'im.reply.confirm') tickConnectors();
    if (result?.platform === 'wechat') tickConnectors();
    return result;
  } catch (error) {
    const known = error?.code === 'invalid_input' && typeof error.message === 'string' ? error.message
      : connectorMessages.get(error?.code);
    if (!known) console.error('连接器操作失败。', error?.code || error?.name);
    throw new Error(known || '连接器操作失败。');
  }
});

async function syncSystemAccount() {
  const status = await getAccountStatus();
  // Offline/locked-session errors do not prove the user changed identities.
  const revision = status.loggedIn && status.sessionRevision ? status.sessionRevision
    : !status.loggedIn && (!status.error || ['auth', 'expired'].includes(status.error)) ? 'signed-out' : undefined;
  if (revision !== undefined && revision !== systemRevision) {
    if (systemRevision !== undefined) {
      loginEpoch++;
      login = undefined;
      relay.invalidate();
      hostCache = null;
      hostRevision++;
      connectors?.invalidateImProviders();
    }
    systemRevision = revision;
    if (status.loggedIn) void relay.tick();
  }
  return status;
}

function refreshManagedAccount() {
  accountRefresh ??= syncSystemAccount().finally(() => { accountRefresh = undefined; });
  return accountRefresh;
}

handle('account', async options => {
  const managed = await systemAccountManager.available();
  if (managed) {
    const status = await refreshManagedAccount();
    if (!status.loggedIn && status.error !== 'not_found') return publicAccount(status, true);
  }
  return publicAccount(await getAccount({refresh: options?.refresh === true}), managed);
});
handle('account-system-open', () => systemAccountManager.open());
async function requireStandaloneLogin() {
  if (await systemAccountManager.available()) throw new Error('请在 Ming 设置 → 账户管理 Scallion 登录。');
}
handle('report-problem', async payload => {
  const description = typeof payload?.description === 'string' ? payload.description.trim() : '';
  if (!description || description.length > 2000) {
    throw new Error('请输入不超过 2000 字的问题描述。');
  }
  const session = await getImSession({role: 'connect'});
  const hub = new URL(session.hubUrl);
  if (hub.protocol !== 'https:' && !(hub.protocol === 'http:' && ['127.0.0.1', 'localhost', '[::1]'].includes(hub.hostname)) ||
      hub.username || hub.password || hub.search || hub.hash) throw new Error('SCA 返回的工作区地址无效。');
  const response = await fetch(new URL('/api/feedback', hub), {
    method: 'POST', headers: {Authorization: `Bearer ${session.token}`, 'content-type': 'application/json', accept: 'application/json'},
    body: JSON.stringify({description, platform: process.platform, appVersion: app.getVersion()}),
    cache: 'no-store', redirect: 'error', signal: AbortSignal.timeout(12000),
  });
  const value = await response.json().catch(() => ({}));
  if (!response.ok || typeof value.id !== 'string') throw new Error(response.status === 401 ? 'SCA 登录已过期，请重新登录后提交。' : '问题提交失败，请检查连接后重试。');
  return {id: value.id, createdAt: value.createdAt};
});
handle('model-get', async sessionId => {
  const session = id(sessionId);
  const previous = controller.getSessionModel(session);
  const modelId = accountModelId(await getAccount(), previous);
  if (modelId !== previous) controller.setSessionModel(session, modelId);
  return {modelId};
});
handle('model-set', async (sessionId, modelId) => {
  const account = await getAccount();
  if (!account.loggedIn) throw new Error('请先登录 SCA 账户。');
  const model = account.models?.find(entry => entry.id === modelId);
  if (!model || model.available === false) throw new Error('该模型目前不可用，请刷新主站模型列表。');
  return controller.setSessionModel(id(sessionId), model.id);
});
handle('login-start', async () => {
  await requireStandaloneLogin();
  const epoch = ++loginEpoch;
  login = undefined;
  const result = await startLogin();
  if (epoch !== loginEpoch) return null;
  if (!result?.deviceCode || !result.userCode || !result.verificationUrl) {
    throw new Error('服务未返回可用的登录信息。');
  }
  const verificationUrl = normalizeVerification(result.verificationUrl);
  const expiresIn = Math.max(1, Number(result.expiresIn) || 600);
  const interval = Math.max(1, Number(result.interval) || 5);
  login = { deviceCode: result.deviceCode, verificationUrl, expiresAt: Date.now() + expiresIn * 1000 };
  return { userCode: result.userCode, expiresIn, interval };
});
handle('login-open', async () => {
  await requireStandaloneLogin();
  if (!login || Date.now() >= login.expiresAt) throw new Error('登录码已过期。');
  return shell.openExternal(normalizeVerification(login.verificationUrl));
});
handle('login-poll', async () => {
  await requireStandaloneLogin();
  const current = login;
  if (!current || Date.now() >= current.expiresAt) {
    login = undefined;
    return { status: 'expired' };
  }
  const result = await pollLogin(current.deviceCode);
  if (login === current && !['pending', 'slow_down'].includes(result?.status)) login = undefined;
  if (result.status === 'approved') { relay.invalidate(); connectors?.invalidateImProviders(); void relay.tick(); }
  return { status: displayValue(result?.status) };
});
handle('logout', async () => {
  await requireStandaloneLogin();
  loginEpoch++;
  login = undefined;
  signingOut = true;
  relay.invalidate();
  hostCache = null;
  hostRevision++;
  connectors?.invalidateImProviders();
  try { await logout(); }
  finally { relay.invalidate(); signingOut = false; }
  return publicAccount(await getAccount());
});

handle('speech-transcribe', async ({audioBase64, mimeType} = {}) => {
  const epoch = loginEpoch;
  const result = await transcribeSpeech(audioBase64, mimeType);
  if (epoch !== loginEpoch) throw new Error('SCA 登录已切换，请重新录音。');
  return result;
});
handle('hosts', () => readHosts());
// Switches the account's default host. The im:relay ticket stays read-only (GET /api/hosts);
// this mutating call uses a separate short-lived im:connect ticket obtained from the broker,
// so the credential still never leaves the main process.
handle('select-host', async hostId => {
  if (typeof hostId !== 'string' || !hostIdPattern.test(hostId)) throw new Error('无效的主机 ID。');
  const current = hostCache;
  if (signingOut || !current?.hosts.some(host => host.id === hostId)) throw new Error('请刷新运行主机后重试。');
  const epoch = loginEpoch;
  const session = await getImSession({ role: 'connect' });
  if (epoch !== loginEpoch || session.userId !== current.userId) throw new Error('SCA 登录已切换，请重试。');
  const hub = new URL(session.hubUrl);
  if (hub.protocol !== 'https:' && !/^(localhost|127\.0\.0\.1|\[::1\])$/u.test(hub.hostname)) {
    throw new Error('主机服务地址不受信任。');
  }
  let response;
  try {
    response = await fetch(new URL('/api/hosts', hub), {
      method: 'PUT',
      headers: { Authorization: `Bearer ${session.token}`, 'content-type': 'application/json', accept: 'application/json' },
      body: JSON.stringify({ hostId }),
      cache: 'no-store', redirect: 'error', signal: AbortSignal.timeout(10000),
    });
  } catch {
    throw new Error('无法连接主机服务。');
  }
  const body = await response.json().catch(() => ({}));
  if (epoch !== loginEpoch) throw new Error('SCA 登录已切换，请重试。');
  if (!response.ok) {
    if (response.status === 401) relay.invalidate();
    throw new Error(typeof body?.message === 'string' && body.message ? body.message : `切换主机失败（${response.status}）。`);
  }
  const hosts = normalizeHosts(body);
  if (hosts.defaultHostId !== hostId) throw new Error('服务器未确认选择的运行主机，请刷新后重试。');
  hostRevision++;
  hostCache = {userId: session.userId, ...hosts};
  return {status: 'ok', selfHostId: relay.store.hostId, ...hosts,
    ...(hub.protocol === 'https:' ? {switchUrl: hub.origin + '/'} : {})};
});
handle('update-check', () => checkMingUpdate({ currentVersion: app.getVersion() }));
let updateDownload;
handle('update-download', expectedVersion => {
  if (updateDownload) throw new Error('已有更新正在下载。');
  updateDownload = (async () => {
    // Revalidate the manifest in the main process. The renderer supplies only the version it displayed.
    const update = await checkMingUpdate({currentVersion: app.getVersion()});
    if (update.status !== 'update_available' || update.latestVersion !== expectedVersion) {
      throw new Error('更新状态已变化，请重新检查。');
    }
    const file = await downloadMingUpdate(update, app.getPath('temp'));
    if (update.target === 'windows-x86_64') {
      const installer = spawn(file, installerArguments(update.target, process.pid), {
        detached: true,
        stdio: 'ignore',
        windowsHide: true,
      });
      await new Promise((resolve, reject) => {
        installer.once('spawn', resolve);
        installer.once('error', reject);
      });
      installer.unref();
      app.quit();
      return {opened: true, handedOff: true};
    }
    const linuxInstall = linuxInstallerCommand(update.target, file);
    if (linuxInstall) {
      const installer = spawn(linuxInstall.command, linuxInstall.args, {stdio: 'ignore'});
      const exitCode = await new Promise((resolve, reject) => {
        installer.once('error', reject);
        installer.once('exit', code => resolve(code));
      });
      if (exitCode !== 0) throw new Error(`安装程序退出（${exitCode ?? '未知'}）。`);
      app.quit();
      return {opened: true, handedOff: true};
    }
    const error = await shell.openPath(file);
    if (error) {
      shell.showItemInFolder(file);
      return {opened: false};
    }
    app.quit();
    return {opened: true, handedOff: true};
  })().finally(() => { updateDownload = undefined; });
  return updateDownload;
});
handle('open-external', value => {
  const url = new URL(boundedText(value, 2048, '外部地址无效。'));
  if (url.protocol !== 'https:') throw new Error('只允许打开 HTTPS 地址。');
  return shell.openExternal(url.toString());
});

controller.on('event', event => notify('ming-chat:event', event));

async function createWindow() {
  const profile = session.fromPartition('ming-chat');
  if (!profile.protocol.isProtocolHandled('ming-chat')) {
    await profile.protocol.handle('ming-chat', async ({ url, method }) => {
      const { pathname } = new URL(url);
      const type = assets.get(pathname);
      if (method !== 'GET' || !type || url !== origin + pathname) return new Response(null, { status: 404 });
      try {
        const bytes = await readFile(new URL('.' + pathname, import.meta.url));
        return new Response(bytes, { headers: { ...assetHeaders, 'Content-Type': type + '; charset=utf-8' } });
      } catch {
        return new Response(null, { status: 404 });
      }
    });
    profile.setPermissionCheckHandler((_webContents, permission, requestingOrigin, details) =>
      requestingOrigin === origin && permission === 'media' && details?.mediaType === 'audio');
    profile.setPermissionRequestHandler((_contents, permission, callback, details) =>
      callback(permission === 'media' && details?.requestingUrl === pageUrl && details?.mediaTypes?.includes('audio') &&
        !details.mediaTypes.includes('video')));
    profile.setDevicePermissionHandler(() => false);
    profile.on('will-download', event => event.preventDefault());
  }

  const chatWindow = new BrowserWindow({
    width: 1160, height: 820, minWidth: 360, minHeight: 420,
    backgroundColor: '#ffffff',
    title: '铭荼 · Ming Tea',
    icon: fileURLToPath(new URL('./assets/ming-tea-icon.png', import.meta.url)),
    webPreferences: {
      preload: fileURLToPath(new URL('./preload.cjs', import.meta.url)),
      session: profile, sandbox: true, contextIsolation: true, nodeIntegration: false, webviewTag: false, devTools: false,
    },
  });
  window = chatWindow;
  chatWindow.removeMenu();
  const contents = chatWindow.webContents;
  contents.setWindowOpenHandler(() => ({ action: 'deny' }));
  for (const kind of ['will-redirect', 'will-navigate', 'will-frame-navigate', 'will-attach-webview']) {
    contents.on(kind, event => event.preventDefault());
  }
  chatWindow.on('closed', () => { if (window === chatWindow) { window = undefined; } });
  await chatWindow.loadURL(pageUrl);
}

app.whenReady().then(async () => {
  nativeTheme.themeSource = 'light';
  if (process.platform === 'darwin') app.dock?.setIcon(fileURLToPath(new URL('./assets/ming-tea-icon.png', import.meta.url)));
  await createWindow();
  tickWorkspace();
  tickConnectors();
  relay.start();
  workspaceTimer = setInterval(() => {
    tickWorkspace();
    tickConnectors();
  }, 5000);
  workspaceTimer.unref();
}).catch(error => {
  console.error('无法启动Ming 助手。', error);
  app.quit();
});
app.on('activate', () => {
  if (!window && !quitting) void createWindow().catch(error => console.error(error));
});
app.on('window-all-closed', () => {
  if (process.platform !== 'darwin') app.quit();
});
app.on('before-quit', event => {
  if (quitting) return;
  quitting = true;
  connectorLinks?.close();
  feishuLink?.close();
  event.preventDefault();
  clearInterval(workspaceTimer);
  Promise.allSettled([Promise.resolve().then(() => connectors?.close()), relay.close(), feed.close()])
    .then(async results => {
      for (const result of results) if (result.status === 'rejected') console.error(result.reason);
      await runtime.close();
    }).catch(error => console.error(error)).finally(() => app.quit());
});
