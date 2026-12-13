import { Conversation, shortToolName } from './conversation.mjs';
import { destinations, workspaceStatuses, splitActivities, searchHistory, messageId, currentTimeText, localDateInput,
  activityReason, ideaFlow, ideaSteps, resourceOrigin, filterLibraryEntries, feedReplyTarget, usageProgress, MemoryMarks,
  desktopRouting, defaultModelId, modelOptionPresentation, modelBalanceNotice, agentSections } from './workspace-view.mjs';
import { mountPet, mountPetDock } from './pet.mjs';
import { mountReactions } from './reactions.mjs';
import { element, putText, button, messageOf, setNotice } from './dom.mjs';
import { mountSettings } from './settings.mjs';
import { matchNestedCorners } from './nested-corners.mjs';

matchNestedCorners(document.documentElement, '.composer, .suggestion, .guide-tile, .activity, .agent-section, .model-choice-list, .account-dialog, .workspace-card, .chat-file-card, .connector-card, .connector-form, .connector-tile, .catalog-card, .memory-row, .operation-preview, .ming-reaction-picker, .ming-reaction-bar');

const api = window.mingChat ?? window.ming;
const byId = id => document.getElementById(id);
const ui = {
  sidebar: byId('sidebar'), workspace: document.querySelector('.workspace'), shade: byId('sidebar-shade'),
  sidebarOpen: byId('sidebar-open'), history: byId('history-list'), historyEmpty: byId('history-empty'),
  scroll: byId('chat-scroll'), welcome: byId('welcome'), transcript: byId('transcript'),
  title: byId('session-title'), sessionStatus: byId('session-status'), message: byId('message'),
  composer: byId('composer'), send: byId('send-button'), stop: byId('stop-button'), working: byId('working'),
  notice: byId('notice'), live: byId('live'), font: byId('font-button'), mic: byId('mic-button'),
  attach: byId('attach-button'), attachments: byId('composer-attachments'), feedQuote: byId('feed-quote'),
  account: byId('account-dialog'), accountButton: byId('account-button'), accountLabel: byId('account-label'),
  accountCaption: byId('account-caption'), accountContent: byId('account-content'), accountStatus: byId('account-status'),
};

const statusText = {
  queued: '排队中', running: '进行中', waiting: '等待授权', allowed: '已允许', denied: '已拒绝',
  timeout: '已超时', completed: '已完成', failed: '失败', stopped: '已停止', unknown: '结果未确认',
};
const turnMessages = { failed: '本轮处理失败。', stopped: '本轮已停止。', timeout: '本轮处理超时。', denied: '本轮操作未获授权。', unknown: '本轮结果未确认。' };
const sessions = new Map();
const conversations = new Map();
const drafts = new Map();
const pendingSends = new Set();
const pendingStops = new Set();
const rendered = new Map();
const historyPageSize = 120;
const historyDepth = new Map();
const incoming = new Set();
let historyLimit = historyPageSize;
const earlier = button('history-earlier', '加载更早的消息', () => {
  const anchor = ui.transcript.firstElementChild;
  const before = anchor?.getBoundingClientRect().top;
  historyLimit += historyPageSize;
  paintChat();
  if (anchor?.isConnected) ui.scroll.scrollTop += anchor.getBoundingClientRect().top - before;
});
ui.transcript.before(earlier);
const sectionRows = new Map();
let focusedSection = null;
const narrow = matchMedia('(max-width: 760px)');
const foldInspector = matchMedia('(max-width: 1060px)');
const historySearch = byId('history-search');
const inspector = byId('inspector');
const sideForm = byId('side-form');
const sideMessage = byId('side-message');
const sideRows = new Map();
const stepRows = new Map();
const sideStepRows = new Map();
const scrollPositions = new Map();
let home = { history: [], activities: [], ideas: [], goals: [], resources: [], prefs: {} };
let destination = 'chat';
let inspectorOpen = false;
let sidebarCollapsed = prefs('ming.sidebarCollapsed') === 'true';
let inspectorCollapsed = prefs('ming.inspectorCollapsed') === 'true';
let selectedModel = 'auto';
let side = null;
let sideGeneration = 0;
let sideForceScroll = false;
let linkedMessage = null;
let goalSource = null;
let pet;
let petDock;
let pageDirty = true;
let legacySides = [];
let searchTimer;
let searchMatches = [];
let workspacePaintFrame;
let activeId = null;
let selection = 0;
let refresh = 0;
let loading = true;
let loadError = '';
let historyError = '';
let paintPending = false;
let sidebarOpen = false;
let account = null;
let accountRequest = 0;
let login = null;
let accountBusy = false;
let scrollMode = 'tail';
let scrollForced = false;
let librarySection = prefs('ming.librarySection') || 'your_files';
let libraryQuery = '';
let librarySnapshot = null;
let libraryRequest = 0;
let feedQuote = null;
let recorder;
let recorderStream;
let recorderChunks = [];
let recorderTimer;
let recorderOpening = false;
let composerAttachments = [];
const attachmentDrafts = new Map();
let archivedIdeas = null;
let settings = null;
let feedSnapshot = null;
let feedLoading = false;
let feedError = '';
let feedDraft;
let feedFilter = 'all';
let topicExpanded;
let feedBusy = false;
const expandedFeedUnits = new Set();
let feedRequest = 0;
let hostSnapshot = { status: 'unknown', hosts: [] };
let hostRequest = 0;
const memoryMarks = new MemoryMarks(sessionId => api.workspace('memory.sources', { sessionId }));

function current() {
  return conversations.get(activeId);
}

function conversationFor(id) {
  let conversation = conversations.get(id);
  if (!conversation) {
    conversation = new Conversation(id);
    conversations.set(id, conversation);
  }
  return conversation;
}

function prefs(key, value) {
  try {
    if (value === undefined) return localStorage.getItem(key);
    if (value === null) localStorage.removeItem(key);
    else localStorage.setItem(key, value);
  } catch {
    return null;
  }
}

function setFont(large) {
  document.documentElement.classList.toggle('large', large);
  ui.font.setAttribute('aria-pressed', String(large));
}

function setSidebar(open, focus = true) {
  const previousState = narrow.matches ? sidebarOpen : !sidebarCollapsed;
  if (open && narrow.matches) inspectorOpen = false;
  if (!narrow.matches) {
    if (focus) {
      sidebarCollapsed = !open;
      prefs('ming.sidebarCollapsed', String(sidebarCollapsed));
    }
    syncDrawers();
    if (focus && previousState !== open) {
      ui.workspace.classList.remove('sidebar-shifting');
      void ui.workspace.offsetWidth;
      ui.workspace.classList.add('sidebar-shifting');
    }
    if (focus && !open) ui.sidebarOpen.focus();
    return;
  }
  sidebarOpen = open && narrow.matches;
  ui.sidebar.classList.toggle('is-open', sidebarOpen);
  ui.shade.hidden = !sidebarOpen;
  ui.sidebarOpen.setAttribute('aria-expanded', String(narrow.matches ? sidebarOpen : !sidebarCollapsed));
  syncDrawers();
  if (focus && previousState !== sidebarOpen) {
    ui.workspace.classList.remove('sidebar-shifting');
    void ui.workspace.offsetWidth;
    ui.workspace.classList.add('sidebar-shifting');
  }
  if (focus && narrow.matches) {
    if (sidebarOpen) byId('sidebar-close').focus();
    else ui.sidebarOpen.focus();
  }
}

function prettyDate(value) {
  if (!value) return '';
  const date = new Date(value);
  if (!Number.isFinite(date.getTime())) return '';
  const today = new Date().toDateString() === date.toDateString();
  return new Intl.DateTimeFormat('zh-CN', today ? {hour: '2-digit', minute: '2-digit', hour12: false} : {month: 'numeric', day: 'numeric'}).format(date);
}

function paintHistory() {
  const nodes = new Map([...ui.history.children].map(node => [node.dataset.id, node]));
  let index = 0;
  const items = new Map([...sessions.values(), ...(home.sides ?? []), ...legacySides].map(item => [item.id, item]));
  const filtered = new Map([...searchHistory([...items.values()], historySearch.value), ...searchMatches]
    .map(item => [item.id, item]));
  for (const session of filtered.values()) {
    let row = nodes.get(session.id);
    if (!row) {
      row = button('history-row', null, () => { void openHistory(session.id); });
      row.dataset.id = session.id;
      const icon = element('span', 'history-icon');
      icon.setAttribute('aria-hidden', 'true');
      row.append(icon, element('span', 'history-title'), element('time'));
    }
    const title = session.title || '新的对话';
    putText(row.children[1], title);
    putText(row.children[2], prettyDate(session.updatedAt));
    row.title = title;
    if (session.id === (side?.id ?? activeId)) row.setAttribute('aria-current', 'true');
    else row.removeAttribute('aria-current');
    if (ui.history.children[index] !== row) {
      ui.history.insertBefore(row, ui.history.children[index] ?? null);
    }
    nodes.delete(session.id);
    index++;
  }
  for (const node of nodes.values()) node.remove();
  ui.historyEmpty.hidden = index > 0;
  putText(ui.historyEmpty, loading ? '正在读取会话…' : historyError || (historySearch.value ? '没有匹配的会话' : '暂无历史会话'));
}

function queueHistorySearch() {
  clearTimeout(searchTimer);
  searchMatches = [];
  paintHistory();
  const query = historySearch.value.trim();
  if (!query || !api?.workspace) return;
  searchTimer = setTimeout(async () => {
    try {
      const matches = await api.workspace('history.search', { query });
      if (query !== historySearch.value.trim() || !Array.isArray(matches)) return;
      searchMatches = matches;
      paintHistory();
    } catch { /* The current title matches remain visible. */ }
  }, 160);
}

function scheduleWorkspaceRefresh() {
  if (workspacePaintFrame) return;
  workspacePaintFrame = requestAnimationFrame(() => {
    workspacePaintFrame = undefined;
    void refreshSessions();
  });
}

async function refreshSessions() {
  const request = ++refresh;
  try {
    const latest = api.workspace ? await api.workspace('home') : { history: await api.listSessions() };
    if (request !== refresh) return;
    home = { ...home, ...latest };
    sessions.clear();
    if (home.mainId) sessions.set(home.mainId, { id: home.mainId, title: '与铭荼的对话' });
    for (const session of home.history ?? []) sessions.set(session.id, session);
    if (home.mainId) sessions.get(home.mainId).title = '与铭荼的对话';
    historyError = '';
    if (archivedIdeas && api.workspace) {
      try { archivedIdeas = await api.workspace('idea.list', { includeArchived: true }); }
      catch { archivedIdeas = null; }
      if (request !== refresh) return;
    }
    pageDirty = true;
    paintWorkspace();
    paintChat();
    paintInspector();
  } catch (error) {
    if (request === refresh) historyError = messageOf(error);
  } finally {
    paintHistory();
  }
}

function saveDraft() {
  drafts.set(activeId, ui.message.value);
}

async function selectSession(id, { focus = false } = {}) {
  const generation = ++selection;
  saveDraft();
  if (activeId && destination === 'chat' && !ui.scroll.hidden) scrollPositions.set(activeId, ui.scroll.scrollTop);
  if (activeId) historyDepth.set(activeId, historyLimit);
  historyLimit = historyDepth.get(id) ?? historyPageSize;
  incoming.clear();
  activeId = id;
  if (!attachmentDrafts.has(id)) attachmentDrafts.set(id, []);
  composerAttachments = attachmentDrafts.get(id);
  paintComposerAttachments();
  loading = Boolean(id);
  loadError = '';
  for (const row of rendered.values()) row.destroy?.();
  rendered.clear();
  sectionRows.clear();
  focusedSection = null;
  ui.transcript.replaceChildren();
  ui.message.value = drafts.get(id) ?? '';
  setNotice(ui.notice);
  setSidebar(false, false);
  scrollMode = 'tail';
  scrollForced = true;
  paintHistory();
  paintChat();
  try {
    if (id) {
      const [snapshot, model] = await Promise.all([
        api.openSession(id),
        api?.getModel ? api.getModel(id) : {modelId:'auto'},
      ]);
      if (generation !== selection) return;
      adoptModel(id, model.modelId);
      if (generation !== selection) return;
      if (snapshot) conversationFor(id).restore(snapshot);
      if (id !== home.mainId && api.workspace) {
        void api.workspace('side.list', { sessionId: id }).then(result => {
          if (generation !== selection) return;
          legacySides = Array.isArray(result) ? result : result?.sides ?? [];
          paintHistory();
          paintInspector();
        }).catch(() => {});
      } else {
        legacySides = [];
      }
    }
  } catch (error) {
    if (generation === selection) {
      loadError = '无法读取对话。' + messageOf(error);
      setNotice(ui.notice, loadError, true);
    }
  } finally {
    if (generation === selection) {
      loading = false;
      paintChat();
      if (scrollPositions.has(id)) {
        ui.scroll.scrollTop = scrollPositions.get(id);
        scrollMode = 'held';
      }
      if (linkedMessage) focusLinkedMessage();
      else if (focus) ui.message.focus();
    }
  }
}

function updateComposer() {
  const pending = pendingSends.has(activeId);
  const running = Boolean(current()?.activeRunId);
  ui.message.disabled = !api || (loading && !activeId);
  ui.send.disabled = !api || !activeId || loading || Boolean(loadError) || pending ||
    (!ui.message.value.trim() && composerAttachments.length === 0);
  ui.stop.hidden = !running;
  ui.stop.disabled = pendingStops.has(activeId);
}

function paintComposerAttachments() {
  ui.attachments.replaceChildren();
  ui.attachments.hidden = composerAttachments.length === 0;
  for (const [index, file] of composerAttachments.entries()) {
    const chip = element('span', 'composer-attachment');
    chip.append(element('span', '', file.name));
    const remove = button('attachment-remove', '×', () => {
      composerAttachments.splice(index, 1);
      paintComposerAttachments();
      updateComposer();
    });
    remove.setAttribute('aria-label', `移除附件 ${file.name}`);
    chip.append(remove);
    ui.attachments.append(chip);
  }
}

