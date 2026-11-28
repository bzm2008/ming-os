export const destinations = {
  chat: { title: '对话' },
  feed: { title: '动态' },
  activities: { title: '活动记录' },
  ideas: { title: '点子' },
  goals: { title: '目标' },
  resources: { title: '资源库' },
};

export const workspaceStatuses = {
  active: '进行中', paused: '已暂停', completed: '已完成', queued: '排队中',
  running: '正在处理', waiting: '等待授权', approval: '等待授权', pending: '待处理',
  scheduled: '已计划', failed: '失败', denied: '已拒绝', timeout: '已超时', timed_out: '执行超时', stopped: '已停止',
  accepted: '已采纳', dismissed: '已忽略', saved: '已保存', allowed: '已允许',
  available: '可采纳', expired: '已过期', pinned: '已置顶',
};

export const isApproval = item => ['waiting', 'approval', 'needs_approval', 'awaiting_approval'].includes(item.status);
export const isRunning = item => ['queued', 'running'].includes(item.status);
export const isScheduled = item => ['scheduled', 'planned'].includes(item.status);

export function splitActivities(activities, now = new Date()) {
  const groups = { approval: [], running: [], scheduled: [], today: [], older: [] };
  for (const item of activities) {
    const date = item.updatedAt ? new Date(item.updatedAt) : null;
    if (isApproval(item)) groups.approval.push(item);
    else if (isRunning(item)) groups.running.push(item);
    else if (isScheduled(item)) groups.scheduled.push(item);
    else if (date?.toDateString() === now.toDateString()) groups.today.push(item);
    else groups.older.push(item);
  }
  return groups;
}

export function searchHistory(history, query) {
  const words = query.normalize('NFKC').toLocaleLowerCase().trim().split(/\s+/u).filter(Boolean);
  return history.filter(item => {
    const title = (item.title ?? '').normalize('NFKC').toLocaleLowerCase();
    return words.every(word => title.includes(word));
  });
}

export function messageId(item) {
  return item.sessionId + ':' + item.seq;
}

export function currentTimeText(value) {
  const date = new Date(value);
  return Number.isFinite(date.getTime()) ? new Intl.DateTimeFormat('zh-CN', {
    month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit', hour12: false,
  }).format(date) : '';
}

export function localDateInput(value) {
  if (!value) return '';
  const date = new Date(value);
  if (!Number.isFinite(date.getTime())) return '';
  const local = new Date(date.getTime() - date.getTimezoneOffset() * 60_000);
  return local.toISOString().slice(0, 16);
}

const activityReasons = {
  text: '铭荼在对话里给出了回复',
  approval: '铭荼要做的操作需要你同意',
  tool: '铭荼在对话里调用了工具',
  task: '对话中创建了任务',
  'goal-run': '目标按计划运行了一次',
  goal: '你设置的目标到了计划时间',
  end: '一次对话运行结束了',
  artifact: '铭荼保存了一个小程序',
  note: '侧聊结论被带回了主对话',
};

export function activityReason(item) {
  const base = activityReasons[item.kind] ?? '对话中发生了变化';
  if (item.kind === 'goal') return item.dueAt ? base + '：' + currentTimeText(item.dueAt) : '你设置了一个进行中的目标';
  return item.sourceSessionId ? base + '。' : base + '，但来源对话已不可用。';
}

export const ideaSteps = ['采纳点子', '铭荼执行', '成果存入资源库'];

export function ideaFlow(idea, now = new Date()) {
  const expires = idea.expiresAt ? new Date(idea.expiresAt) : null;
  const expired = idea.status === 'expired' || (idea.status === 'available' && expires && expires <= now);
  if (expired) return { state: 'expired', step: 0, note: '已过期，不会再出现在推荐里。' };
  if (idea.status === 'dismissed') return { state: 'dismissed', step: 0, note: '你忽略了这个点子。' };
  if (idea.status === 'accepted') {
    return idea.acceptedMode === 'goal'
      ? { state: 'accepted', step: 1, note: '已加入目标，到时间由铭荼执行。' }
      : { state: 'accepted', step: 2, note: '已交给铭荼执行，结果会出现在对话里，可以存入资源库。' };
  }
  const note = expires ? '保留到 ' + currentTimeText(expires) + '，之后自动过期。' : '可以立即做，也可以先加入目标。';
  return { state: 'available', step: 0, note };
}

