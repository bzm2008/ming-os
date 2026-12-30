export const destinations = {
  chat: { title: '对话' },
  feed: { title: '资讯' },
  activities: { title: '活动记录' },
  ideas: { title: '点子' },
  goals: { title: '目标' },
  resources: { title: '资源库' },
};

export const workspaceStatuses = {
  active: '进行中', proposed: '等待确认', paused: '已暂停', completed: '已完成', queued: '排队中',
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

export function modelOptionLabel(model = {}) {
  const parts = [model.name || model.id];
  if (model.billingMode) parts.push(model.billingMode);
  const price = (value, currency = model.currency) => {
    if (!Number.isFinite(value)) return '';
    const amount = new Intl.NumberFormat('zh-CN', {maximumSignificantDigits: 17}).format(value);
    return currency === 'CNY' ? '¥' + amount : [amount, currency].filter(Boolean).join(' ');
  };
  const perMillion = model.paygInputPer1m != null || model.inputRmbPer1m != null ||
    model.paygOutputPer1m != null || model.outputRmbPer1m != null;
  const tokenPrice = (label, payg, rmb, generic) => {
    const amount = payg != null ? price(payg) : rmb != null ? price(rmb, 'CNY') : price(generic);
    if (!amount) return '';
    const unit = payg != null || rmb != null ? '每百万 tokens' : '计费单位未提供';
    return label + ' ' + amount + (model.priceBasis || model.billingUnit || !perMillion ? '' : ' / ' + unit);
  };
  const tokens = [
    tokenPrice('输入', model.paygInputPer1m, model.inputRmbPer1m, model.inputPrice),
    tokenPrice('输出', model.paygOutputPer1m, model.outputRmbPer1m, model.outputPrice),
  ].filter(Boolean);
  if (tokens.length) parts.push(tokens.join(' / '));
  const call = model.paygCallPrice != null ? price(model.paygCallPrice, 'CNY') : price(model.callPrice);
  if (call) parts.push('调用 ' + call + (model.paygCallPrice != null ? ' / 次' : ''));
  if (model.billingHint) parts.push(model.billingHint);
  if (model.priceBasis) parts.push(model.priceBasis);
  if (model.billingUnit && model.billingUnit !== model.priceBasis) parts.push(model.billingUnit);
  if (((tokens.length && !perMillion) || (call && model.paygCallPrice == null)) && !model.priceBasis && !model.billingUnit) parts.push('计费单位未提供');
  if (model.requiresTier) parts.push(`需 ${model.requiresTier}`);
  if (model.available === false) parts.push(model.unavailableReason || '暂不可用');
  return parts.join(' · ');
}

export function modelOptionPresentation(value = {}) {
  const model = typeof value === 'string' ? {id: value, name: value} : value;
  const name = model.name || model.id || '';
  const accessibleLabel = modelOptionLabel(model);
  return {
    name,
    subtitle: accessibleLabel.slice(String(name).length).replace(/^ · /u, ''),
    accessibleLabel,
  };
}

export function agentSections(items = [], currentAgentId = null) {
  const list = Array.isArray(items) ? items : [];
  const focus = typeof currentAgentId === 'string' ? currentAgentId.trim() : '';
  const main = [];
  const byAgent = new Map();
  for (const item of list) {
    const agentId = String(item?.agentId ?? '').trim();
    const depth = Number(item?.agentDepth);
    if (agentId && Number.isFinite(depth) && depth > 0) {
      if (!byAgent.has(agentId)) byAgent.set(agentId, []);
      byAgent.get(agentId).push(item);
    } else {
      main.push(item);
    }
  }
  const sections = [];
  if (main.length) sections.push({kind: 'main', subagentNumber: null, items: main});
  [...byAgent.entries()].forEach(([agentId, group], index) => sections.push({kind: 'subagent', subagentNumber: index + 1,
    agentId, agentDepth: Number(group[0]?.agentDepth), items: group}));
  return focus ? sections.filter(section => (section.agentId ?? 'main') === focus) : sections;
}

export function accountQuotaPresentation(account) {
  const managed = account?.systemManaged === true;
  const mode = account?.mode;
  const usage = account?.usage;
  const money = usage?.currency === 'CNY';
  const supported = !managed || mode === 'paid' && money || mode === 'free' && !money;
  const metrics = usage && supported ? {
    usage, money,
    period: managed && money ? '本期套餐预算' : money ? '本期用量' : '本月用量',
    entries: managed && money
      ? [['本期套餐已用', usage.used], ['套餐预算剩余', usage.balance], ['套餐预算上限', usage.limit]]
      : [['本月已用', usage.used], [managed ? 'Free 剩余次数' : '可用额度', money ? usage.balance : usage.remaining],
        ['月度额度', usage.limit]],
  } : null;
  const included = account?.autoFree?.remaining;
  const autoText = (!managed || mode === 'paid') && Number.isSafeInteger(included) && included >= 0
    ? (managed ? '套餐内 Auto 剩余 ' : 'Auto 免费调用剩余 ') + included + ' 次' : '';
  return {metrics, autoText};
}

export function modelBalanceNotice(account) {
  const usage = account?.usage;
  if (!account?.loggedIn) return '';
  if (account.systemManaged === true) {
    if (account.mode === 'payg') return '当前账户只有按量余额。系统聊天不会使用这笔余额。';
    if (account.mode === 'free') {
      return usage?.currency !== 'CNY' && usage?.remaining === 0
        ? '本月 Free 次数已用完，请在 Scallion 查看用量和重置时间。' : '';
    }
    if (account.mode === 'paid') {
      return usage?.currency === 'CNY' && usage.balance === 0 && account.autoFree?.remaining === 0
        ? '套餐内 Auto 次数和套餐预算已用完。系统聊天不会使用按量余额。' : '';
    }
    return '暂无法确认账户的免费或套餐资格。系统聊天不会使用按量余额。';
  }
  const balance = usage?.availableBalance ?? usage?.balance;
  if (Number.isFinite(balance) && balance <= 0) return '按量余额不足，请前往 SCA 主站充值后再试。';
  if (Number.isFinite(usage?.remaining) && usage.remaining <= 0) return '当前额度已用完，请在 SCA 主站查看用量和重置时间，或切换可用模型。';
  return '';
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

// Desktop main conversations always run Pi on this machine. The account's defaultHostId only targets
// web/phone clients, so it never changes where desktop sends, history or the sidebar come from.
export function desktopRouting(snapshot = {}) {
  const {status = 'unknown', selfHostId = null} = snapshot;
  const self = normalizeHosts(snapshot).hosts.find(item => item.id === selfHostId);
  const local = (tone, text) => ({state: 'local', canSend: true, tone, text: '本机运行 Pi · ' + text});
  if (status === 'ok') return self?.online ? local('ok', '已接入云端，网页和手机可远程连接') : local('muted', '等待云端确认远程接入');
  if (status === 'signed_out') return local('muted', '未登录 SCA，不提供远程接入');
  if (status === 'unsupported') return local('muted', '云端服务暂不支持远程接入');
  if (status === 'offline') return local('muted', '云端暂时不可达，恢复后同步');
  return local('muted', '正在连接云端…');
}

// Picks the conversation model from the backend catalog. Free plans default to the free model instead of
// auto; paid plans keep auto and any explicit available choice. A legacy auto-only catalog stays on auto.
export function defaultModelId(models = [], current = '', planKey = '') {
  const ids = models.map(item => typeof item === 'string' ? {id: item} : item)
    .filter(item => typeof item?.id === 'string' && item.available !== false).map(item => item.id);
  const free = planKey === 'free';
  if (ids.includes(current) && !(free && current === 'auto' && ids.includes('free'))) return current;
  if ((free || !ids.includes('auto')) && ids.includes('free')) return 'free';
  return ids.includes('auto') ? 'auto' : ids[0] ?? 'auto';
}