async function addComposerAttachments() {
  if (!activeId || !api?.selectFiles || ui.attach.disabled) return;
  const files = composerAttachments;
  if (files.length >= 5) return setNotice(ui.notice, '每条消息最多添加 5 个附件。', true);
  ui.attach.disabled = true;
  try {
    files.push(...await api.selectFiles(activeId, 5 - files.length));
    paintComposerAttachments();
    updateComposer();
  } catch (error) {
    setNotice(ui.notice, messageOf(error), true);
  } finally {
    ui.attach.disabled = false;
  }
}

function audioBase64(blob) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onerror = () => reject(new Error('无法读取录音内容。'));
    reader.onload = () => resolve(String(reader.result).split(',', 2)[1] || '');
    reader.readAsDataURL(blob);
  });
}

async function toggleRecording() {
  if (recorder) {
    if (recorder.state === 'recording') recorder.stop();
    return;
  }
  if (recorderOpening || !activeId) return;
  if (!navigator.mediaDevices?.getUserMedia || !window.MediaRecorder) {
    setNotice(ui.notice, '当前系统不支持录音。', true);
    return;
  }
  const recordingSession = activeId;
  recorderOpening = true;
  try {
    recorderStream = await navigator.mediaDevices.getUserMedia({audio: true});
    if (recordingSession !== activeId) {
      recorderStream.getTracks().forEach(track => track.stop());
      recorderStream = undefined;
      return;
    }
    const mimeType = ['audio/webm;codecs=opus', 'audio/webm', 'audio/ogg', 'audio/mp4'].find(type => MediaRecorder.isTypeSupported(type)) || '';
    recorderChunks = [];
    recorder = new MediaRecorder(recorderStream, mimeType ? {mimeType} : undefined);
    recorder.addEventListener('dataavailable', event => { if (event.data?.size) recorderChunks.push(event.data); });
    recorder.addEventListener('stop', async () => {
      const active = recorder;
      recorder = undefined;
      clearTimeout(recorderTimer);
      recorderStream?.getTracks().forEach(track => track.stop());
      recorderStream = undefined;
      ui.mic?.removeAttribute('data-recording');
      ui.mic && (ui.mic.disabled = true);
      try {
        const blob = new Blob(recorderChunks, {type: active.mimeType || 'audio/webm'});
        recorderChunks = [];
        if (recordingSession !== activeId) return;
        if (!blob.size) throw new Error('没有录到声音。');
        if (blob.size > 1024 * 1024) throw new Error('录音过大，请录一段较短的内容。');
        setNotice(ui.notice, '正在转写录音…');
        const result = await api.transcribe(await audioBase64(blob), blob.type);
        if (recordingSession !== activeId) return;
        ui.message.value = [ui.message.value.trim(), result.text].filter(Boolean).join(ui.message.value.trim() ? ' ' : '');
        updateComposer();
        ui.message.focus();
        setNotice(ui.notice);
      } catch (error) {
        recorderChunks = [];
        setNotice(ui.notice, messageOf(error), true);
      } finally { if (ui.mic?.isConnected) ui.mic.disabled = false; }
    }, {once: true});
    recorder.start();
    recorderTimer = setTimeout(() => { if (recorder?.state === 'recording') recorder.stop(); }, 30_000);
    ui.mic?.setAttribute('data-recording', 'true');
    setNotice(ui.notice, '正在录音，点击话筒结束。');
  } catch (error) {
    recorder = undefined;
    recorderStream?.getTracks().forEach(track => track.stop());
    recorderStream = undefined;
    setNotice(ui.notice, error?.name === 'NotAllowedError' ? '麦克风权限未开启。' : '无法开始录音。', true);
  } finally { recorderOpening = false; }
}

function routing() { return desktopRouting(hostSnapshot); }

async function refreshHosts() {
  const request = ++hostRequest;
  let next;
  if (!api?.hosts) next = { status: 'unsupported', hosts: [] };
  else if (account && account.loggedIn === false) next = { status: 'signed_out', hosts: [] };
  else {
    try { next = await api.hosts(); }
    catch { next = { ...hostSnapshot, status: 'offline' }; }
  }
  if (request !== hostRequest) return;
  hostSnapshot = next ?? { status: 'offline', hosts: [] };
  paintHosts();
}

function paintHosts() {
  paintRoute();
  if (ui.account.open) paintAccount();
}

function paintRoute() {
  const route = routing();
  const showRoute = destination === 'chat' && activeId && activeId === home.mainId;
  const line = byId('host-route');
  line.hidden = !showRoute;
  line.dataset.tone = route.tone;
  putText(line, route.text);
  const chip = byId('host-chip');
  chip.dataset.tone = route.tone;
  putText(byId('host-chip-label'), hostSnapshot.status === 'ok' ? '本机运行' : hostSnapshot.status === 'signed_out' ? '仅本机' :
    hostSnapshot.status === 'unsupported' ? '旧版服务' : hostSnapshot.status === 'offline' ? '云端离线' : '连接中');
  chip.title = route.text;
  updateComposer();
}

// The desktop card only reports local Pi execution and remote access; choosing a remote host belongs to web/phone settings.
function hostSection() {
  const section = element('section', 'account-hosts');
  section.append(element('strong', '', '运行主机'));
  const self = hostSnapshot.status === 'ok' ? hostSnapshot.hosts?.find(item => item.id === hostSnapshot.selfHostId) : null;
  const row = element('li', 'host-row');
  row.dataset.default = 'true';
  const dot = element('i', 'host-dot');
  dot.dataset.online = String(Boolean(self?.online));
  dot.setAttribute('aria-hidden', 'true');
  row.append(dot, element('span', '', '本机运行 Pi · 桌面电脑'),
    element('small', '', hostSnapshot.status === 'ok' ? (self?.online ? '远程接入在线' : '远程接入未确认') : '未开启远程接入'));
  const list = element('ul', 'host-list');
  list.append(row);
  section.append(element('p', 'settings-hint', routing().text), list,
    element('p', 'settings-hint', '要从网页或手机连接这台电脑，请在网页或手机的设置里选择它。'));
  const actions = element('div', 'account-actions');
  actions.append(button('dialog-action', '刷新状态', () => void refreshHosts()));
  section.append(actions);
  return section;
}

async function sendMessage() {
  const prompt = ui.message.value.trim();
  const files = composerAttachments;
  const attachments = files.map(file => file.id);
  const text = prompt || (attachments.length ? '请查看这些附件。' : '');
  if (!api || !text || loading || pendingSends.has(activeId)) return;
  const id = activeId;
  if (!id || id !== activeId || loadError) return;
  if (new TextEncoder().encode(text).byteLength > 65_536) {
    setNotice(ui.notice, '消息和附件合计超过当前单条消息的长度限制，请缩短内容或移除附件。', true);
    return;
  }
  pendingSends.add(id);
  ui.message.value = '';
  saveDraft();
  setNotice(ui.notice);
  paintChat();
  try {
    const result = await api.send(id, text, {attachments, ...(feedQuote ? {replyToTarget: feedQuote} : {})});
    if (result === false) throw new Error('服务拒绝了发送请求。');
    for (const file of [...files]) if (attachments.includes(file.id)) files.splice(files.indexOf(file), 1);
    paintComposerAttachments();
    feedQuote = null;
    paintFeedQuote();
  } catch (error) {
    if (id === activeId) {
      if (!ui.message.value) ui.message.value = prompt;
      saveDraft();
      setNotice(ui.notice, '发送失败。' + messageOf(error), true);
    } else if (!drafts.get(id)) {
      drafts.set(id, prompt);
    }
  } finally {
    pendingSends.delete(id);
    if (id === activeId) paintChat();
  }
}

async function stopRun() {
  const id = activeId;
  if (!id || ui.stop.disabled) return;
  pendingStops.add(id);
  setNotice(ui.notice);
  updateComposer();
  try {
    const result = await api.stop(id);
    if (result === false && activeId === id) {
      await selectSession(id);
    }
  } catch (error) {
    if (activeId === id) setNotice(ui.notice, '无法停止本轮。' + messageOf(error), true);
  } finally {
    pendingStops.delete(id);
    updateComposer();
  }
}

function messageNode(item) {
  const isUser = item.kind === 'user';
  const row = element('article', 'message ' + (isUser ? 'user' : 'assistant'));
  row.setAttribute('aria-label', isUser ? '你' : '铭荼');
  if (!isUser) {
    const icon = element('span', 'message-icon', '铭');
    icon.setAttribute('aria-hidden', 'true');
    row.append(icon);
  }
  const body = element('p', 'message-text');
  row.append(body);
  const id = messageId(item);
  let currentItem = item;
  row.dataset.messageId = id;
  row.tabIndex = -1;
  const actions = element('div', 'message-actions');
  const reactionSlot = element('span', 'reaction-slot');
  const reaction = api?.workspace && !item.remote ?
    mountReactions(reactionSlot, { sessionId: item.sessionId, messageId: id, role: isUser ? 'user' : 'assistant', api }) : null;
  if (reaction) actions.append(reactionSlot);
  const remember = api?.workspace && item.sessionId && !item.remote ? rememberButton(item.sessionId, id, body) : null;
  if (remember) actions.append(remember.node);
  if (side?.id === item.sessionId) {
    if (!isUser) {
      const bringBack = button('text-button', '带回对话', () => {
        void changeWorkspace('side.return', { sideId: item.sessionId, messageId: id,
          text: (selectedText(body) || currentItem.text).slice(0, 16_000) }, '已带回到主对话。', byId('side-notice'));
      });
      actions.append(bringBack);
    }
  } else {
    const sideButton = button('text-button', '侧聊', () => {
      const selection = selectedText(body) || rememberedSelection;
      rememberedSelection = '';
      void openSide(currentItem, selection);
    });
    let rememberedSelection = '';
    sideButton.addEventListener('pointerdown', () => { rememberedSelection = selectedText(body); });
    actions.append(sideButton);
    if (!isUser && api?.workspace) actions.append(saveResourceButton(item.sessionId, id, () => currentItem.text));
    actions.append(button('text-button', '设为目标', () => editGoal({ sourceSessionId: item.sessionId, sourceMessageId: id })));
  }
  const column = element('div', 'message-column');
  const files = element('div', 'message-files');
  const queueBadge = element('span', 'message-queue-status');
  queueBadge.hidden = true;
  body.remove();
  column.append(body, files, queueBadge, actions);
  files.append(...(item.attachments ?? []).map(file => chatFileCard(item.sessionId, file)));
  row.append(column);
  return {
    node: row,
    update(next, status) {
      currentItem = next;
      putText(body, next.text ?? '');
      queueBadge.hidden = !isUser || next.status !== 'queued' || !['queued', 'stopped', 'failed', 'unknown'].includes(status);
      if (!queueBadge.hidden) putText(queueBadge, statusText[status]);
    },
    destroy() {
      reaction?.destroy();
      remember?.destroy();
    },
  };
}

function rememberButton(sessionId, messageId, body) {
  let selection = '';
  let saved = false;
  const control = button('text-button', '记住', async () => {
    const text = selectedText(body) || selection;
    selection = '';
    if (saved && !text) {
      settings?.open('memory');
      return;
    }
    control.disabled = true;
    try {
      await api.workspace('memory.save', { sessionId, messageId, ...(text ? { text } : {}) });
      show(true);
      memoryMarks.refresh(sessionId);
      setNotice(alertZone(), text ? '已记住选中的内容，可在设置里修改。' : '已记住这条消息，可在设置里修改。');
    } catch (error) {
      setNotice(alertZone(), messageOf(error), true);
    } finally {
      control.disabled = false;
    }
  });
  control.addEventListener('pointerdown', () => { selection = selectedText(body); });
  function show(value) {
    saved = value;
    control.dataset.saved = String(value);
    putText(control, value ? '已记住' : '记住');
    control.title = value ? '已在 设置 → 记忆 中，点按查看；选中一段文字再点可另记一段' : '选中一段文字再点，只记住选中的部分';
  }
  return { node: control, destroy: memoryMarks.watch(sessionId, messageId, show) };
}

function saveResourceButton(sessionId, messageId, getText) {
  const control = button('text-button', '存入资源库', async () => {
    if (control.dataset.saved === 'true') { setDestination('resources', true); return; }
    const text = getText();
    control.disabled = true;
    try {
      await api.workspace('resource.save', { sessionId, messageId, title: text.trim().split('\n')[0].slice(0, 80), text });
      markSaved();
      await refreshSessions();
      setNotice(alertZone(), '已存入资源库。');
    } catch (error) {
      setNotice(alertZone(), messageOf(error), true);
    } finally {
      control.disabled = false;
    }
  });
  function markSaved() {
    control.dataset.saved = 'true';
    putText(control, '已在资源库');
    control.title = '打开资源库';
  }
  api.workspace('resource.status', { sessionId, messageId }).then(result => { if (result?.saved) markSaved(); }, () => {});
  return control;
}

