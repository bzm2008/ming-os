// New events normally arrive in order. A replay may overlap the live socket.
export function insertRecord(records, item, sessionId) {
  if (item.session_id && item.session_id !== sessionId) return false;
  const seq = Number(item.seq);
  if (!Number.isSafeInteger(seq) || seq < 1) return false;
  if (!records.length || Number(records.at(-1).seq) < seq) {
    records.push(item);
    return true;
  }
  let start = 0;
  let end = records.length;
  while (start < end) {
    const middle = Math.floor((start + end) / 2);
    const current = Number(records[middle].seq);
    if (current === seq) return false;
    if (current < seq) start = middle + 1;
    else end = middle;
  }
  records.splice(start, 0, item);
  return true;
}

// Only the open chat needs a projection. History may arrive after live events.
// Keep the raw records authoritative and rebuild if the projected prefix moved.
function newView(records) {
  return {records, count: 0, rows: [], runs: new Map(), userIds: new Set(), echoed: new Set(),
    steps: new Map(), recentSteps: [], running: new Map(), finished: new Set()};
}

function extendView(view) {
  const {records, rows, runs, userIds, echoed, steps, running, finished} = view;
  let stepsChanged = false;
  for (let i = view.count; i < records.length; i++) {
    const item = records[i];
    if (item.sender?.kind !== 'user' || !item.client_msg_id) continue;
    if (echoed.has(item.client_msg_id)) return extendView(newView(records));
    userIds.add(item.client_msg_id);
  }
  for (let i = view.count; i < records.length; i++) {
    const item = records[i];
    const event = item.body?.event;
    if (event?.runId) {
      if (event.kind === 'end') {
        finished.add(event.runId);
        running.delete(event.runId);
      } else if (!finished.has(event.runId) && event.status !== 'queued' && event.kind !== 'note') {
        running.set(event.runId, event.kind);
      }
    }
    if (event && ['tool', 'approval', 'artifact', 'task', 'end'].includes(event.kind)) {
      const key = [event.runId, event.kind, event.toolCallId || event.taskId || event.appId || ''].join(':');
      const previous = steps.get(key);
      steps.delete(key);
      steps.set(key, {...previous, ...event, at: item.created_at, key});
      stepsChanged = true;
    }
    if (item.kind !== 'runtime' && !event) {
      if (typeof item.body?.text === 'string') rows.push({id: item.msg_id || item.seq, role: item.sender?.kind === 'user' ? 'user' : 'assistant',
        text: item.body.text, at: item.created_at, ...(item.body.attachments && {attachments: item.body.attachments})});
      continue;
    }
    if (!event) continue;
    if (event.kind === 'user') {
      const clientId = event.clientMsgId || event.client_msg_id;
      if (!clientId || !userIds.has(clientId)) {
        if (clientId) echoed.add(clientId);
        rows.push({id: `user:${event.sessionId}:${event.seq}`, role: 'user', text: event.text || '', at: item.created_at,
          ...(event.attachments && {attachments: event.attachments})});
      }
      continue;
    }
    if (event.kind === 'note') {
      rows.push({id: `note:${event.sessionId}:${event.seq}`, role: 'assistant', text: event.text || '', at: item.created_at,
        messageId: event.messageId});
      continue;
    }
    if (event.kind === 'goal-proposal') {
      rows.push({id: `goal:${event.goalId}`, role: 'assistant', text: '我整理了一个长期目标提案。', at: item.created_at,
        goalProposal: {id: event.goalId, title: event.title, condition: event.condition, repeat: event.repeat,
          steps: event.steps || [], status: event.status}});
      continue;
    }
    if (event.kind !== 'text' && event.kind !== 'file') continue;
    let index = runs.get(event.runId);
    if (index === undefined) {
      index = rows.length;
      runs.set(event.runId, index);
      rows.push({id: `run:${event.runId}`, role: 'assistant', text: '', at: item.created_at,
        runId: event.runId, messageId: event.messageId});
    }
    // The renderer compares against the previous frame's row, including its attachments.
    const row = rows[index];
    if (event.kind === 'text') {
      rows[index] = {...row, text: row.text + (event.text || ''), messageId: row.messageId || event.messageId};
    } else if (event.attachment?.id && !row.attachments?.some(file => file.id === event.attachment.id)) {
      rows[index] = {...row, attachments: [...(row.attachments || []), event.attachment]};
    }
  }
  if (stepsChanged) view.recentSteps = [...steps.values()].slice(-40).reverse();
  view.count = records.length;
  view.last = records.at(-1);
  view.active = [...running.keys()].at(-1) || null;
  return view;
}