export const resourceTypes = { app: '小程序', file: '文件', result: '对话成果' };

export function resourceOrigin(item) {
  const type = resourceTypes[item.type] ?? '资源';
  if (item.sourceAvailable === false) {
    const when = currentTimeText(item.snapshotCapturedAt ?? item.updatedAt);
    return { type, available: false, text: '来源已不可用，下面是' + (when ? ' ' + when + ' ' : '') + '保存的快照。' };
  }
  if (item.type === 'file') return { type, available: true, text: '你从电脑里添加的文件。' };
  if (item.type === 'app') return { type, available: true, text: '铭荼为你生成的小程序，可以直接打开。' };
  return { type, available: true, text: '从对话中保存，可以回到原来的位置。' };
}

export function filterResources(resources, { type = 'all', query = '' } = {}) {
  const words = query.normalize('NFKC').toLocaleLowerCase().trim().split(/\s+/u).filter(Boolean);
  return resources.filter(item => {
    if (type !== 'all' && item.type !== type) return false;
    const haystack = ((item.title ?? '') + ' ' + (item.summary ?? '')).normalize('NFKC').toLocaleLowerCase();
    return words.every(word => haystack.includes(word));
  }).sort((a, b) => Number(Boolean(b.pinned)) - Number(Boolean(a.pinned)));
}

export function libraryPresetLabel(preset) {
  return ({ recents: 'Library', artifacts: '产物', media: '媒体' })[preset] ?? 'Documents';
}

export function filterLibraryEntries(entries, query = '') {
  const needle = String(query ?? '').normalize('NFKC').toLocaleLowerCase().trim();
  return [...(Array.isArray(entries) ? entries : [])]
    .filter(entry => !needle || `${entry.name ?? ''} ${entry.path ?? ''}`.normalize('NFKC').toLocaleLowerCase().includes(needle))
    .sort((a, b) => String(b.modifiedAt ?? '').localeCompare(String(a.modifiedAt ?? '')));
}

export function feedReplyTarget(unit) {
  if (!unit?.id) return null;
  return { type: 'feed_unit', unitId: String(unit.id), text: String(unit.title || unit.summary || '').slice(0, 200) };
}

export function memoryBudgetText(bytes) {
  const value = Number(bytes) || 0;
  if (value === 0) return '不带入任何记忆';
  return '每次最多带入约 ' + Math.round(value / 3) + ' 个汉字';
}

export function usageProgress(usage = {}) {
  const used = Number(usage.used);
  const limit = Number(usage.limit);
  if (!Number.isFinite(used) || !Number.isFinite(limit) || used < 0 || limit <= 0) {
    return { percent: null, label: '用量上限暂不可用', state: 'unknown' };
  }
  const percent = Math.min(100, Math.max(0, Math.round(used / limit * 100)));
  const money = usage.currency === 'CNY';
  const format = value => money ? '¥' + value.toFixed(2) : value + ' 次';
  return { percent, label: '已用 ' + format(used) + ' / ' + format(limit), state: percent >= 100 ? 'full' : 'normal' };
}

export class MemoryMarks {
  #load;
  #known = new Map();
  #pending = new Map();
  #watchers = new Set();

  constructor(load) {
    this.#load = load;
  }