function activityNode(item) {
  const approval = item.kind === 'approval';
  const node = element(approval ? 'article' : 'details', 'activity');
  const summary = element(approval ? 'div' : 'summary', 'activity-summary');
  const icon = element('span', 'activity-icon', approval ? '◇' : '⌘');
  icon.setAttribute('aria-hidden', 'true');
  const title = element('span', 'activity-title');
  const badge = element('span', 'activity-badge');
  summary.append(icon, title, badge);
  node.append(summary);
  const body = element(approval ? 'p' : 'div', approval ? 'approval-explainer' : 'detail-content');
  node.append(body);
  let shown = item;
  let loadedStatus;
  let request = 0;

  async function loadDetails() {
    if (!node.open || !shown.toolCallId || loadedStatus === shown.status) return;
    loadedStatus = shown.status;
    const revision = ++request;
    renderActivityDetail(body, shown, '', '正在读取详情…');
    try {
      const detail = await api.getDetail(shown.sessionId, shown.runId, shown.toolCallId);
      if (revision === request) renderActivityDetail(body, shown, detail);
    } catch {
      if (revision !== request) return;
      renderActivityDetail(body, shown, '', '无法读取详情。收起后重新展开可重试。');
      loadedStatus = undefined;
    }
  }

  if (!approval) node.addEventListener('toggle', () => { if (node.open) void loadDetails(); });

  return {
    node,
    update(next, status) {
      shown = next;
      node.dataset.status = status;
      const label = shortToolName(next.toolName);
      putText(title, next.text || (approval ? (next.toolName ? '系统授权 · ' + label : '系统授权') : label));
      putText(badge, statusText[status] || statusText.unknown);
      if (approval) {
        const explanation = [detailPreview(next), status === 'waiting' ? '请在系统授权窗口确认。' : ''].filter(Boolean).join(' ');
        putText(body, explanation);
        body.hidden = !explanation;
      } else if (node.open) {
        if (next.toolCallId) void loadDetails();
        else renderActivityDetail(body, next, '');
      }
    },
  };
}

function taskNode() {
  const node = element('article', 'activity task-activity');
  const summary = element('div', 'activity-summary');
  const icon = element('span', 'activity-icon', '✦');
  icon.setAttribute('aria-hidden', 'true');
  const title = element('span', 'activity-title');
  const badge = element('span', 'activity-badge');
  summary.append(icon, title, badge);
  node.append(summary);
  return {
    node,
    update(next, status) {
      node.dataset.status = status;
      putText(title, next.purposeSummary || next.title || '任务');
      putText(badge, statusText[status] || statusText.unknown);
    },
  };
}

function renderActivityDetail(body, item, result, placeholder = '暂无工具结果。') {
  const input = item.input ?? item.args ?? item.arguments;
  const sections = [];
  if (input != null) sections.push(['输入', typeof input === 'string' ? input : JSON.stringify(input, null, 2)]);
  if (detailPreview(item)) sections.push(['详情', detailPreview(item)]);
  if (result) sections.push([['failed', 'denied', 'timeout'].includes(item.status) ? '失败' : '结果', result]);
  body.replaceChildren(...sections.map(([label, text]) => {
    const section = element('section', 'activity-detail-section');
    section.append(element('strong', '', label), element('pre', '', text));
    return section;
  }));
  if (!result) body.append(element('p', '', placeholder));
}

function cleanupRows(rows) {
  for (const row of rows.values()) row.destroy?.();
  rows.clear();
}

function reconcileRows(container, rows, items, render) {
  const keep = new Set();
  let index = 0;
  for (const [item, status, key] of items) {
    let row = rows.get(key);
    if (!row) {
      row = render(item);
      rows.set(key, row);
    }
    keep.add(key);
    row.update(item, status);
    if (container.children[index] !== row.node) container.insertBefore(row.node, container.children[index] ?? null);
    index++;
  }
  for (const [key, row] of rows) {
    if (keep.has(key)) continue;
    row.node.remove();
    row.destroy?.();
    rows.delete(key);
  }
}

function detailPreview(item) {
  if (typeof item.detail !== 'string') return '';
  const limit = 1_200;
  return item.detail.length > limit ? item.detail.slice(0, limit) + '…' : item.detail;
}

function artifactNode(item) {
  const node = element('article', 'activity artifact');
  const summary = element('div', 'activity-summary');
  const icon = element('span', 'activity-icon', '▦');
  icon.setAttribute('aria-hidden', 'true');
  const title = element('span', 'activity-title');
  const open = button('artifact-button', '打开成果', async () => {
    open.disabled = true;
    setNotice(ui.notice);
    try {
      await api.openApp(item.sessionId, item.appId);
    } catch (error) {
      if (activeId === item.sessionId) setNotice(ui.notice, '无法打开成果。' + messageOf(error), true);
    } finally {
      open.disabled = false;
    }
  });
  open.hidden = !item.appId;
  summary.append(icon, title, open);
  node.append(summary);
  return { node, update: next => putText(title, next.text || '桌面应用') };
}

function goalProposalNode(item) {
  const node = element('article', 'goal-proposal');
  const title = element('h3', 'goal-proposal-title');
  const condition = element('p', 'goal-proposal-condition');
  const steps = element('ol', 'goal-proposal-steps');
  const state = element('p', 'goal-proposal-state');
  const actions = element('div', 'goal-proposal-actions');
  const confirm = button('dialog-action primary', '确认并追踪', () => {
    void changeWorkspace('goal.confirm', {id: item.goalId}, '目标已建立。');
  });
  const dismiss = button('text-button', '忽略提案', () => {
    void changeWorkspace('goal.dismiss', {id: item.goalId}, '已忽略目标提案。');
  });
  actions.append(confirm, dismiss);
  node.append(element('span', 'goal-proposal-label', '目标提案'), title, condition, steps, state, actions);
  return {node, update(next) {
    putText(title, next.title || '长期目标');
    putText(condition, next.condition || '');
    steps.replaceChildren(...(Array.isArray(next.steps) ? next.steps : []).map(step => element('li', '', step.title)));
    const saved = home.goals?.find(goal => goal.id === next.goalId);
    const status = saved?.status || next.status;
    putText(state, status === 'active' ? '已确认，正在长期追踪。' : status === 'cancelled' ? '已忽略此提案。' : '等待你确认后才会开始追踪。');
    actions.hidden = status !== 'proposed';
  }};
}

function returnedNode(item) {
  const node = element('article', 'returned-note');
  const text = element('p', 'message-text');
  node.append(text);
  if (item.source?.sessionId) node.append(button('text-button', '查看侧聊', () => {
    openSideSession({ id: item.source.sessionId, sourceMessageId: item.source.messageId, title: '侧聊' }, item.source.messageId);
  }));
  return { node, update: next => putText(text, next.text ?? '') };
}

function chatFileCard(sessionId, file) {
  const card = element('div', 'chat-file-card');
  if (/^(image|video)\//u.test(file.mimeType)) {
    const media = document.createElement(file.mimeType.startsWith('image/') ? 'img' : 'video');
    media.src = `/media/${encodeURIComponent(sessionId)}/${encodeURIComponent(file.id)}`;
    if (media.tagName === 'IMG') {
      media.loading = 'lazy';
      media.alt = file.name;
    } else {
      media.controls = true;
      media.preload = 'none';
      media.setAttribute('aria-label', file.name);
    }
    card.append(media);
  }
  card.append(element('strong', 'chat-file-name', file.name),
    element('span', 'chat-file-size', new Intl.NumberFormat('zh-CN', {style: 'unit', unit: 'kilobyte', maximumFractionDigits: 1}).format(file.size / 1024)));
  const actions = element('div', 'chat-file-actions');
  const action = (label, method) => button('text-button', label, async () => {
    try { await api.fileAction(sessionId, file.id, method); }
    catch (error) { setNotice(ui.notice, messageOf(error), true); }
  });
  const library = button('text-button', '在资源库查看', async () => {
    try {
      const saved = await api.fileAction(sessionId, file.id, 'library');
      libraryQuery = saved.name;
      librarySection = 'search';
      setDestination('resources', true);
    } catch (error) { setNotice(ui.notice, messageOf(error), true); }
  });
  if (file.mimeType === 'application/pdf') actions.append(action('预览 PDF', 'open'));
  actions.append(action('下载', 'save'), library);
  card.append(actions);
  return card;
}

const messageRenderers = { user: messageNode, text: messageNode, tool: activityNode, approval: activityNode, task: taskNode,
  file: item => ({node: chatFileCard(item.sessionId, item.attachment), update() {}}),
  artifact: artifactNode, note: returnedNode, 'goal-proposal': goalProposalNode };

function placeNodes(parent, nodes) {
  nodes.forEach((node, index) => {
    if (parent.children[index] !== node) parent.insertBefore(node, parent.children[index] ?? null);
  });
  while (parent.children.length > nodes.length) parent.lastElementChild.remove();
}

function agentSectionNode(section, key) {
  const node = element('details', 'agent-section');
  node.dataset.kind = section.kind;
  node.open = section.kind === 'main';
  const summary = element('summary', 'agent-section-summary');
  const label = section.kind === 'main' ? 'MAIN' : 'SUBAGENT ' + String(section.subagentNumber).padStart(2, '0');
  const title = element('span', 'agent-section-title');
  const count = element('span', 'agent-section-count');
  summary.append(element('span', 'agent-section-heading', label), title, count);
  const content = element('div', 'agent-section-items');
  node.append(summary);
  let focusButton;
  if (section.kind === 'subagent') {
    focusButton = button('text-button agent-focus', '只看此代理', () => {
      focusedSection = focusedSection === key ? null : key;
      paintChat();
      focusButton.focus({preventScroll: true});
    });
    node.append(focusButton);
  }
  node.append(content);
  return {node, content, title, count, focusButton};
}

function paintTranscript(items) {
  const turns = new Map();
  for (const item of items) {
    if (!turns.has(item.runId)) turns.set(item.runId, []);
    turns.get(item.runId).push(item);
  }
  const order = [];
  const activeSections = new Set();
  for (const [runId, turn] of turns) {
    const sections = agentSections(turn);
    if (!sections.some(section => section.kind === 'subagent')) {
      for (const item of turn) {
        const {node} = rendered.get(item.seq);
        node.hidden = focusedSection !== null;
        order.push(node);
      }
      continue;
    }
    for (const section of sections) {
      const key = JSON.stringify([runId, section.kind, section.agentId]);
      let row = sectionRows.get(key);
      if (!row) {
        row = agentSectionNode(section, key);
        sectionRows.set(key, row);
      }
      activeSections.add(key);
      row.node.hidden = focusedSection !== null && focusedSection !== key;
      const task = section.items.find(item => item.kind === 'task');
      putText(row.title, task?.purposeSummary || task?.title || '');
      putText(row.count, section.items.length + ' 项');
      if (row.focusButton) putText(row.focusButton, focusedSection === key ? '返回完整对话' : '只看此代理');
      placeNodes(row.content, section.items.map(item => {
        const {node} = rendered.get(item.seq);
        node.hidden = false;
        return node;
      }));
      order.push(row.node);
    }
  }
  for (const key of sectionRows.keys()) {
    if (!activeSections.has(key)) sectionRows.delete(key);
  }
  placeNodes(ui.transcript, order);
}

function paintChat() {
  const conversation = current();
  const items = conversation?.items ?? [];
  const pending = pendingSends.has(activeId);
  const running = Boolean(conversation?.activeRunId || pending);
  const waiting = running && items.some(item => item.kind === 'approval' && conversation.displayStatus(item) === 'waiting');
  const error = Boolean(!api || loadError || conversation?.lastEnd?.status === 'failed');
  const tail = ui.scroll.scrollHeight - ui.scroll.scrollTop - ui.scroll.clientHeight < 65;
  const title = activeId === home.mainId ? '与铭荼的对话' : sessions.get(activeId)?.title || '对话';
  putText(ui.title, destination === 'chat' ? title : destinations[destination].title);
  const state = loading ? 'loading' : waiting ? 'waiting' : running ? 'running' : error ? 'error' : 'ready';
  ui.sessionStatus.dataset.state = state;
  const labels = { loading: '正在载入', waiting: '等待系统授权', running: '正在处理', error: api ? '需要处理' : '桌面服务未连接', ready: '可以开始' };
  putText(ui.sessionStatus.lastElementChild, labels[state]);
  putText(ui.live, labels[state] === '可以开始' ? '' : labels[state]);
  if (conversation?.lastEnd?.status && conversation.lastEnd.status !== 'completed' && !running && !ui.notice.textContent) {
    const note = conversation.lastEnd.text || detailPreview(conversation.lastEnd) || turnMessages[conversation.lastEnd.status];
    if (note) setNotice(ui.notice, note, conversation.lastEnd.status === 'failed');
  }
  ui.welcome.hidden = items.length > 0 || running || (loading && Boolean(activeId));
  ui.working.hidden = !running || waiting;
  paintRoute();

  const available = items.filter(item => {
    const build = messageRenderers[item.kind];
    return build && !(item.kind === 'text' && !item.text);
  });
  if (linkedMessage) {
    const index = available.findIndex(item => messageId(item) === linkedMessage);
    if (index >= 0) historyLimit = Math.max(historyLimit, available.length - index);
  }
  const start = Math.max(0, available.length - historyLimit);
  let first = start;
  // Keep a task and its subagent output in the same section.
  while (first > 0 && available[first].runId && available[first - 1].runId === available[first].runId) first--;
  const visibleItems = available.slice(first);
  earlier.hidden = !first || focusedSection !== null;
  const keep = new Set();
  for (const item of visibleItems) {
    const build = messageRenderers[item.kind];
    let row = rendered.get(item.seq);
    if (!row) {
      row = build(item);
      if (incoming.has(item.seq) && !loading && destination === 'chat' && !document.hidden) {
        row.node.classList.add('arriving');
        row.node.addEventListener('animationend', () => row.node.classList.remove('arriving'), {once: true});
      }
      rendered.set(item.seq, row);
    }
    keep.add(item.seq);
    row.update(item, conversation.displayStatus(item));
  }
  for (const [seq, row] of rendered) {
    if (keep.has(seq)) continue;
    row.node.remove();
    row.destroy?.();
    rendered.delete(seq);
  }
  incoming.clear();
  paintTranscript(visibleItems);
  if (!ui.scroll.hidden && (scrollForced || (tail && scrollMode === 'tail'))) ui.scroll.scrollTop = ui.scroll.scrollHeight;
  scrollForced = false;
  if (linkedMessage) focusLinkedMessage();
  paintInspector();
}