function messageWindow(view, pending, limit) {
  const {userIds} = view;
  const rows = view.rows.slice(-limit);
  const hasEarlier = view.rows.length > limit;
  for (const item of pending) {
    if (!userIds.has(item.client_msg_id)) rows.push({id: item.client_msg_id, role: 'user', text: item.body, pending: true, at: item.created_at,
      ...(item.attachments && {attachments: item.attachments})});
  }
  return {rows: rows.length > limit ? rows.slice(-limit) : rows, hasEarlier: hasEarlier || rows.length > limit};
}

export function createConversationView() {
  let current;
  return (records, pending = [], limit = 120) => {
    if (current?.records !== records || current.count > records.length ||
        (current.count && records[current.count - 1] !== current.last)) current = newView(records);
    if (current.count < records.length) current = extendView(current);
    return {...messageWindow(current, pending, limit), active: current.active ?? null,
      ...(current.active && {progress: current.running.get(current.active)}),
      ...(current.last?.sender?.kind === 'user' && current.last.client_msg_id && !current.last.body?.event &&
        !current.echoed.has(current.last.client_msg_id) && {awaitingHost: true}),
      steps: current.recentSteps};
  };
}

export function conversationRows(records, pending = []) {
  return messageWindow(extendView(newView(records)), pending, Infinity).rows;
}

export function executionSteps(records) {
  return [...extendView(newView(records)).steps.values()];
}

export function activeRun(records) {
  return extendView(newView(records)).active;
}

export function conversationPet({active, steps, progress, awaitingHost}, receipt) {
  if (!active) {
    if (awaitingHost) return ['acknowledged', '已发送，等待主机接收', '消息已保留在当前会话'];
    if (steps[0]?.status === 'queued') return ['waiting', '已排队，等待主机处理', '主机已接收'];
    const end = steps.find(step => step.kind === 'end');
    if (end?.status === 'completed') return ['completed', '本轮已完成', '可以继续对话', end];
    if (end?.status === 'failed') return ['failed', '本轮处理失败', '可以查看活动记录', end];
    if (end) return ['idle', '已停止', '已保留收到的内容', end];
    return ['idle', '可以开始', '消息和任务状态会显示在这里'];
  }
  const current = steps.filter(step => step.runId === active);
  const waiting = current.find(step => step.kind === 'approval' && step.status === 'waiting');
  if (waiting) return ['waiting', '等待你确认', '请在桌面主机上确认', waiting];
  const tool = current.find(step => step.kind === 'tool' && step.status === 'running');
  if (tool) {
    const names = {search_web: '联网搜索', computer_use: '操作电脑', delegate_task: '委派子代理',
      propose_goal: '整理目标提案', create_app: '创建小程序', edit_app: '修改小程序', read: '读取文件',
      create_pdf: '制作 PDF', create_docx: '编写文档', create_pptx: '制作演示文稿', create_xlsx: '制作表格'};
    return ['working', '正在' + (names[tool.toolName] || '执行工具'), tool.title || tool.toolName || '执行中', tool];
  }
  if (progress === 'text') return ['working', '正在回复', '主机正在发送回复'];
  if (current[0]?.toolName === 'propose_goal' && current[0].goalId) {
    return ['thinking', '目标提案已保存，正在整理说明', '待你确认后生效', current[0]];
  }
  if (current[0]?.kind === 'task' && current[0].status === 'running') {
    return current[0].taskGroup === 'queue' ? ['thinking', '正在思考', '运行主机已接收']
      : ['working', '正在执行任务', current[0].title || '执行中', current[0]];
  }
  if (current.length) return ['thinking', '正在整理结果', '本轮仍在进行'];
  if (['start', 'user'].includes(progress) && receipt?.runId === active) {
    return ['acknowledged', receipt.hasFiles ? '收到，我先读一下附件' : '收到，我先看看你的问题', '运行主机已接收'];
  }
  return ['thinking', '正在思考', '运行主机已接收'];
}
