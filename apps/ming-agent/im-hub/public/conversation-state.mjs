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
    steps: new Map(), recentSteps: [], running: new Set(), finished: new Set()};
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
      } else if (!finished.has(event.runId)) running.add(event.runId);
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
  view.active = [...running].at(-1) || null;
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
    return {...messageWindow(current, pending, limit), active: current.active ?? null, steps: current.recentSteps};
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