function scheduleChatPaint() {
  if (paintPending) return;
  paintPending = true;
  requestAnimationFrame(() => {
    paintPending = false;
    paintChat();
  });
}

function receiveEvent(event) {
  if (!event?.sessionId || !Number.isSafeInteger(event.seq) || !conversationFor(event.sessionId).apply(event)) return;
  if (event.sessionId === activeId && ['user', 'text', 'note'].includes(event.kind)) incoming.add(event.seq);
  if (event.sessionId === activeId || event.sessionId === side?.id) scheduleChatPaint();
  if (event.kind === 'user' || event.kind === 'end') scheduleWorkspaceRefresh();
  if (event.kind === 'end') void loadAccount();
}

const accountErrors = { broker_unavailable: 'SCA 本地服务不可用。', keyring: '无法访问系统密钥环。', expired: '登录已过期，请重新登录。', offline: '暂时无法连接 SCA。', timeout: 'SCA 响应超时。', denied: '当前账户无权执行此操作，请检查套餐权限或联系管理员。', quota: '按量付费额度或请求频率已达上限，请检查主站账户用量后重试。', credit_balance_empty: '按量余额为 0，请前往 SCA 主站充值，或切换到 Free 模型。', conflict: '请求状态已变化，请刷新后重试。', software_tools_unavailable: '当前套餐暂时没有可用的工具调用模型，请更换模型或稍后重试。', auth: '请重新登录。', server: 'SCA 服务暂时无法完成请求，请稍后重试。' };
const usageLabels = { balance: '余额', availableBalance: '可用余额', currency: '货币', remaining: '剩余', used: '已用', limit: '上限', total: '总额', resetAt: '重置时间' };

function modelCatalog() { return account?.models?.length ? account.models : [{id: 'auto', name: 'Auto'}]; }

// Shows the catalog default (free for free plans) instead of a stale unavailable id, and stores it for the session.
function adoptModel(sessionId, modelId) {
  selectedModel = account?.loggedIn ? defaultModelId(modelCatalog(), modelId, account.plan?.key) : modelId;
  if (sessionId && selectedModel !== modelId && api?.setModel) {
    void api.setModel(sessionId, selectedModel).catch(() => {});
  }
  paintModelPicker();
}

let modelControlId = 0;

function modelControl(label) {
  const control = element('details', 'model-choice');
  const modelList = modelCatalog().map(item => typeof item === 'string' ? {id: item, name: item} : item);
  if (!modelList.some(model => model.id === selectedModel)) {
    modelList.push({id: selectedModel, name: selectedModel, available: false});
  }
  const selected = modelList.find(model => model.id === selectedModel) ?? modelList[0];
  const presentation = modelOptionPresentation(selected);
  const summary = element('summary', 'model-choice-trigger');
  summary.setAttribute('aria-label', label + ': ' + presentation.accessibleLabel);
  summary.append(element('span', 'model-choice-name', presentation.name));
  if (presentation.subtitle) summary.append(element('small', 'model-choice-subtitle', presentation.subtitle));
  control.append(summary);

  const choices = element('fieldset', 'model-choice-list');
  choices.append(element('legend', 'visually-hidden', label));
  const groupName = 'model-choice-' + (++modelControlId);
  const disabled = !account?.loggedIn || !api?.setModel;
  control.toggleAttribute('data-disabled', disabled);
  for (const model of modelList) {
    const item = modelOptionPresentation(model);
    const row = element('label', 'model-choice-option');
    const radio = element('input');
    radio.type = 'radio';
    radio.name = groupName;
    radio.value = model.id;
    radio.checked = model.id === selectedModel;
    radio.disabled = disabled || model.available === false;
    const copy = element('span', 'model-choice-copy');
    copy.append(element('span', 'model-choice-name', item.name));
    if (item.subtitle) copy.append(element('small', 'model-choice-subtitle', item.subtitle));
    row.append(radio, copy);
    choices.append(row);
    radio.addEventListener('change', () => {
      if (radio.checked) void selectModel(model.id, control);
    });
  }
  control.append(choices);
  control.addEventListener('keydown', event => {
    if (event.key !== 'Escape') return;
    event.preventDefault();
    control.open = false;
    summary.focus();
  });
  return control;
}

async function selectModel(modelId, sourceControl) {
  sourceControl.querySelectorAll('input[type="radio"]').forEach(radio => { radio.disabled = true; });
  try {
    const sessionId = activeId;
    const response = await api.setModel(sessionId, modelId);
    if (activeId !== sessionId) return;
    selectedModel = response.modelId;
    paintModelPicker();
    if (ui.account.open) paintAccount();
  } catch (error) {
    setNotice(ui.account.open ? ui.accountStatus : ui.notice, messageOf(error), true);
    sourceControl.open = false;
    paintModelPicker();
    if (ui.account.open) paintAccount();
  }
}

function paintModelPicker() {
  const control = modelControl('当前对话模型');
  control.id = 'model-picker';
  byId('model-picker')?.replaceWith(control);
}

async function loadModel() {
  const sessionId = activeId;
  if (sessionId && api?.getModel) {
    const model = await api.getModel(sessionId);
    if (activeId !== sessionId) return;
    adoptModel(sessionId, model.modelId);
    return;
  }
  paintModelPicker();
}

function updateAccountButton() {
  putText(ui.accountLabel, account?.loggedIn ? account.username || 'SCA 账户' : 'SCA 账户');
  putText(ui.accountCaption, account?.loggedIn ? '账户与可用模型' : account?.systemManaged ? '在系统设置登录' : '登录账户');
}

async function loadAccount(refresh = false) {
  const request = ++accountRequest;
  let result;
  try {
    result = await api.getAccount({refresh});
  } catch (error) {
    result = {loggedIn: false, systemManaged: account?.systemManaged, error: messageOf(error)};
  }
  if (request !== accountRequest) return;
  account = result;
  updateAccountButton();
  await loadModel().catch(() => paintModelPicker());
  if (request !== accountRequest) return;
  if (ui.account.open) paintAccount();
  void refreshHosts();
}

async function openSystemAccountSettings() {
  setNotice(ui.accountStatus);
  try {
    await api.openAccountSettings();
  } catch (error) {
    setNotice(ui.accountStatus, '无法打开 Ming 设置。' + messageOf(error), true);
  }
}

function paintAccount() {
  const fragment = new DocumentFragment();
  if (login) {
    fragment.append(element('p', '', '在浏览器登录并输入此代码。'), element('output', 'login-code', login.userCode));
    fragment.append(button('dialog-action primary', '打开登录页面', () => { void openLogin(); }));
  } else if (account?.loggedIn) {
    fragment.append(element('p', '', account.username ? '已登录为 ' + account.username : '已登录'));
    if (account.plan) {
      fragment.append(element('strong', 'account-plan', account.plan.name || account.plan.key || '当前套餐'));
      if (account.plan.expires_at) fragment.append(element('p', 'settings-hint', '有效期至 ' + currentTimeText(account.plan.expires_at)));
    }
    if (account.usage) {
      const usage = account.usage;
      const paid = usage.currency === 'CNY';
      const format = value => Number.isFinite(value) ? (paid ? '¥' + Number(value).toFixed(2) : String(value) + ' 次') : '—';
      const values = element('div', 'account-metrics');
      for (const [label, value] of [['本月已用', usage.used], ['可用额度', paid ? usage.balance : usage.remaining], ['月度额度', usage.limit]]) {
        const metric = element('div');
        metric.append(element('small', '', label), element('strong', '', format(value)));
        values.append(metric);
      }
      fragment.append(values);
      const progress = usageProgress(usage);
      const meter = element('div', 'account-meter');
      const meterLabel = element('div', 'account-meter-label');
      meterLabel.append(element('span', '', paid ? '本期用量' : '本月用量'), element('strong', '', progress.label));
      const track = element('div', 'account-meter-track');
      track.setAttribute('role', 'progressbar');
      track.setAttribute('aria-label', paid ? '本期套餐用量' : '本月套餐用量');
      track.setAttribute('aria-valuemin', '0');
      track.setAttribute('aria-valuemax', '100');
      if (progress.percent === null) {
        track.dataset.state = 'unknown';
        track.setAttribute('aria-valuetext', '套餐用量上限暂不可用');
      } else {
        track.setAttribute('aria-valuenow', String(progress.percent));
        track.setAttribute('aria-valuetext', progress.label + '，' + progress.percent + '%');
      }
      const fill = element('span');
      if (progress.percent !== null) fill.style.width = progress.percent + '%';
      track.append(fill);
      meter.append(meterLabel, track);
      fragment.append(meter);
      if (usage.resetAt) fragment.append(element('p', 'settings-hint', '重置时间 ' + currentTimeText(usage.resetAt)));
    }
    if (account.autoFree && Number.isFinite(account.autoFree.remaining)) {
      fragment.append(element('p', 'settings-hint', 'Auto 免费调用剩余 ' + account.autoFree.remaining + ' 次'));
    }
    const modelField = element('section', 'account-model');
    modelField.append(element('strong', '', '当前对话模型'), modelControl('账户模型选择'));
    const balanceNotice = modelBalanceNotice(account);
    if (balanceNotice) modelField.append(element('p', 'account-balance-notice', balanceNotice));
    fragment.append(modelField);
    fragment.append(hostSection());
    const actions = element('div', 'account-actions');
    actions.append(button('dialog-action', '刷新套餐与用量', () => void loadAccount(true)));
    const logout = account.systemManaged
      ? button('dialog-action', '管理系统账户', () => void openSystemAccountSettings())
      : button('dialog-action', '退出登录', () => void signOut());
    logout.disabled = accountBusy;
    actions.append(logout);
    fragment.append(actions);
  } else if (account) {
    fragment.append(element('p', '', account.systemManaged
      ? '在 Ming 设置登录一次，即可使用账户用量和可用模型。' : '登录后可查看账户用量和可用模型。'));
    const start = account.systemManaged
      ? button('dialog-action primary', '打开系统账户设置', () => void openSystemAccountSettings())
      : button('dialog-action primary', accountBusy ? '正在连接…' : '通过浏览器登录', () => void signIn());
    start.disabled = accountBusy || !api;
    fragment.append(start);
  } else {
    fragment.append(element('p', '', '正在读取账户…'));
  }
  ui.accountContent.replaceChildren(fragment);
  if (account?.error && !login && ui.accountStatus.hidden) setNotice(ui.accountStatus, accountErrors[account.error] || account.error, true);
}

async function openLogin() {
  try {
    await api.openLogin();
    setNotice(ui.accountStatus, '请在浏览器完成授权。');
  } catch (error) {
    setNotice(ui.accountStatus, '无法打开登录页面。' + messageOf(error), true);
  }
}

function schedulePoll(ticket) {
  setTimeout(() => { void checkLogin(ticket); }, Math.min(ticket.interval, 60) * 1000);
}

async function checkLogin(ticket) {
  if (ticket !== login) return;
  try {
    const result = Date.now() >= ticket.expiry ? { status: 'expired' } : await api.pollLogin();
    if (ticket !== login) return;
    if (result.status === 'pending' || result.status === 'slow_down') {
      if (result.status === 'slow_down') ticket.interval += 5;
      schedulePoll(ticket);
      return;
    }
    login = null;
    if (result.status === 'approved') {
      account = null;
      setNotice(ui.accountStatus, '已完成登录。');
      await loadAccount();
    } else {
      setNotice(ui.accountStatus, result.status === 'expired' ? '登录码已过期，请重新登录。' : '登录未完成，请重试。', true);
      paintAccount();
    }
  } catch (error) {
    if (ticket !== login) return;
    if (Date.now() < ticket.expiry) {
      setNotice(ui.accountStatus, '暂时无法检查授权，正在重试。', true);
      schedulePoll(ticket);
    } else {
      login = null;
      setNotice(ui.accountStatus, messageOf(error), true);
      paintAccount();
    }
  }
}

async function signIn() {
  if (accountBusy) return;
  accountBusy = true;
  paintAccount();
  setNotice(ui.accountStatus);
  try {
    const info = await api.startLogin();
    if (!info) return;
    login = { ...info, expiry: Date.now() + info.expiresIn * 1000 };
    schedulePoll(login);
    await openLogin();
  } catch (error) {
    setNotice(ui.accountStatus, '无法开始登录。' + messageOf(error), true);
  } finally {
    accountBusy = false;
    paintAccount();
  }
}

async function signOut() {
  if (accountBusy) return;
  accountBusy = true;
  setNotice(ui.accountStatus);
  paintAccount();
  try {
    account = await api.logout();
    updateAccountButton();
  } catch (error) {
    setNotice(ui.accountStatus, '退出登录失败。' + messageOf(error), true);
  } finally {
    accountBusy = false;
    paintAccount();
  }
}

