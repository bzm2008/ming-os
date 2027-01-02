import { assertAvailable, modelPolicy } from '../lib/model-policy.mjs';
import { app, BrowserWindow, dialog, ipcMain, nativeTheme, protocol, session, shell } from 'electron';
import { spawn } from 'node:child_process';
import { copyFile, lstat, mkdir, readFile } from 'node:fs/promises';
import { mkdirSync } from 'node:fs';
import { join } from 'node:path';
import { createHash } from 'node:crypto';
import { desktopDirectory } from '../lib/state.mjs';
import { createFeedRuntime, generateFeedEdition } from '../lib/feed-runtime.mjs';
import { DesktopImRelay } from '../lib/im-relay.mjs';
import { fileURLToPath } from 'node:url';
import { DesktopController } from '../lib/desktop-controller.mjs';
import { workflowDesk, receiveCitation } from '../lib/workflow.mjs';
import { attachWorkspace } from '../lib/workspace-runtime.mjs';
import { createFeishuLink } from '../lib/connector-feishu-link.mjs';
import { createConnectorLinks } from '../lib/connector-link.mjs';
import { createConnectorRuntime } from '../lib/connector-runtime.mjs';
import { getAccount, getAccountState, getImSession, startLogin, pollLogin, logout, transcribeSpeech } from '../lib/sca-account.mjs';
import { openMingAccountSettings, usesMingSystemAccount, watchSystemAccount } from '../lib/system-account.mjs';
import { normalizeVerification } from './shell-security.mjs';
import { LibraryFiles } from '../lib/library-files.mjs';
import { chatFileCount, chatMediaResponse } from '../lib/chat-files.mjs';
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
  ['/nested-corners.mjs', 'text/javascript'],
  ['/workflow-view.mjs', 'text/javascript'],
  ['/workspace-view.mjs', 'text/javascript'],
  ['/remote-main-view.mjs', 'text/javascript'],
  ['/reactions.mjs', 'text/javascript'],
  ['/reactions.css', 'text/css'],
  ['/pet.mjs', 'text/javascript'],
  ['/pet.css', 'text/css'],
  ['/assets/ming-tea-icon.png', 'image/png'],
  ['/assets/tea-hills.svg', 'image/svg+xml'],
  ...['github','feishu','gitee'].map(provider => ['/assets/connector-' + provider + '.png', 'image/png']),
  ...['idle', 'thinking', 'working', 'waiting', 'completed', 'failed']
    .map(phase => ['/assets/ming-tea-' + phase + '.webp', 'image/webp']),
  ...['idle', 'thinking', 'working', 'waiting', 'completed', 'failed', 'acknowledged', 'image', 'video', 'research', 'document', 'organize', 'offline']
    .flatMap(action => [
      ['/assets/ming-tea-' + action + '.gif', 'image/gif'],
      ['/assets/ming-tea-' + action + '-still.png', 'image/png'],
    ]),
]);
const assetHeaders = {
  'Content-Security-Policy': "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; media-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'",
  'X-Content-Type-Options': 'nosniff',
  'Referrer-Policy': 'no-referrer',
};
protocol.registerSchemesAsPrivileged([{ scheme: 'ming-chat', privileges: { standard: true, secure: true, supportFetchAPI: true } }]);


