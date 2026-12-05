const toolNames = new Map(Object.entries({
  browser_capabilities: '查看浏览器能力',
  browser_open_link: '等待确认打开网页',
  browser_open_briefing: '等待确认打开资料工作区',
  browser_search_web: '等待确认在浏览器中搜索',
  bash: '运行命令',
  read: '读取文件',
  edit: '修改文件',
  write: '写入文件',
  grep: '搜索内容',
  find: '查找文件',
  ls: '查看目录',
  create_app: '创建应用',
  edit_app: '修改应用',
  delete_app: '删除应用',
  papyrus_list: '查看 Papyrus 文档',
  papyrus_read: '读取 Papyrus 草稿',
  papyrus_create: '新建 Papyrus 草稿',
  papyrus_propose: '提交 Papyrus 建议',
  papyrus_export: '导出 Papyrus 文档',
  preview_app: '打开应用',
  list_apps: '查看应用',
  list_tasks: '查看任务',
  rerun_task: '重试任务',
  get_task_status: '查看任务状态',
  ming_create_app: '创建应用',
  ming_edit_app: '修改应用',
  ming_open_app: '打开应用',
  ming_list_apps: '查看应用',
  ming_remember: '保存记忆',
  ming_task_add: '创建任务',
  ming_task_list: '查看任务',
}));

export function shortToolName(name) {
  return toolNames.get(name) ?? (name || '执行操作');
}

export class Conversation {
  constructor(sessionId) {
    this.sessionId = sessionId;
    this.items = [];
    this.artifacts = [];
    this.activeRunId = null;
    this.lastEnd = null;
    this.events = new Map();
    this.calls = new Map();
    this.artifactRuns = new Map();
    this.artifactNames = new Map();
    this.endedRuns = new Set();
    this.runStatuses = new Map();
    this.lastSeq = -1;
  }

  restore(snapshot) {
    for (const event of snapshot.events ?? []) {
      if (event.sessionId === this.sessionId) this.events.set(event.seq, event);
    }
    this.rebuild();
    for (const id of snapshot.queuedRunIds ?? []) {
      if (!this.runStatuses.has(id) && !this.endedRuns.has(id)) this.runStatuses.set(id, 'queued');
    }
    const active = this.activeRunId ?? snapshot.activeRunId;
    this.activeRunId = active && !this.endedRuns.has(active) && this.runStatuses.get(active) !== 'queued' ? active : null;
  }

  apply(event) {
    if (event.sessionId !== this.sessionId || this.events.has(event.seq)) return false;
    this.events.set(event.seq, event);
    if (event.seq < this.lastSeq) this.rebuild();
    else this.reduce(event);
    return true;
  }

  rebuild() {
    this.items = [];
    this.artifacts = [];
    this.calls.clear();
    this.artifactRuns.clear();
    this.artifactNames.clear();
    this.endedRuns.clear();
    this.runStatuses.clear();
    this.activeRunId = null;
    this.lastEnd = null;
    this.lastSeq = -1;
    for (const event of [...this.events.values()].sort((left, right) => left.seq - right.seq)) this.reduce(event);
  }

  reduce(event) {
    this.lastSeq = event.seq;
    const previousStatus = this.runStatuses.get(event.runId);
    const queueTask = event.kind === 'task' && ['queue', 'goal'].includes(event.taskGroup);
    if (event.kind === 'end') {
      this.endedRuns.add(event.runId);
      if (this.activeRunId === event.runId) this.activeRunId = null;
      this.runStatuses.set(event.runId, previousStatus === 'queued' && event.status === 'completed' ? 'unknown' : event.status);
      if (previousStatus !== 'queued') this.lastEnd = event;
    } else if (!this.endedRuns.has(event.runId) && event.kind !== 'note') {
      if (event.status === 'queued' && (event.kind === 'user' || queueTask)) {
        this.runStatuses.set(event.runId, 'queued');
      } else if ((queueTask && event.status === 'running') ||
          (event.kind !== 'task' && previousStatus !== 'queued')) {
        this.runStatuses.set(event.runId, 'running');
        this.activeRunId = event.runId;
      }
    }

    const previous = this.items.at(-1);
    if (event.kind === 'text' && previous?.kind === 'text' && previous.runId === event.runId) {
      previous.text += event.text ?? '';
      return;
    }

    if (event.kind === 'artifact' && event.appId) {
      const key = JSON.stringify([event.runId, event.appId]);
      const name = event.text || event.title || this.artifactNames.get(event.appId)
        || event.appId.replace(/-[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i, '');
      const previous = this.artifactRuns.get(key);
      this.artifactNames.set(event.appId, name);
      if (previous) {
        previous.text = name;
        return;
      }
      const item = { ...event, text: name };
      this.artifactRuns.set(key, item);
      this.items.push(item);
      this.artifacts.push(item);
      return;
    }

    const activityId = event.kind === 'task' ? event.taskId : event.toolCallId;
    const callKey = activityId && JSON.stringify([event.runId, event.kind, activityId]);
    const call = callKey && this.calls.get(callKey);
    if (call) {
      for (const name of ['title', 'purposeSummary', 'toolName', 'text', 'status', 'detail']) {
        if (event[name] != null) call[name] = event[name];
      }
      return;
    }

    const item = { ...event };
    if (item.kind === 'text') item.text ??= '';
    if (callKey) this.calls.set(callKey, item);
    this.items.push(item);
  }

  displayStatus(item) {
    if (item.kind === 'user' && item.status === 'queued') return this.runStatuses.get(item.runId) ?? 'queued';
    if (item.status === 'running' || item.status === 'waiting') {
      return this.activeRunId === item.runId ? item.status : 'unknown';
    }
    return item.status ?? 'unknown';
  }
}