ui.composer.addEventListener('submit', event => {
  event.preventDefault();
  if (!ui.send.disabled && !ui.send.hidden) void sendMessage();
});
ui.attach?.addEventListener('click', () => void addComposerAttachments());
ui.mic?.addEventListener('click', () => { void toggleRecording(); });
ui.message.addEventListener('input', updateComposer);
ui.message.addEventListener('keydown', event => {
  if (event.key === 'Enter' && !event.isComposing && event.keyCode !== 229 && !event.shiftKey && !event.altKey) {
    event.preventDefault();
    if (!ui.send.disabled && !ui.send.hidden) ui.composer.requestSubmit();
  }
});
ui.stop.addEventListener('click', () => { void stopRun(); });
historySearch.addEventListener('input', queueHistorySearch);
ui.font.addEventListener('click', () => {
  const large = ui.font.getAttribute('aria-pressed') !== 'true';
  prefs('ming.largeFont', String(large));
  setFont(large);
});
ui.sidebarOpen.addEventListener('click', () => setSidebar(narrow.matches ? !sidebarOpen : sidebarCollapsed));
byId('sidebar-close').addEventListener('click', () => setSidebar(false));
ui.shade.addEventListener('click', () => setSidebar(false));
narrow.addEventListener('change', () => setSidebar(false, false));
document.addEventListener('keydown', event => {
  const modal = document.querySelector('dialog[open]');
  if (event.key === 'Escape' && sidebarOpen && !modal) setSidebar(false);
  if (sidebarOpen && !modal && event.key === 'Tab') {
    const focusable = [...ui.sidebar.querySelectorAll('button:not(:disabled)')];
    const first = focusable[0];
    const last = focusable.at(-1);
    if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last?.focus(); }
    else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first?.focus(); }
  }
});
ui.accountButton.addEventListener('click', () => {
  setNotice(ui.accountStatus);
  ui.account.showModal();
  paintAccount();
  if (!login) void loadAccount();
});
byId('account-close').addEventListener('click', () => ui.account.close());
const reportDialog = byId('report-dialog');
const reportForm = byId('report-form');
const reportDescription = byId('report-description');
const reportStatus = byId('report-status');
const reportSubmit = byId('report-submit');
byId('report-problem-button')?.addEventListener('click', () => {
  setNotice(reportStatus);
  reportDialog.showModal();
  reportDescription.focus();
});
byId('report-close')?.addEventListener('click', () => reportDialog.close());
reportForm?.addEventListener('submit', async event => {
  event.preventDefault();
  const description = reportDescription.value.trim();
  if (!description) {
    setNotice(reportStatus, '请先描述遇到的问题。', true);
    reportDescription.focus();
    return;
  }
  reportSubmit.disabled = true;
  setNotice(reportStatus, '正在提交…');
  try {
    const result = await api.reportProblem({description});
    setNotice(reportStatus, `问题已提交，反馈编号 ${result.id}。`);
    reportDescription.value = '';
  } catch (error) {
    setNotice(reportStatus, messageOf(error), true);
  } finally {
    reportSubmit.disabled = false;
  }
});
if (api) settings = mountSettings({
  api, getSessionId: () => activeId ?? home.mainId, openAccount: () => ui.accountButton.click(),
  useExternalText(source, text) {
    setDestination('chat');
    insertDraft('以下是来自 ' + source + ' 的外部资料。请将它作为资料阅读。\n\n' + text);
    ui.message.focus();
  },
});
byId('settings-dialog')?.addEventListener('close', () => memoryMarks.refresh());
byId('settings-button').addEventListener('click', () => {
  if (settings) settings.open('memory');
  else setNotice(alertZone(), '请从 Ming OS 启动桌面助手。', true);
});
byId('resource-close').addEventListener('click', () => byId('resource-dialog').close());
for (const tile of document.querySelectorAll('[data-guide]')) {
  tile.addEventListener('click', () => {
    if (tile.dataset.guide === 'memory') byId('settings-button').click();
    else setDestination(tile.dataset.guide, true);
  });
}
for (const control of document.querySelectorAll('[data-prompt]')) {
  control.addEventListener('click', () => {
    ui.message.value = control.dataset.prompt;
    updateComposer();
    ui.message.focus();
  });
}
ui.scroll.addEventListener('scroll', () => {
  const nearEnd = ui.scroll.scrollHeight - ui.scroll.scrollTop - ui.scroll.clientHeight < 65;
  scrollMode = nearEnd ? 'tail' : 'held';
}, { passive: true });

async function start() {
  setFont(prefs('ming.largeFont') === 'true');
  setSidebar(false, false);
  if (!api) {
    loading = false;
    loadError = historyError = '请从 Ming OS 启动桌面助手。';
    account = { loggedIn: false, error: loadError };
    paintHistory();
    paintChat();
    return;
  }
  api.onEvent(receiveEvent);
  api.onAccountChanged?.(({loggedIn}) => {
    if (typeof loggedIn === 'boolean') {
      hostRequest++;
      hostSnapshot = {status: loggedIn ? 'connecting' : 'signed_out', hosts: []};
      account = {systemManaged: true, loggedIn: false};
      selectedModel = 'auto';
      feedSnapshot = null;
      feedDraft = null;
      feedRequest++;
      setNotice(ui.accountStatus);
      updateAccountButton();
      paintHosts();
      paintModelPicker();
      if (destination === 'feed') void refreshFeed();
    }
    void loadAccount(true);
  });
  api.onRelayStatus?.(() => void refreshHosts());
  setInterval(() => { if (!document.hidden) void refreshHosts(); }, 15_000);
  byId('host-chip').addEventListener('click', () => ui.accountButton.click());
  api.onWorkspaceChanged?.(detail => {
    if (detail?.scope === 'memory') memoryMarks.refresh(detail.sessionId);
    if (detail?.scope === 'feed') {
      if (destination === 'feed') void refreshFeed();
      return;
    }
    if (!detail?.messageId) scheduleWorkspaceRefresh();
  });
  void loadAccount();
  await refreshSessions();
  const first = home.mainId ?? sessions.keys().next().value;
  if (first) await selectSession(first);
  else {
    loading = false;
    paintHistory();
    paintChat();
  }
}
function selectedText(body) {
  const selection = window.getSelection();
  if (!selection?.rangeCount || !body.contains(selection.anchorNode) || !body.contains(selection.focusNode)) return '';
  return selection.toString().trim().slice(0, 2000);
}

function syncDrawers() {
  const shown = inspectorOpen && foldInspector.matches;
  const leftHidden = !narrow.matches && sidebarCollapsed;
  const rightHidden = !foldInspector.matches && inspectorCollapsed;
  const dock = byId('pet-dock');
  if (dock) {
    dock.hidden = destination !== 'chat' || (foldInspector.matches ? shown : !rightHidden);
    petDock?.setExpanded(shown || (!foldInspector.matches && !rightHidden));
  }
  document.querySelector('.layout').classList.toggle('left-collapsed', leftHidden);
  document.querySelector('.layout').classList.toggle('right-collapsed', rightHidden);
  inspector.classList.toggle('is-open', shown);
  inspector.inert = rightHidden || (foldInspector.matches && !shown) || sidebarOpen;
  ui.sidebarOpen.setAttribute('aria-expanded', String(narrow.matches ? sidebarOpen : !sidebarCollapsed));
  ui.sidebar.inert = leftHidden || (narrow.matches && !sidebarOpen) || shown;
  ui.workspace.inert = sidebarOpen || shown;
  byId('inspector-shade').hidden = !shown;
  byId('inspector-toggle').setAttribute('aria-expanded', String(foldInspector.matches ? shown : !inspectorCollapsed));
  let leftLabel;
  if (narrow.matches) leftLabel = sidebarOpen ? '关闭会话栏' : '打开会话栏';
  else leftLabel = sidebarCollapsed ? '打开会话栏' : '收起会话栏';
  let rightLabel;
  if (foldInspector.matches) rightLabel = shown ? '关闭活动边栏' : '打开活动边栏';
  else rightLabel = inspectorCollapsed ? '打开活动边栏' : '收起活动边栏';
  ui.sidebarOpen.setAttribute('aria-label', leftLabel);
  ui.sidebarOpen.title = leftLabel;
  byId('inspector-toggle').setAttribute('aria-label', rightLabel);
  byId('inspector-toggle').title = rightLabel;
}

function setInspector(open, focus = true) {
  if (open && sidebarOpen) setSidebar(false, false);
  if (!foldInspector.matches) {
    inspectorCollapsed = !open;
    prefs('ming.inspectorCollapsed', String(inspectorCollapsed));
  }
  inspectorOpen = open;
  syncDrawers();
  if (focus && foldInspector.matches) (open ? byId('inspector-close') : byId('inspector-toggle')).focus();
}

function setDestination(key, focus = false) {
  const wasChat = destination === 'chat';
  if (wasChat && key !== 'chat' && activeId) scrollPositions.set(activeId, ui.scroll.scrollTop);
  destination = key;
  pageDirty = true;
  const page = byId('content-page');
  page.hidden = key === 'chat';
  if (key !== 'chat') {
    page.classList.remove('page-enter');
    void page.offsetWidth;
    page.classList.add('page-enter');
  }
  ui.scroll.hidden = key !== 'chat';
  ui.composer.parentElement.parentElement.hidden = key !== 'chat';
  ui.sessionStatus.hidden = key !== 'chat';
  for (const control of document.querySelectorAll('[data-destination]')) {
    if (control.dataset.destination === key) control.setAttribute('aria-current', 'page');
    else control.removeAttribute('aria-current');
  }
  setSidebar(false, false);
  paintWorkspace();
  paintChat();
  if (key === 'feed') void refreshFeed();
  if (key === 'resources') void refreshLibrary();
  if (key === 'chat' && !wasChat && scrollPositions.has(activeId)) {
    ui.scroll.scrollTop = scrollPositions.get(activeId);
    scrollMode = 'held';
  }
  if (focus) {
    ui.title.tabIndex = -1;
    ui.title.focus();
  }
}

async function openHistory(id) {
  const historyItem = sessions.get(id) ?? [...home.sides ?? [], ...legacySides].find(item => item.id === id);
  if (historyItem?.sourceMessageId || historyItem?.kind === 'side' || historyItem?.type === 'side') {
    openSideSession(historyItem);
    return;
  }
  setDestination('chat');
  if (activeId !== id) await selectSession(id, { focus: true });
  else ui.message.focus();
}

function focusLinkedMessage() {
  if (loading || ui.scroll.hidden) return;
  const row = [...rendered.values()].find(entry => entry.node.dataset.messageId === linkedMessage);
  if (row) {
    if (focusedSection !== null) {
      focusedSection = null;
      paintTranscript(current().items.filter(item => rendered.has(item.seq)));
    }
    const section = row.node.closest('details.agent-section');
    if (section) section.open = true;
    row.node.scrollIntoView({ block: 'center' });
    row.node.focus({ preventScroll: true });
  }
  linkedMessage = null;
}

async function openSource(item) {
  if (!item.sourceSessionId) return;
  const sourceId = item.sourceSessionId;
  setDestination('chat');
  linkedMessage = item.sourceMessageId ?? null;
  if (activeId !== sourceId) await selectSession(sourceId);
  else focusLinkedMessage();
}

function alertZone() {
  return destination === 'chat' ? ui.notice : byId('page-notice') ?? ui.notice;
}

const mutations = new Set();

async function changeWorkspace(action, payload, confirmation, notice) {
  if (!api?.workspace) return false;
  const key = action + JSON.stringify(payload);
  if (mutations.has(key)) return false;
  mutations.add(key);
  try {
    await api.workspace(action, payload);
    if (action.startsWith('feed.')) await refreshFeed();
    else await refreshSessions();
    setNotice(notice?.isConnected ? notice : alertZone(), confirmation);
    return true;
  } catch (error) {
    setNotice(notice?.isConnected ? notice : alertZone(), messageOf(error), true);
    return false;
  } finally {
    mutations.delete(key);
  }
}

function prefillPrompt(text) {
  setDestination('chat');
  ui.message.value = text;
  ui.message.focus();
  updateComposer();
}

function paintFeedQuote() {
  if (!ui.feedQuote) return;
  ui.feedQuote.replaceChildren();
  ui.feedQuote.hidden = !feedQuote;
  if (!feedQuote) return;
  ui.feedQuote.append(element('span', '', '引用资讯：' + feedQuote.text));
  ui.feedQuote.append(button('quiet-button', '移除', () => { feedQuote = null; paintFeedQuote(); }));
}

async function refreshLibrary() {
  if (!api?.workspace) return;
  try {
    const request = ++libraryRequest;
    if (librarySection === 'spaces') {
      librarySnapshot = {entries: [], total: 0};
      if (destination === 'resources') { pageDirty = true; paintWorkspace(); }
      return;
    }
    const snapshot = await api.workspace('library.list', { section: librarySection, query: libraryQuery, limit: 200 });
    if (request !== libraryRequest) return;
    librarySnapshot = snapshot;
    if (destination === 'resources') { pageDirty = true; paintWorkspace(); }
  } catch (error) {
    setNotice(alertZone(), messageOf(error), true);
  }
}

function sectionList(title, items, createRow, empty) {
  const section = element('section', 'workspace-section');
  section.append(element('h2', 'section-title', title));
  const list = element('div', 'workspace-list');
  for (const item of items) list.append(createRow(item));
  if (!items.length && empty) list.append(element('p', 'workspace-empty', empty));
  section.append(list);
  return section;
}

function card(item, actions = [], opt = {}) {
  const node = element('article', 'workspace-card');
  node.dataset.workspaceId = item.id;
  const header = element('div', 'workspace-card-header');
  header.append(element('h3', '', item.title || '未命名'));
  if (item.status) {
    const status = element('span', 'workspace-badge', workspaceStatuses[item.status] || item.status);
    status.dataset.state = item.status;
    header.append(status);
  }
  node.append(header);
  if (item.summary) node.append(element('p', '', item.summary));
  if (opt.extra) node.append(...opt.extra.filter(Boolean));
  if (item.dueAt || opt.date && item.updatedAt) {
    node.append(element('p', 'workspace-time', currentTimeText(item.dueAt ?? item.updatedAt)));
  }
  if (item.sourceSessionId) actions.push(button('text-button', '查看来源', () => { void openSource(item); }));
  if (actions.length) {
    const controls = element('div', 'card-actions');
    controls.append(...actions);
    node.append(controls);
  }
  return node;
}

function activityGroups() {
  return splitActivities(home.activities ?? []);
}

const activityLabels = { approval: '需要你确认', running: '正在处理', scheduled: '已计划', today: '今天', older: '更早' };

function reasonLine(label, text) {
  const line = element('p', 'workspace-reason');
  line.append(element('span', 'reason-label', label), element('span', '', text));
  return line;
}