  watch(sessionId, messageId, show) {
    const watcher = { sessionId, messageId, show, token: 0 };
    this.#watchers.add(watcher);
    show(this.#known.get(sessionId)?.has(messageId) ?? false);
    void this.#sync(watcher);
    return () => {
      this.#watchers.delete(watcher);
      watcher.token++;
    };
  }

  refresh(sessionId) {
    for (const key of [...this.#pending.keys()]) if (!sessionId || key === sessionId) this.#pending.delete(key);
    for (const watcher of this.#watchers) if (!sessionId || watcher.sessionId === sessionId) void this.#sync(watcher);
  }

  #ids(sessionId) {
    if (!this.#pending.has(sessionId)) {
      const pending = Promise.resolve().then(() => this.#load(sessionId)).then(result => {
        const ids = new Set(result?.messageIds ?? []);
        if (this.#pending.get(sessionId) === pending) this.#known.set(sessionId, ids);
        return ids;
      }, () => {
        if (this.#pending.get(sessionId) === pending) this.#pending.delete(sessionId);
        return null;
      });
      this.#pending.set(sessionId, pending);
    }
    return this.#pending.get(sessionId);
  }

  async #sync(watcher) {
    const token = ++watcher.token;
    const ids = await this.#ids(watcher.sessionId);
    if (ids && token === watcher.token && this.#watchers.has(watcher)) watcher.show(ids.has(watcher.messageId));
  }
}

export const hostIdPattern = /^[A-Za-z0-9_-]{1,160}$/u;

// Mirrors the Worker's GET /api/hosts payload: {defaultHostId, hosts: [{id, kind, online, lastSeenAt}]}.
export function normalizeHosts(value) {
  const hosts = Array.isArray(value?.hosts) ? value.hosts.filter(item => hostIdPattern.test(item?.id || '')).slice(0, 50)
    .map(item => ({id: item.id, kind: item.kind === 'official-vps' ? 'official-vps' : 'desktop', online: item.online === true,
      lastSeenAt: typeof item.lastSeenAt === 'string' ? item.lastSeenAt : ''})) : [];
  return {defaultHostId: hostIdPattern.test(value?.defaultHostId || '') ? value.defaultHostId : null, hosts};
}

export function hostLabel(host, selfHostId) {
  if (!host) return '未登记主机';
  if (host.kind === 'official-vps') return '官方 VPS';
  return host.id === selfHostId ? '本机' : '桌面 ' + host.id.slice(0, 6);
}

// The desktop main conversation always executes on this machine, so it may only send when this
// machine is (or is last known to be) the account's default host. Anything else would run on the wrong host.
export function desktopRouting(snapshot = {}) {
  const {status = 'unknown', selfHostId = null} = snapshot;
  const {defaultHostId, hosts} = normalizeHosts(snapshot);
  const remote = defaultHostId && defaultHostId !== selfHostId ? hosts.find(item => item.id === defaultHostId) ?? {id: defaultHostId, kind: 'desktop'} : null;
  if (status === 'ok') {
    if (remote) {
      return {state: 'remote', canSend: false, tone: 'warn',
        text: `主对话当前由${hostLabel(remote, selfHostId)}运行（${remote.online ? '在线' : '离线'}）。本窗口会连接远程主对话，本机运行已暂停。`};
    }
    const self = hosts.find(item => item.id === selfHostId);
    return {state: 'local', canSend: true, tone: self?.online ? 'ok' : 'muted',
      text: self?.online ? '本机是主对话运行主机 · 云端在线' : defaultHostId ? '本机是主对话运行主机 · 等待云端确认在线' : '尚未选定运行主机，本机发送会在这台电脑执行'};
  }
  if (status === 'unsupported') return {state: 'local', canSend: true, tone: 'muted', text: '云端服务未提供主机列表（旧版），主对话在本机执行。'};
  if (status === 'signed_out') return {state: 'local', canSend: true, tone: 'muted', text: '未登录 SCA：主对话仅在本机运行，不跨端同步。'};
  if (remote) {
    return {state: 'remote', canSend: false, tone: 'warn',
      text: `云端暂时不可达。上次记录的运行主机是${hostLabel(remote, selfHostId)}，为避免在错误主机执行，本窗口暂时停止发送。`};
  }
  if (status === 'offline') return {state: 'local', canSend: true, tone: 'muted', text: '云端暂时不可达：主对话在本机执行，恢复连接后同步。'};
  return {state: 'unknown', canSend: false, tone: 'muted', text: '正在连接云端并确认运行主机…'};
}