// Register before the first top-level await. On Linux, re-entry must not start a
// second workspace, relay, or background scheduler. Ignore additional argv.
const workflows = workflowDesk({
  changed: initial => notify('ming-chat:workflow-changed', {initial}),
  async choosePath() {
    const result = await dialog.showSaveDialog(window, {
      title:'用 Papyrus 保存为新文档', defaultPath:join(app.getPath('documents'), '网页整理.docx'),
      filters:[{name:'Word 文档', extensions:['docx']}],
    });
    return result.canceled ? undefined : result.filePath;
  },
  async confirmCloud(record) {
    const {response} = await dialog.showMessageBox(window, {
      type:'question', title:'铭荼 · 单次联网授权', message:'仅将以下标题、网址和选区发给 Scallion 免费模型？',
      detail:[record.source.title,record.source.url,record.quote.text].join('\n\n'),
      buttons:['取消','确认本次发送'], defaultId:0, cancelId:0,
    });
    return response === 1;
  },
  async confirmUndo(path) {
    const {response} = await dialog.showMessageBox(window, {
      type:'question', title:'撤销另存', message:'将本次生成的未修改文件移入回收站？',
      detail:path, buttons:['保留','移入回收站'], defaultId:0, cancelId:0,
    });
    return response === 1;
  },
  trash:path => shell.trashItem(path),
});
let window;
let queuedCitation;
let rejectedCitation = false;
function receiveHandoff(data) {
  if (data?.record) {
    try { workflows.incoming(data.record); }
    catch { rejectedCitation = true; notify('ming-chat:workflow-changed', {rejected:true}); }
  }
  if (data?.invalid) {
    rejectedCitation = true;
    notify('ming-chat:workflow-changed', {rejected:true});
  }
  if (window && !window.isDestroyed()) {
    if (window.isMinimized()) window.restore();
    window.show();
    window.focus();
  }
}
if (process.platform === 'linux') {
  if (process.argv.includes('--ming-citation-stdin')) {
    try { queuedCitation = {record: receiveCitation()}; }
    catch { queuedCitation = {invalid:true}; }
  }
  if (!app.requestSingleInstanceLock(queuedCitation ?? {})) app.exit(0);
  app.on('second-instance', (_event, _argv, _cwd, data) => receiveHandoff(data));
  if (queuedCitation) receiveHandoff(queuedCitation);
  queuedCitation = undefined;
}

const controller = new DesktopController({account: getAccount, async createComputer(signal) {
  const {createComputer} = await import('./computer.mjs');
  return createComputer({BrowserWindow, session, dialog}, window, signal);
}});
const runtime = attachWorkspace(controller);
const { workspace } = runtime;
const library = await new LibraryFiles().initialize();
const systemManagedAccount = await usesMingSystemAccount();
const signedOutFeedDirectory = join(desktopDirectory('desktop'), 'signed-out');
let feedUserId;
let feed = createNewsFeed(systemManagedAccount ? signedOutFeedDirectory : desktopDirectory('desktop'), !systemManagedAccount);

function createNewsFeed(directory, scheduleDaily = true) {
  mkdirSync(directory, {recursive: true, mode: 0o700});
  // A scheduled edition must never start a potentially metered website search.
  const next = createFeedRuntime({directory, scheduleDaily: scheduleDaily && !systemManagedAccount,
    ...(systemManagedAccount ? {generate: async options => {
      const {revision} = await getAccountState();
      if (!revision) throw new Error('请在 Ming 账户登录后手动生成资讯。');
      return generateFeedEdition(options, {revision});
    }} : {})});
  next.on('changed', detail => {
    if (feed === next) notify('ming-chat:workspace-changed', detail);
  });
  return next;
}

function switchFeed(userId, directory, scheduleDaily) {
  const previous = feed;
  feed = createNewsFeed(directory, scheduleDaily);
  feedUserId = userId;
  notify('ming-chat:workspace-changed', {scope: 'feed'});
  return previous.close();
}