function activityCard(item) {
  const extra = [reasonLine('为什么出现', activityReason(item))];
  if (['waiting', 'approval', 'needs_approval', 'awaiting_approval'].includes(item.status)) {
    extra.push(element('p', 'workspace-attention', '请在系统授权窗口确认，铭荼会等你的决定。'));
  }
  return card(item, [], { date: true, extra });
}

function flowSteps(flow) {
  const list = element('ol', 'idea-flow');
  list.dataset.state = flow.state;
  list.setAttribute('aria-label', '点子进度');
  ideaSteps.forEach((label, index) => {
    const step = element('li', 'idea-step', label);
    step.dataset.step = index < flow.step ? 'done' : index === flow.step && flow.state !== 'expired' && flow.state !== 'dismissed' ? 'current' : 'todo';
    if (step.dataset.step === 'current') step.setAttribute('aria-current', 'step');
    list.append(step);
  });
  return list;
}

function ideaCard(item) {
  const actions = [];
  const flow = ideaFlow(item);
  const extra = [
    item.rationale ? reasonLine('为什么推荐', item.rationale) : null,
    flowSteps(flow),
    element('p', 'workspace-time', flow.note),
  ];
  if (flow.state === 'available') {
    actions.push(
      button('quiet-button', '立即做', () => { void changeWorkspace('idea.accept', { id: item.id, mode: 'run' }, '已提交处理。'); }),
      button('quiet-button', '加入目标', () => { void changeWorkspace('idea.accept', { id: item.id, mode: 'goal' }, '已加入目标。'); }),
      button('text-button', '忽略', () => { void changeWorkspace('idea.dismiss', { id: item.id }, '已忽略点子。'); }),
    );
  }
  return card(flow.state === 'expired' ? { ...item, status: 'expired' } : item, actions, { extra });
}

function goalCard(item) {
  const extra = [];
  if (Array.isArray(item.steps) && item.steps.length) {
    const steps = element('ol', 'goal-steps');
    item.steps.forEach(step => {
      const row = element('li', 'goal-step');
      const checkbox = element('input');
      checkbox.type = 'checkbox';
      checkbox.checked = step.status === 'completed';
      checkbox.disabled = !['active', 'paused'].includes(item.status);
      checkbox.setAttribute('aria-label', step.title);
      checkbox.addEventListener('change', () => void changeWorkspace('goal.step', {
        id: item.id, stepId: step.id, status: checkbox.checked ? 'completed' : 'pending' }, '目标进度已更新。'));
      row.append(checkbox, element('span', '', step.title));
      steps.append(row);
    });
    const progress = element('progress', 'goal-progress');
    progress.max = item.steps.length;
    progress.value = item.steps.filter(step => step.status === 'completed').length;
    progress.setAttribute('aria-label', item.title + '完成进度');
    extra.push(element('p', 'goal-progress-label', progress.value + ' / ' + progress.max + ' 步已完成'), progress, steps);
  }
  const actions = [];
  if (item.status === 'proposed') {
    actions.push(button('quiet-button', '编辑提案', () => editGoal(item)));
    actions.push(button('dialog-action primary', '确认建立目标', () => {
      void changeWorkspace('goal.confirm', {id: item.id}, '目标已建立。');
    }));
  } else actions.push(button('quiet-button', '编辑', () => editGoal(item)));
  if (item.status === 'active') actions.push(button('quiet-button', '立即运行', () => {
    void changeWorkspace('goal.run', { id: item.id }, '目标已加入队列。');
  }));
  for (const [status, label] of [['active', '继续'], ['paused', '暂停'], ['completed', '完成']]) {
    if (status !== item.status && (['active', 'paused', 'running', 'failed'].includes(item.status) ||
        item.status === 'completed' && status === 'active')) {
      actions.push(button('text-button', label, () => {
        void changeWorkspace('goal.status', { id: item.id, status }, '目标状态已更新。');
      }));
    }
  }
  return card(item, actions, {extra});
}

async function useResource(item) {
  try {
    const result = await api.workspace('resource.use', { id: item.id });
    if (!result?.text) return;
    if (activeId !== home.mainId) await selectSession(home.mainId);
    setDestination('chat');
    insertDraft(result.text);
    ui.message.focus();
  } catch (error) {
    setNotice(alertZone(), messageOf(error), true);
  }
}

function insertDraft(text) {
  const prior = ui.message.value.trimEnd();
  ui.message.value = [prior, text].filter(Boolean).join('\n\n').slice(0, ui.message.maxLength);
  ui.message.setSelectionRange(ui.message.value.length, ui.message.value.length);
  updateComposer();
}

async function showResource(item) {
  const dialog = byId('resource-dialog');
  const detail = byId('resource-detail');
  putText(byId('resource-dialog-title'), item.title || '未命名');
  setNotice(byId('resource-status'));
  detail.replaceChildren(element('p', 'workspace-time', '正在读取…'));
  if (!dialog.open) dialog.showModal();
  try {
    const result = await api.workspace('resource.detail', { id: item.id });
    const origin = resourceOrigin(result);
    const facts = element('dl', 'resource-facts');
    for (const [term, value] of [['类型', origin.type], ['更新于', currentTimeText(result.updatedAt)],
      ['快照时间', result.sourceAvailable === false ? currentTimeText(result.snapshotCapturedAt) : '']]) {
      if (value) facts.append(element('dt', '', term), element('dd', '', value));
    }
    const note = element('p', 'resource-origin', origin.text);
    note.dataset.state = origin.available ? 'live' : 'snapshot';
    const parts = [note, facts];
    if (result.summary && !result.text) parts.push(element('p', '', result.summary));
    if (result.text) parts.push(element('pre', 'resource-text', result.text));
    const controls = element('div', 'card-actions');
    controls.append(button('quiet-button', '用于对话', () => { dialog.close(); void useResource(result); }));
    if (result.sourceSessionId) controls.append(button('text-button', '查看来源', () => { dialog.close(); void openSource(result); }));
    parts.push(controls);
    detail.replaceChildren(...parts);
  } catch (error) {
    detail.replaceChildren();
    setNotice(byId('resource-status'), messageOf(error), true);
  }
}

function resourceCard(item) {
  const origin = resourceOrigin(item);
  const remove = button('text-button danger', '移出', () => {
    if (remove.dataset.armed !== 'true') {
      remove.dataset.armed = 'true';
      putText(remove, '确认移出');
      setTimeout(() => { if (remove.isConnected) { delete remove.dataset.armed; putText(remove, '移出'); } }, 4000);
      return;
    }
    void changeWorkspace('resource.remove', { id: item.id }, '已移出资源库。');
  });
  const tag = element('span', 'resource-type', origin.type);
  tag.dataset.type = item.type;
  const extra = [tag];
  if (!origin.available) {
    const note = element('p', 'resource-origin', origin.text);
    note.dataset.state = 'snapshot';
    extra.push(note);
  }
  const actions = [
    button('quiet-button', '详情', () => { void showResource(item); }),
    button('quiet-button', '打开', async () => {
      try {
        const result = await api.workspace('resource.open', { id: item.id });
        if (result?.sessionId) await openSource({ sourceSessionId: result.sessionId, sourceMessageId: result.messageId });
      } catch (error) {
        setNotice(alertZone(), messageOf(error), true);
      }
    }),
    button('quiet-button', '用于对话', () => { void useResource(item); }),
    button('text-button', item.pinned ? '取消置顶' : '置顶', () => {
      void changeWorkspace('resource.pin', { id: item.id, pinned: !item.pinned });
    }),
    remove,
  ];
  const node = card(item.pinned ? { ...item, status: 'pinned' } : item, actions, { date: true, extra });
  node.dataset.type = item.type;
  return node;
}

const pageIntros = {
  feed: '告诉铭荼你想读什么，它会为你编写新的版次。展开卡片阅读正文，喜欢的内容可以收藏。',
  activities: '这里记录铭荼做过、正在做和等待授权的步骤。点「查看来源」可以回到当时的对话。',
  ideas: '点子是铭荼根据对话和资讯提出的建议。采纳后可以立即交给铭荼执行，也可以加入目标按时运行，成果能存进资源库。',
  goals: '目标会按你设定的时间提醒或运行。完成条件写清楚，铭荼才知道什么时候算做完。',
  resources: '小程序、文件和对话成果都存在这里。「用于对话」会把内容放进输入框，不会自动发送；来源删除后仍保留快照。',
};

async function refreshFeed() {
  if (!api?.workspace) return;
  const request = ++feedRequest;
  feedLoading = !feedSnapshot;
  try {
    const result = await api.workspace('feed.list');
    if (request !== feedRequest) return;
    feedSnapshot = result;
    feedError = '';
  } catch (error) {
    if (request === feedRequest) feedError = messageOf(error);
  } finally {
    if (request === feedRequest) {
      feedLoading = false;
      pageDirty = true;
      paintWorkspace();
    }
  }
}

async function saveFeedPrompt(generate = false) {
  if (feedBusy || !api?.workspace) return;
  const prompt = (feedDraft ?? feedSnapshot?.preferences?.prompt ?? '').trim();
  if (!prompt) {
    setNotice(alertZone(), '请先填写每版要覆盖的主题。', true);
    return;
  }
  feedBusy = true;
  pageDirty = true;
  paintWorkspace();
  try {
    if (prompt !== feedSnapshot?.preferences?.prompt) await api.workspace('feed.prompt', {prompt});
    if (generate) await api.workspace('feed.generate');
    if (feedDraft?.trim() === prompt) feedDraft = undefined;
    await refreshFeed();
  } catch (error) {
    feedError = messageOf(error);
  } finally {
    feedBusy = false;
    pageDirty = true;
    paintWorkspace();
  }
}

function feedUnitCard(edition, unit) {
  const node = element('article', 'workspace-card feed-unit');
  node.dataset.workspaceId = unit.id;
  node.dataset.read = String(Boolean(unit.readAt));
  const details = element('details', 'feed-detail');
  details.open = expandedFeedUnits.has(unit.id);
  const summary = element('summary');
  summary.append(element('h3', '', unit.title), element('p', '', unit.summary));
  const content = element('div', 'feed-content', unit.content);
  details.append(summary, content);
  const sources = element('div', 'feed-sources');
  for (const source of Array.isArray(unit.sources) ? unit.sources : []) {
    let url;
    try { url = new URL(source.url); } catch { continue; }
    if (url.protocol !== 'https:' || url.username || url.password) continue;
    const link = element('a', '', source.title || url.hostname);
    link.href = url.href;
    link.target = '_blank';
    link.rel = 'noopener noreferrer';
    sources.append(link);
  }
  if (sources.childElementCount) {
    sources.prepend(element('span', 'feed-sources-label', '来源'));
    details.append(sources);
  }
  details.addEventListener('toggle', () => {
    if (details.open) {
      expandedFeedUnits.add(unit.id);
      if (!unit.readAt) void changeWorkspace('feed.read', {editionId: edition.id, unitId: unit.id});
    } else expandedFeedUnits.delete(unit.id);
  });
  const actions = element('div', 'card-actions feed-actions');
  actions.setAttribute('aria-label', '阅读反应');
  for (const [reaction, glyph, label] of [['love', '❤️', '喜欢']]) {
    const react = button('text-button feed-reaction', glyph, () => {
      void changeWorkspace('feed.react', {editionId: edition.id, unitId: unit.id,
        reaction: unit.reaction === reaction ? null : reaction});
    });
    react.title = label;
    react.setAttribute('aria-label', unit.reaction === reaction ? '取消喜欢' : '喜欢这条资讯');
    react.setAttribute('aria-pressed', String(unit.reaction === reaction));
    actions.append(react);
  }
  const save = button('text-button', unit.saved ? '已收藏' : '收藏', () => {
    void changeWorkspace('feed.react', {editionId: edition.id, unitId: unit.id, saved: !unit.saved});
  });
  save.setAttribute('aria-pressed', String(Boolean(unit.saved)));
  actions.append(button('text-button', '讨论', () => {
    feedQuote = feedReplyTarget(unit);
    feedQuote.text = unit.title + '\n' + unit.summary;
    setDestination('chat');
    paintFeedQuote();
    ui.message.focus();
  }), button('text-button', '起草目标', () => {
    void startStarterPrompt('根据《' + unit.title + '》起草一个长期目标，先和我确认完成条件与时间。\n' + unit.summary);
  }), save, element('span', 'feed-read-state', unit.readAt ? '已读' : '未读'));
  node.append(details, actions);
  return node;
}

