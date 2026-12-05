// 渲染层的远程主对话状态：只接收 main 进程裁剪后的记录，不接触票据或 Hub 地址。

// 将记录投影为左右气泡。云端 user 消息与运行主机回放的 runtime user 事件共用 clientMsgId，只显示一次；
// 同一 runId 的连续 text 事件合并为一条回复。
export function remoteRows(records = [], pending = []) {
  const rows = [];
  const runs = new Map();
  const approvals = new Map();
  const userIds = new Set(records.filter(item => item.sender === 'user' && !item.event).map(item => item.clientMsgId).filter(Boolean));
  const shownUsers = new Set();
  for (const item of records) {
    const event = item.event;
    if (!event) {
      if (typeof item.text !== 'string') continue;
      if (item.sender === 'user' && item.clientMsgId) shownUsers.add(item.clientMsgId);
      rows.push({id: 'm' + item.seq, role: item.sender === 'user' ? 'user' : 'assistant', text: item.text, at: item.at});
      continue;
    }
    if (event.kind === 'user') {
      const clientId = event.clientMsgId || item.clientMsgId;
      if (clientId && (userIds.has(clientId) || shownUsers.has(clientId))) continue;
      if (clientId) shownUsers.add(clientId);
      rows.push({id: 'u' + item.seq, role: 'user', text: event.text || '', at: item.at});
      continue;
    }
    if (event.kind === 'note') {
      rows.push({id: 'n' + item.seq, role: 'assistant', text: event.text || '', at: item.at});
      continue;
    }
    if (event.kind === 'goal-proposal') {
      rows.push({id: 'goal:' + event.goalId, role: 'assistant', text: '我整理了一个长期目标提案。', at: item.at,
        goalProposal: {id: event.goalId, title: event.title, condition: event.condition, repeat: event.repeat,
          steps: event.steps || [], status: event.status}});
      continue;
    }
    if (event.kind === 'approval') {
      const key = [event.runId || '', event.toolCallId || event.taskId || item.seq].join(':');
      let row = approvals.get(key);
      if (!row) {
        row = {id: 'a' + item.seq, role: 'system', text: '', at: item.at};
        approvals.set(key, row);
        rows.push(row);
      }
      row.at = item.at ?? row.at;
      const label = event.toolName || event.title || '这项操作';
      const status = String(event.status || '').toLowerCase();
      row.text = status === 'waiting' || status === 'approval' || status === 'needs_approval' || status === 'awaiting_approval'
        ? '运行主机正在等待系统授权。桌面端无法代为审批，请在运行主机的系统弹窗中确认。'
        : ['allowed', 'approved', 'accepted'].includes(status) ? `已允许：${label}`
        : ['denied', 'rejected', 'refused'].includes(status) ? `已拒绝：${label}`
        : ['timeout', 'timed_out', 'expired'].includes(status) ? `授权已超时：${label}`
        : ['failed', 'error'].includes(status) ? `授权失败：${label}`
        : ['stopped', 'cancelled', 'canceled'].includes(status) ? `授权已停止：${label}`
        : `授权状态：${label}`;
      continue;
    }
    if (event.kind !== 'text' || !event.runId) continue;
    let row = runs.get(event.runId);
    if (!row) {
      row = {id: 'r:' + event.runId, role: 'assistant', text: '', at: item.at, runId: event.runId};
      runs.set(event.runId, row);
      rows.push(row);
    }
    row.text += event.text || '';
  }
  for (const item of pending) {
    if (!userIds.has(item.clientMsgId) && !shownUsers.has(item.clientMsgId)) {
      rows.push({id: 'p:' + item.clientMsgId, role: 'user', text: item.text, pending: true});
    }
  }
  return rows.filter(row => row.role !== 'assistant' || row.text);
}

export function remoteActiveRun(records = []) {
  const open = new Map();
  const ended = new Set();
  for (const item of records) {
    const event = item.event;
    if (!event?.runId) continue;
    if (event.kind === 'end') { ended.add(event.runId); open.delete(event.runId); }
    else if (!ended.has(event.runId) && !(event.kind === 'user' && event.status === 'queued')) open.set(event.runId, true);
  }
  return [...open.keys()].at(-1) ?? null;
}

// 合并 main 推送的快照：旧 generation 的异步回包直接丢弃，新 generation 先清空再合并。
export class RemoteMainState {
  constructor() { this.clear(); }

  clear() {
    this.generation = -1;
    this.records = [];
    this.seqs = new Set();
    this.pending = [];
    this.state = 'idle';
    this.message = '';
    this.hostOnline = false;
  }

  apply(value) {
    if (!value || !Number.isSafeInteger(value.generation) || value.generation < this.generation) return false;
    if (value.generation > this.generation || value.reset || value.closed) {
      this.records = [];
      this.seqs = new Set();
      this.pending = [];
    }
    this.generation = value.generation;
    for (const record of Array.isArray(value.records) ? value.records : []) {
      if (!Number.isSafeInteger(record?.seq) || this.seqs.has(record.seq)) continue;
      this.seqs.add(record.seq);
      this.records.push(record);
    }
    this.records.sort((left, right) => left.seq - right.seq);
    if (Array.isArray(value.pending)) this.pending = value.pending;
    if (typeof value.state === 'string') this.state = value.state;
    if (typeof value.message === 'string') this.message = value.message;
    if (typeof value.hostOnline === 'boolean') this.hostOnline = value.hostOnline;
    return true;
  }

  rows() { return remoteRows(this.records, this.pending); }
  activeRun() { return remoteActiveRun(this.records); }
  canSend() { return this.state === 'ready'; }
}