const relay = new DesktopImRelay(controller, {
  mainSessionId: () => workspace.mainId(),
  beforeSync: systemManagedAccount ? requireSystemAccount : undefined,
  async onIdentity(userId) {
    if (feedUserId === userId) return;
    if (feedUserId) connectors?.invalidateImProviders();
    const defaultOwner = relay.store.get('feed_default_owner');
    if (!defaultOwner) relay.store.set('feed_default_owner', userId);
    const directory = !defaultOwner || defaultOwner === userId ? desktopDirectory('desktop') :
      join(desktopDirectory('desktop'), 'account-' + createHash('sha256').update(userId).digest('hex').slice(0, 24));
    await switchFeed(userId, directory, true);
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
    imSession: getDesktopImSession,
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
let login;
let loginEpoch = 0;
let quitting = false;
let workspaceTimer;

function invalidateAccountCaches() {
  loginEpoch++;
  login = undefined;
  relay.invalidate();
  hostCache = null;
  hostRevision++;
  connectors?.invalidateImProviders();
}

const systemAccountMonitor = watchSystemAccount(async () => {
  try {
    return await getAccountState();
  } catch (error) {
    if (error.code !== 'not_found') throw error;
    const legacy = await getAccount();
    if (!legacy.loggedIn && legacy.error && legacy.error !== 'expired') throw error;
    return {loggedIn: legacy.loggedIn, revision: 'legacy:' + (legacy.username || '')};
  }
}, (loggedIn, wasLoggedIn) => {
  if (quitting) return;
  invalidateAccountCaches();
  if (wasLoggedIn) controller.stopCloudRuns();
  if (feedUserId) {
    void switchFeed(undefined, signedOutFeedDirectory, false).catch(error => console.error('无法关闭资讯工作区。', error.code || error.name));
  }
  notify('ming-chat:account-changed', {loggedIn});
  if (loggedIn) void relay.tick();
});

async function requireSystemAccount() {
  const authenticated = await systemAccountMonitor.check();
  if (authenticated !== true) throw new Error(authenticated === false
    ? '请在 Ming 设置登录 Scallion。' : '暂时无法确认系统 Scallion 账户。');
}

async function getDesktopImSession(options) {
  if (systemManagedAccount) await requireSystemAccount();
  return getImSession(options);
}

async function readDesktopAccount(refresh) {
  if (systemManagedAccount) await systemAccountMonitor.check();
  return publicAccount(await getAccount({refresh}));
}

function boundedText(value, limit, label) {
  if (typeof value !== 'string' || !value.trim() || value.length > limit) throw new Error(label);
  return value;
}

const id = value => boundedText(value, 512, '会话或操作标识无效。');
const displayValue = value => typeof value === 'string' || typeof value === 'number' ? value : undefined;

function publicAccount(account) {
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
  return {loggedIn: account.loggedIn === true, username: displayValue(account.username),
    usage: account.usage, mode: account.mode, plan: account.plan, autoFree: account.autoFree, models,
    error: displayValue(account.error), ...(systemManagedAccount ? {systemManaged: true} : {})};
}

function handle(channel, fn) {
  ipcMain.handle('ming-chat:' + channel, (event, ...args) => {
    const contents = window?.webContents;
    const frame = event.senderFrame;
    if (!contents || event.sender !== contents || !frame || frame.parent || frame.url !== pageUrl) {
      throw new Error('此窗口无法调用助理。');
    }
    if (quitting) return;
    return fn(...args);
  });
}

handle('workflow', async (action, payload) => {
  if (process.platform !== 'linux') return {unsupported:true};
  try {
    if (action === 'prepare') workflows.prepare(payload);
    else if (action === 'run') await workflows.run(payload?.id, payload?.action);
    else if (action !== 'snapshot') throw new Error('无效操作。');
    const rejection = rejectedCitation;
    rejectedCitation = false;
    return {tasks:workflows.snapshot(), rejected:rejection};
  } catch {
    return {tasks:workflows.snapshot(), error:'无法执行这次操作。请核对输入、当前任务和可用空间。'};
  }
});
handle('list', () => controller.listSessions());
handle('create', () => controller.createSession());
handle('open', sessionId => controller.openSession(id(sessionId)));
handle('send', async (sessionId, text, options = {}) => {
  const session = id(sessionId);
  const message = boundedText(text, 40_000, '请输入 40000 字符以内的消息。');
  const refs = options.attachments ?? [];
  if (!Array.isArray(refs) || refs.length > chatFileCount) throw new Error('最多可添加 5 个附件。');
  const attachments = await Promise.all(refs.map(async ref => (await controller.files.get(session, id(ref))).metadata));
  const policy = controller.getModelPolicy(session);
  if (Object.values(policy).some(row => row.model !== 'auto')) {
    assertAvailable(policy, await getAccount());
  }
  return controller.send(session, message, {replyToTarget: options.replyToTarget, attachments, policy});
});
handle('stop', sessionId => controller.stop(id(sessionId)));

handle('files-select', async (sessionId, count) => {
  const session = id(sessionId);
  controller.openSession(session);
  const selected = await dialog.showOpenDialog(window, {properties: ['openFile', 'multiSelections']});
  if (selected.canceled) return [];
  if (!Number.isInteger(count) || count < 1 || count > chatFileCount || selected.filePaths.length > count) {
    throw new Error(`本轮可再添加 ${count} 个附件。`);
  }
  return Promise.all(selected.filePaths.map(path => controller.files.importPath(session, path)));
});

handle('file-action', async (sessionId, fileId, action) => {
  const session = id(sessionId);
  const ref = id(fileId);
  const {path, metadata} = await controller.files.get(session, ref);
  if (action === 'library') return controller.files.saveToLibrary(session, ref);
  if (action === 'save') {
    const result = await dialog.showSaveDialog(window, {defaultPath: metadata.name});
    if (!result.canceled && result.filePath) await copyFile(path, result.filePath);
    return;
  }
  if (action === 'open' && /^(image\/|video\/|application\/pdf$)/u.test(metadata.mimeType)) {
    const directory = join(desktopDirectory('desktop'), 'open-files', ref);
    await mkdir(directory, {recursive: true, mode: 0o700});
    const target = join(directory, metadata.name);
    // Keep the extension for the operating system's PDF and media viewers.
    await copyFile(path, target, 1).catch(error => { if (error.code !== 'EEXIST') throw error; });
    const problem = await shell.openPath(target);
    if (problem) throw new Error('系统无法打开此文件，可先下载。');
    return;
  }
  throw new Error('文件操作不可用。');
});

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
  ['feed.generate', async () => {
    if (systemManagedAccount) {
      await requireSystemAccount();
      if (!feedUserId || feedUserId !== relay.verifiedOwner()) {
        throw new Error('正在读取系统账户的资讯工作区，请稍后重试。');
      }
    }
    return feed.startGeneration();
  }],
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
  ['goal.propose', payload => workspace.proposeGoal(payload)],
  ['goal.confirm', payload => workspace.confirmGoal(payload)],
  ['goal.dismiss', payload => workspace.dismissGoal(payload)],
  ['goal.step', payload => workspace.updateGoalStep(payload)],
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
  ['library.import', async ({section = 'your_files'} = {}) => {
    const selected = await dialog.showOpenDialog(window, { properties: ['openFile', 'multiSelections'] });
    if (selected.canceled || !selected.filePaths.length) return null;
    return library.importFiles({ sourcePaths: selected.filePaths, section });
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
  if (['goal.save', 'goal.confirm', 'goal.status', 'goal.run', 'idea.accept'].includes(action)) tickWorkspace();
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

handle('account', options => readDesktopAccount(options?.refresh === true));
handle('account-settings-open', () => {
  if (!systemManagedAccount) throw new Error('当前系统未提供 Ming 账户设置。');
  return openMingAccountSettings();
});
handle('report-problem', async payload => {
  const description = typeof payload?.description === 'string' ? payload.description.trim() : '';
  if (!description || description.length > 2000) {
    throw new Error('请输入不超过 2000 字的问题描述。');
  }
  const session = await getDesktopImSession({role: 'connect'});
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
  const policy = controller.getModelPolicy(session);
  return {modelId: policy.main.model, policy};
});
handle('model-set', async (sessionId, modelId, value) => {
  const account = await getAccount();
  if (!account.loggedIn) throw new Error('请先登录 SCA 账户。');
  const policy = modelPolicy(value, modelId);
  assertAvailable(policy, account);
  return controller.setModelPolicy(id(sessionId), policy);
});
handle('login-start', async () => {
  if (systemManagedAccount) throw new Error('请在 Ming 设置的账户页登录。');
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
handle('login-open', () => {
  if (!login || Date.now() >= login.expiresAt) throw new Error('登录码已过期。');
  return shell.openExternal(normalizeVerification(login.verificationUrl));
});
handle('login-poll', async () => {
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
  if (systemManagedAccount) throw new Error('请在 Ming 设置的账户页退出登录。');
  signingOut = true;
  invalidateAccountCaches();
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
  const session = await getDesktopImSession({ role: 'connect' });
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
    await profile.protocol.handle('ming-chat', async ({ url, method, headers }) => {
      const { pathname } = new URL(url);
      const media = /^\/media\/([0-9a-f-]{36})\/([0-9a-f-]{36})$/u.exec(pathname);
      if (media && method === 'GET' && url === origin + pathname) {
        try { return await chatMediaResponse(controller.files, media[1], media[2], headers.get('range')); }
        catch { return new Response(null, {status: 404}); }
      }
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
  if (systemManagedAccount) chatWindow.on('focus', () => notify('ming-chat:account-changed', {}));
  await chatWindow.loadURL(pageUrl);
}

app.whenReady().then(async () => {
  nativeTheme.themeSource = 'light';
  if (process.platform === 'darwin') app.dock?.setIcon(fileURLToPath(new URL('./assets/ming-tea-icon.png', import.meta.url)));
  await createWindow();
  if (systemManagedAccount) await systemAccountMonitor.check();
  tickWorkspace();
  tickConnectors();
  relay.start();
  workspaceTimer = setInterval(() => {
    if (systemManagedAccount) void systemAccountMonitor.check();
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
  workflows.close();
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