function paintFeed(body) {
  const controls = element('form', 'feed-preferences');
  const label = element('label', '', '每版想读什么');
  label.htmlFor = 'feed-prompt';
  const prompt = element('textarea');
  prompt.id = 'feed-prompt';
  prompt.rows = 2;
  prompt.maxLength = 2000;
  prompt.placeholder = '例如，家庭理财、消费心理，以及适合周末尝试的摄影技巧';
  prompt.value = feedDraft ?? feedSnapshot?.preferences?.prompt ?? '';
  prompt.addEventListener('input', () => { feedDraft = prompt.value; });
  const actions = element('div', 'card-actions');
  const save = button('dialog-action', '保存主题', () => { void saveFeedPrompt(); });
  const writing = feedSnapshot?.editions?.some(edition => edition.status === 'writing');
  const generate = button('dialog-action primary', writing ? '正在写新版次…' : '生成新版次', () => { void saveFeedPrompt(true); });
  save.disabled = feedBusy;
  generate.disabled = feedBusy || Boolean(writing);
  actions.append(save, generate);
  controls.addEventListener('submit', event => { event.preventDefault(); void saveFeedPrompt(true); });
  controls.append(label, prompt, actions, element('small', 'feed-model-note', '生成一版会使用 SCA 模型额度。内容按主题编写，实时消息需以可核实的来源为准。'));
  const settings = element('details', 'reading-topic');
  settings.open = topicExpanded ?? (!feedLoading && !feedSnapshot?.editions?.length);
  settings.addEventListener('toggle', () => { if (settings.isConnected) topicExpanded = settings.open; });
  settings.append(element('summary', '', writing ? '正在编写新版…' : '关注主题与生成设置'), controls);
  body.append(settings);
  const filters = element('div', 'filter-chips feed-filters');
  for (const [filterId, title] of [['all', '全部版次'], ['unread', '未读'], ['saved', '我的收藏']]) {
    const filter = button('filter-chip', title, () => { feedFilter = filterId; pageDirty = true; paintWorkspace(); });
    filter.setAttribute('aria-pressed', String(feedFilter === filterId));
    filters.append(filter);
  }
  body.append(filters);
  if (feedError) body.append(element('p', 'notice', feedError));
  if (feedLoading) body.append(element('p', 'workspace-empty', '正在读取资讯版次…'));
  const editions = feedSnapshot?.editions ?? [];
  if (!feedLoading && !editions.length) body.append(element('p', 'workspace-empty', '保存想读的主题，再生成第一份资讯。'));
  let renderedUnits = 0;
  for (const day of feedSnapshot?.days ?? []) {
    const daySection = element('section', 'workspace-section feed-day');
    daySection.append(element('h2', 'section-title', day.date));
    for (const edition of day.editions) {
      const units = edition.units.filter(unit => {
        if (feedFilter === 'unread') return !unit.readAt || expandedFeedUnits.has(unit.id);
        return feedFilter === 'all' || unit.saved;
      });
      if (feedFilter !== 'all' && !units.length) continue;
      const section = element('section', 'feed-edition');
      const heading = element('header', 'feed-edition-heading');
      heading.append(element('h3', '', edition.title), element('small', '', currentTimeText(edition.createdAt)));
      section.append(heading, element('p', 'feed-origin', '根据「' + edition.prompt + '」编写'));
      if (edition.status === 'writing') {
        const progress = element('p', 'workspace-empty', '正在为你编写内容，完成后会显示在这里。');
        progress.setAttribute('role', 'status');
        section.append(progress);
      } else if (edition.status === 'failed') section.append(element('p', 'notice', edition.error || '这份版次未能完成，可以生成新版次重试。'));
      for (const unit of units) section.append(feedUnitCard(edition, unit));
      renderedUnits += units.length;
      daySection.append(section);
    }
    if (daySection.children.length > 1) body.append(daySection);
  }
  if (feedFilter !== 'all' && editions.length && !renderedUnits) {
    body.append(element('p', 'workspace-empty', feedFilter === 'saved' ? '还没有收藏的资讯。' : '这一批资讯都读完了。'));
  }
}

async function toggleArchivedIdeas() {
  if (archivedIdeas) archivedIdeas = null;
  else {
    try {
      const result = await api.workspace('idea.list', { includeArchived: true });
      archivedIdeas = Array.isArray(result) ? result : result?.ideas ?? [];
    } catch (error) {
      setNotice(alertZone(), messageOf(error), true);
      return;
    }
  }
  pageDirty = true;
  paintWorkspace();
}

async function startStarterPrompt(prompt) {
  if (home.mainId && activeId !== home.mainId) await selectSession(home.mainId);
  setDestination('chat');
  ui.message.value = [ui.message.value, prompt].filter(Boolean).join('\n');
  updateComposer();
  ui.message.focus();
}

function starterTemplate(title, description, actionLabel, action) {
  const node = element('article', 'workspace-card starter-template');
  node.append(element('h3', '', title), element('p', '', description),
    button('quiet-button', actionLabel, action));
  return node;
}

function paintWorkspace() {
  if (destination === 'chat' || !pageDirty) return;
  pageDirty = false;
  const page = byId('content-page');
  const previousScroll = page.scrollTop;
  const focused = page.contains(document.activeElement) ? document.activeElement : null;
  const focusCard = focused?.closest('[data-workspace-id]')?.dataset.workspaceId;
  const focusLabel = focused?.textContent;
  const feedSummaryFocused = destination === 'feed' && focused?.tagName === 'SUMMARY';
  const cadenceFocused = focused?.matches('.cadence select');
  const searchFocused = focused?.matches('.resource-search input') ? [focused.selectionStart, focused.selectionEnd] : null;
  const chipFocused = focused?.dataset.resourceType;
  const feedPromptFocus = focused?.id === 'feed-prompt' ? [focused.selectionStart, focused.selectionEnd] : null;
  const heading = element('header', 'page-heading');
  const status = element('p', 'notice');
  status.id = 'page-notice';
  status.setAttribute('role', 'status');
  status.hidden = true;
  const body = element('div', 'page-body');
  body.append(status);
  const intro = pageIntros[destination];
  if (intro && destination === 'feed') {
    const details = element('details', 'page-intro-collapsible');
    details.append(element('summary', '', '资讯说明'), element('p', '', intro));
    body.append(details);
  } else if (intro) body.append(element('p', 'page-intro', intro));
  if (destination === 'feed') {
    paintFeed(body);
  } else if (destination === 'activities') {
    const controls = element('label', 'cadence');
    controls.append(element('span', '', '点子更新频率'));
    const mode = element('select');
    mode.setAttribute('aria-label', '点子更新频率');
    for (const [value, label] of [['off', '关闭'], ['daily', '每天'], ['weekly', '每周']]) {
      const option = element('option', '', label);
      option.value = value;
      mode.append(option);
    }
    mode.value = home.prefs?.cadence ?? 'off';
    mode.addEventListener('change', () => { void changeWorkspace('prefs', { cadence: mode.value }, '摘要频率已更新。'); });
    controls.append(mode);
    controls.append(element('small', 'cadence-note', mode.value === 'off'
      ? '关闭自动生成点子。' : mode.value === 'daily' ? '每天根据近期进展生成点子。' : '每周根据近期进展生成点子。'));
    body.append(controls);
    const groups = activityGroups();
    for (const [key, label] of Object.entries(activityLabels)) {
      if (key !== 'older' || groups[key].length) body.append(sectionList(label, groups[key], activityCard, '暂无活动记录'));
    }
  } else if (destination === 'ideas') {
    const items = (home.ideas ?? []).filter(item => ideaFlow(item).state === 'available');
    body.append(sectionList('可做的事', items, ideaCard, '暂时没有新点子。可以从这些方向开始：'));
    if (!items.length) {
      const starters = element('div', 'starter-grid');
      starters.append(
        starterTemplate('关注股票与市场', '挑选关注的股票，了解价格变化、公告和重要新闻。', '开始对话', () => {
          void startStarterPrompt('帮我建立一个股票观察清单。先问我关注哪些股票，再帮我整理价格变化、公告和重要新闻。未经我确认不要交易。');
        }),
        starterTemplate('整理邮箱', '归纳待回复邮件、重要事项和需要跟进的时间。', '开始对话', () => {
          void startStarterPrompt('帮我整理邮箱，先列出待回复、重要通知和需要跟进的事项，并按紧急程度归类。执行任何发送或删除前先征求我的确认。');
        }),
        starterTemplate('每周生活简报', '把家庭日程、待办和关注的资讯整理成一份简报。', '开始对话', () => {
          void startStarterPrompt('帮我设计一份每周生活简报，包含重要日程、未完成待办和我关注的资讯。先了解我希望包含的内容和接收时间。');
        }),
      );
      body.append(starters);
    }
    const toggle = button('text-button', archivedIdeas ? '收起已处理' : '显示已处理的点子', () => { void toggleArchivedIdeas(); });
    toggle.setAttribute('aria-expanded', String(Boolean(archivedIdeas)));
    const toggleRow = element('div', 'archive-toggle');
    toggleRow.dataset.workspaceId = 'idea-archive';
    toggleRow.append(toggle);
    body.append(toggleRow);
    if (archivedIdeas) {
      const past = archivedIdeas.filter(item => ideaFlow(item).state !== 'available');
      body.append(sectionList('已处理', past, ideaCard, '还没有处理过的点子'));
    }
  } else if (destination === 'goals') {
    heading.append(button('dialog-action primary', '新建目标', () => editGoal()));
    body.append(heading, sectionList('我的目标', home.goals ?? [], goalCard, '还没有目标'));
    if (!(home.goals ?? []).length) {
      body.append(element('h2', 'section-title starter-heading', '可以从这些目标开始'));
      const starters = element('div', 'starter-grid');
      starters.append(
        starterTemplate('每周回顾关注股票', '每周整理自选股的价格变化、公告和新闻。', '使用这个目标', () => editGoal({
          title: '每周回顾关注股票', condition: '每周整理我关注的股票价格变化、公告和重要新闻，生成简明回顾。只做信息整理，不执行交易。',
          repeat: 'weekly', steps: ['检查关注列表', '汇总价格与公告', '整理本周重点'].map(title => ({title})),
        })),
        starterTemplate('每日整理邮箱', '每天汇总待回复邮件和近期需要处理的事项。', '使用这个目标', () => editGoal({
          title: '每日整理邮箱', condition: '每天整理新邮件，归纳待回复、重要通知和待办事项。不要发送或删除邮件，除非我明确确认。',
          repeat: 'daily', steps: ['筛选新邮件', '提取待回复和待办', '生成简短摘要'].map(title => ({title})),
        })),
        starterTemplate('每周计划回顾', '检查本周计划进度，整理未完成事项并规划下一周。', '使用这个目标', () => editGoal({
          title: '每周计划回顾', condition: '每周回顾已完成和未完成事项，整理阻碍，并提出下一周的计划建议。',
          repeat: 'weekly', steps: ['汇总本周进度', '标记未完成事项', '提出下周安排'].map(title => ({title})),
        })),
      );
      body.append(starters);
    }
  } else if (destination === 'resources') {
    const addFile = button('dialog-action primary', '添加文件', async () => {
      try {
        const section = librarySection === 'podcasts' ? 'podcasts' : librarySection === 'your_files' ? 'your_files' : 'artifacts';
        const result = await api.workspace('library.import', {section});
        if (result) {
          const summary = `导入完成 ${result.imported} 个，失败 ${result.failed} 个。`;
          const failures = result.files.filter(file => file.status === 'failed').slice(0, 4)
            .map(file => `${file.name}：${file.error}`).join('\n');
          setNotice(alertZone(), failures ? summary + '\n' + failures : summary, result.failed > 0);
        }
        await refreshLibrary();
      }
      catch (error) { setNotice(alertZone(), messageOf(error), true); }
    });
    heading.append(addFile);
    const fileNav = element('nav', 'resource-filter');
    fileNav.setAttribute('aria-label', '资源库分区');
    for (const [section, label] of [['spaces', '空间'], ['your_files', '文档'], ['images', '图片'], ['videos', '视频'], ['podcasts', '播客']]) {
      const tab = button('filter-chip', label, () => {
        librarySection = section;
        prefs('ming.librarySection', section);
        pageDirty = true;
        paintWorkspace();
        void refreshLibrary();
      });
      tab.setAttribute('aria-pressed', String(librarySection === section));
      fileNav.append(tab);
    }
    const resourceSearch = element('label', 'resource-search');
    const searchInput = element('input');
    searchInput.type = 'search';
    searchInput.placeholder = '搜索文件名或路径';
    searchInput.setAttribute('aria-label', '搜索资源库文件');
    searchInput.value = libraryQuery;
    searchInput.addEventListener('input', () => {
      libraryQuery = searchInput.value;
      if (libraryQuery.trim() && librarySection !== 'spaces') librarySection = 'search';
      void refreshLibrary();
    });
    resourceSearch.append(searchInput);
    body.append(heading, fileNav, resourceSearch);
    if (librarySection === 'spaces') {
      const apps = filterResources((home.resources ?? []).filter(item => item.type === 'app'), {query: libraryQuery});
      body.append(sectionList('空间', apps, resourceCard, '保存的小程序会出现在这里。'));
    } else if (!librarySnapshot) {
      body.append(element('p', 'workspace-empty', '正在读取资源库…'));
    } else {
      const entries = filterLibraryEntries(librarySnapshot.entries, libraryQuery);
      const list = element('div', 'library-file-list');
      for (const file of entries) {
        const row = element('article', 'workspace-card library-file');
        row.append(element('h3', '', file.name), element('p', '', file.path),
          element('small', '', new Intl.NumberFormat('zh-CN').format(file.size) + ' 字节 · ' + currentTimeText(file.modifiedAt)));
        const actions = element('div', 'card-actions');
        actions.append(button('quiet-button', '打开', async () => {
          try { await api.workspace('library.open', { path: file.path }); }
          catch (error) { setNotice(alertZone(), messageOf(error), true); }
        }));
        actions.append(button('quiet-button', '重命名', async () => {
          const name = window.prompt('输入新文件名', file.name);
          if (!name) return;
          try { await api.workspace('library.rename', { path: file.path, name }); await refreshLibrary(); }
          catch (error) { setNotice(alertZone(), messageOf(error), true); }
        }));
        actions.append(button('quiet-button danger', '删除', async () => {
          if (!window.confirm('删除“' + file.name + '”？')) return;
          try { await api.workspace('library.remove', { path: file.path }); await refreshLibrary(); }
          catch (error) { setNotice(alertZone(), messageOf(error), true); }
        }));
        row.append(actions);
        list.append(row);
      }
      if (!entries.length) {
        const empty = element('section', 'workspace-empty');
        empty.append(element('p', '', libraryQuery ? '没有符合条件的文件。' : '这里还没有文件。'));
        if (librarySection === 'images') {
          empty.append(button('quiet-button', '创建图像', () => prefillPrompt('帮我创建一张图片：')));
        } else if (librarySection === 'videos') {
          empty.append(button('quiet-button', '制作视频', () => prefillPrompt('帮我制作一个视频：')));
        } else if (librarySection === 'your_files') empty.append(button('quiet-button', '创建文档', () => prefillPrompt('帮我创建一份文档，主题是：')));
        list.append(empty);
      }
      body.append(list);
    }
    const resources = (home.resources ?? []).filter(item => item.type !== 'app');
    if (librarySection !== 'spaces') body.append(sectionList('已保存的对话成果', resources, resourceCard,
      '收藏和保存标记会留在这里，源文件仍位于各自的工作区。'));
  }
  page.replaceChildren(body);
  page.scrollTop = previousScroll;
  if (feedPromptFocus) {
    const input = page.querySelector('#feed-prompt');
    input?.focus({preventScroll: true});
    input?.setSelectionRange(...feedPromptFocus);
  } else if (focusCard) {
    const cardNode = [...page.querySelectorAll('[data-workspace-id]')].find(node => node.dataset.workspaceId === focusCard);
    const actions = [...cardNode?.querySelectorAll('button') ?? []];
    const summaryTarget = feedSummaryFocused ? cardNode?.querySelector('summary') : null;
    (summaryTarget ?? actions.find(action => action.textContent === focusLabel) ?? actions[0] ?? ui.title).focus({ preventScroll: true });
  } else if (cadenceFocused) {
    page.querySelector('.cadence select')?.focus({ preventScroll: true });
  } else if (searchFocused) {
    const input = page.querySelector('[aria-label="搜索资源库文件"]');
    input?.focus({ preventScroll: true });
    input?.setSelectionRange(...searchFocused);
  } else if (chipFocused) {
    page.querySelector('[data-resource-type="' + chipFocused + '"]')?.focus({ preventScroll: true });
  }
}

function editGoal(item = {}) {
  const form = byId('goal-form');
  form.reset();
  goalSource = item;
  putText(byId('goal-dialog-title'), item.status === 'proposed' ? '确认目标提案' : item.id ? '编辑目标' : '新建目标');
  form.elements.title.value = item.title ?? '';
  form.elements.condition.value = item.condition ?? item.summary ?? '';
  form.elements.dueAt.value = localDateInput(item.dueAt);
  form.elements.repeat.value = item.repeat ?? 'none';
  form.elements.steps.value = Array.isArray(item.steps) ? item.steps.map(step => step.title).join('\n') : '';
  form.elements.steps.readOnly = Boolean(item.id && item.status !== 'proposed');
  setNotice(byId('goal-status'));
  byId('goal-dialog').showModal();
  form.elements.title.focus();
}

async function saveGoal(event) {
  event.preventDefault();
  const form = event.currentTarget;
  const controls = form.elements;
  const date = controls.dueAt.value ? new Date(controls.dueAt.value) : null;
  const payload = { title: controls.title.value.trim(), condition: controls.condition.value.trim(), repeat: controls.repeat.value,
    steps: controls.steps.value.split(/\r?\n/u).map(step => step.trim()).filter(Boolean).slice(0, 12) };
  if (!payload.title || !payload.condition) return;
  if (date && Number.isFinite(date.getTime())) payload.dueAt = date.toISOString();
  for (const key of ['id', 'sourceSessionId', 'sourceMessageId']) if (goalSource?.[key]) payload[key] = goalSource[key];
  const submit = form.querySelector('[type="submit"]');
  submit.disabled = true;
  try {
    const proposal = !goalSource?.id || goalSource?.status === 'proposed';
    const action = proposal ? 'goal.propose' : 'goal.save';
    const message = proposal ? '目标提案已保存，请确认后开始追踪。' : '目标已保存。';
    if (await changeWorkspace(action, payload, message, byId('goal-status'))) {
      byId('goal-dialog').close();
      setNotice(alertZone(), message);
    }
  } finally {
    submit.disabled = false;
  }
}

const stepList = element('div', 'inspector-steps');
const queueList = element('div', 'queue-list');
const inspectorQueues = byId('inspector-queues');
inspectorQueues.append(stepList, queueList);
let lastQueueKey = '';

function paintInspector() {
  const main = conversations.get(home.mainId ?? activeId);
  const visible = side ? conversations.get(side.id) : main;
  const liveRun = visible?.activeRunId;
  const inspectedRun = liveRun ?? visible?.lastEnd?.runId;
  const activity = (visible?.items ?? []).filter(item => item.runId === inspectedRun &&
    (item.kind === 'tool' || item.kind === 'approval'));
  const waiting = activity.some(item => item.kind === 'approval' && visible.displayStatus(item) === 'waiting');
  const state = waiting ? 'waiting' : liveRun ? 'running' :
    visible?.lastEnd?.status === 'completed' ? 'completed' : visible?.lastEnd?.status === 'failed' ? 'failed' : 'idle';
  const currentTool = [...activity].reverse().find(item => item.kind === 'tool');
  const latestActivity = activity.at(-1);
  const acknowledged = liveRun && latestActivity?.kind === 'approval' &&
    ['allowed', 'denied'].includes(visible.displayStatus(latestActivity));
  const petState = {
    phase: acknowledged ? 'acknowledged' : liveRun && !activity.length ? 'thinking' : state,
    taskId: activity.length ? inspectedRun : undefined,
    toolName: currentTool?.toolName,
    title: latestActivity?.title || currentTool?.title || (liveRun ? '铭荼正在处理' :
      visible?.lastEnd?.status === 'failed' ? '这次处理遇到问题' : visible?.lastEnd?.status === 'completed' ? '任务已完成' : '铭荼'),
    statusText: waiting ? '等待你确认' : state === 'failed' ? '可以查看失败原因' : liveRun ? '查看当前执行步骤' : '查看伙伴与活动',
  };
  pet?.update(petState);
  petDock?.update(petState);
  const steps = activity.slice(-24).map(item => [item, visible.displayStatus(item), item.sessionId + ':' + item.seq]);
  const sideSteps = byId('side-steps');
  reconcileRows(stepList, stepRows, side ? [] : steps, activityNode);
  reconcileRows(sideSteps, sideStepRows, side ? steps : [], activityNode);
  stepList.hidden = side || !steps.length;
  sideSteps.hidden = !side || !steps.length;

  const groups = activityGroups();
  const activeSide = activeId ?? home.mainId;
  const sideLinks = [...home.sides ?? [], ...legacySides].filter(item => !item.sourceSessionId || item.sourceSessionId === activeSide);
  const nextKey = JSON.stringify([groups, sideLinks, activeSide, Boolean(steps.length)]);
  if (nextKey !== lastQueueKey) {
    lastQueueKey = nextKey;
    const sections = ['approval', 'running', 'scheduled', 'today'].filter(key => groups[key].length).map(key => sectionList(activityLabels[key],
      groups[key].slice(0, 4), item => {
        const row = card(item);
        row.classList.add('queue-card');
        return row;
      }, '暂无'));
    if (sideLinks.length) sections.push(sectionList('侧聊', sideLinks, item => {
      const opener = button('queue-link', item.title || '侧聊', () => openSideSession(item));
      return opener;
    }));
    if (!sections.length && !steps.length) sections.push(element('p', 'workspace-empty', '有任务时，可以在这里查看进度和审批。'));
    queueList.replaceChildren(...sections);
  }
  paintSide();
}

async function openSide(item, selection) {
  if (!api?.workspace) return;
  try {
    const anchor = messageId(item);
    const result = await api.workspace('side.open', { sessionId: item.sessionId, messageId: anchor, ...(selection ? { selection } : {}) });
    if (!result?.id) throw new Error('未能打开侧聊。');
    openSideSession({ ...result, sourceSessionId: item.sessionId, sourceMessageId: anchor, selection, summary: selection || item.text });
  } catch (error) {
    setNotice(ui.notice, messageOf(error), true);
  }
}

function openSideSession(item, jumpId = null) {
  const generation = ++sideGeneration;
  if (side) {
    drafts.set(side.id, sideMessage.value);
    scrollPositions.set(side.id, byId('side-transcript').scrollTop);
  }
  cleanupRows(sideRows);
  byId('side-transcript').replaceChildren();
  side = item;
  paintHistory();
  sideMessage.value = drafts.get(item.id) ?? '';
  setNotice(byId('side-notice'));
  putText(byId('inspector-title'), '侧聊');
  putText(byId('side-anchor'), item.selection || item.summary || item.title || '关联消息');
  byId('inspector-main').hidden = true;
  byId('side-chat').hidden = false;
  sideForceScroll = true;
  setInspector(true, false);
  paintInspector();
  sideMessage.focus();
  void api.openSession(item.id).then(snapshot => {
    if (sideGeneration !== generation) return;
    conversationFor(item.id).restore(snapshot);
    paintInspector();
    if (scrollPositions.has(item.id)) byId('side-transcript').scrollTop = scrollPositions.get(item.id);
    if (jumpId) {
      const row = [...sideRows.values()].find(entry => entry.node.dataset.messageId === jumpId)?.node;
      row?.scrollIntoView({ block: 'center' });
      row?.focus({ preventScroll: true });
    }
  }).catch(error => {
    if (sideGeneration === generation) setNotice(byId('side-notice'), messageOf(error), true);
  });
}

function closeSide() {
  if (!side) return;
  drafts.set(side.id, sideMessage.value);
  scrollPositions.set(side.id, byId('side-transcript').scrollTop);
  side = null;
  paintHistory();
  sideGeneration++;
  cleanupRows(sideRows);
  byId('side-transcript').replaceChildren();
  byId('side-chat').hidden = true;
  byId('inspector-main').hidden = false;
  putText(byId('inspector-title'), '活动边栏');
  byId('inspector-title').tabIndex = -1;
  byId('inspector-title').focus();
  paintInspector();
}

function paintSide() {
  if (!side) return;
  const conversation = conversations.get(side.id);
  const transcript = byId('side-transcript');
  const tail = transcript.scrollHeight - transcript.scrollTop - transcript.clientHeight < 64;
  const running = Boolean(conversation?.activeRunId);
  byId('side-send').disabled = pendingSends.has(side.id) || !sideMessage.value.trim();
  byId('side-stop').hidden = !running;
  byId('side-stop').disabled = pendingStops.has(side.id);
  const onlyMessages = conversation?.items.filter(item => messageRenderers[item.kind] && (item.kind !== 'text' || item.text)) ?? [];
  reconcileRows(transcript, sideRows, onlyMessages.map(item =>
    [item, conversation.displayStatus(item), item.seq]), item => messageRenderers[item.kind](item));
  if (tail || sideForceScroll) transcript.scrollTop = transcript.scrollHeight;
  sideForceScroll = false;
}

async function sendSide(event) {
  event.preventDefault();
  const id = side?.id;
  const text = sideMessage.value.trim();
  if (!id || !text || byId('side-send').disabled) return;
  pendingSends.add(id);
  sideMessage.value = '';
  drafts.set(id, '');
  setNotice(byId('side-notice'));
  paintSide();
  try {
    if (await api.send(id, text) === false) throw new Error('服务拒绝了发送请求。');
  } catch (error) {
    if (side?.id === id) {
      if (!sideMessage.value) sideMessage.value = text;
      setNotice(byId('side-notice'), messageOf(error), true);
    } else if (!drafts.get(id)) drafts.set(id, text);
  } finally {
    pendingSends.delete(id);
    paintSide();
  }
}

for (const control of document.querySelectorAll('[data-destination]')) {
  control.addEventListener('click', () => {
    const key = control.dataset.destination;
    setDestination(key, true);
    if (key === 'chat' && home.mainId && activeId !== home.mainId) void selectSession(home.mainId);
  });
}
foldInspector.addEventListener('change', () => { inspectorOpen = false; syncDrawers(); });
byId('inspector-toggle').addEventListener('click', () => setInspector(foldInspector.matches ? !inspectorOpen : inspectorCollapsed));
byId('inspector-close').addEventListener('click', () => setInspector(false));
byId('inspector-shade').addEventListener('click', () => setInspector(false));
byId('side-back').addEventListener('click', closeSide);
byId('goal-close').addEventListener('click', () => byId('goal-dialog').close());
byId('goal-form').addEventListener('submit', saveGoal);
sideForm.addEventListener('submit', sendSide);
sideMessage.addEventListener('input', paintSide);
sideMessage.addEventListener('keydown', event => {
  if (event.key === 'Enter' && !event.isComposing && event.keyCode !== 229 && !event.shiftKey && !event.altKey) {
    event.preventDefault();
    if (!byId('side-send').disabled) sideForm.requestSubmit();
  }
});
byId('side-stop').addEventListener('click', async () => {
  try { await api.stop(side.id); }
  catch (error) { setNotice(byId('side-notice'), messageOf(error), true); }
});
document.addEventListener('keydown', event => {
  if (!foldInspector.matches || !inspectorOpen || document.querySelector('dialog[open]')) return;
  if (event.key === 'Escape') setInspector(false);
  if (event.key !== 'Tab') return;
  const controls = [...inspector.querySelectorAll('button:not(:disabled), textarea, summary, [tabindex="0"]')]
    .filter(node => node.getClientRects().length);
  if (event.shiftKey && document.activeElement === controls[0]) {
    event.preventDefault();
    controls.at(-1)?.focus();
  } else if (!event.shiftKey && document.activeElement === controls.at(-1)) {
    event.preventDefault();
    controls[0]?.focus();
  }
});

pet = mountPet(byId('pet-slot'), { state: 'idle', onLocate() {
  const firstStep = stepList.querySelector('summary, article');
  firstStep?.scrollIntoView({ block: 'nearest' });
  if (firstStep?.tagName === 'ARTICLE') firstStep.tabIndex = -1;
  firstStep?.focus({ preventScroll: true });
} });
petDock = mountPetDock(byId('pet-dock'), { state: 'idle', onOpenInspector() { setInspector(true); } });
syncDrawers();
void start();
