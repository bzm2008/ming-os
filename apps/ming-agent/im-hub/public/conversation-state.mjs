export function conversationRows(records, pending = []) {
  const rows = [];
  const runs = new Map();
  const userIds = new Set(records.filter(item => item.sender?.kind === 'user').map(item => item.client_msg_id).filter(Boolean));
  for (const item of records) {
    const event = item.body?.event;
    if (item.kind !== 'runtime' && !event) {
      if (typeof item.body?.text === 'string') rows.push({id: item.msg_id || item.seq, role: item.sender?.kind === 'user' ? 'user' : 'assistant',
        text: item.body.text, at: item.created_at, ...(item.body.attachments && {attachments: item.body.attachments})});
      continue;
    }
    if (!event) continue;
    if (event.kind === 'user') {
      if (!event.clientMsgId && !event.client_msg_id || !userIds.has(event.clientMsgId || event.client_msg_id)) {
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
    let row = runs.get(event.runId);
    if (!row) {
      row = {id: `run:${event.runId}`, role: 'assistant', text: '', at: item.created_at, runId: event.runId,
        messageId: event.messageId};
      runs.set(event.runId, row);
      rows.push(row);
    }
    if (event.kind === 'text') {
      row.text += event.text || '';
      row.messageId ||= event.messageId;
    } else if (event.attachment?.id) {
      row.attachments ||= [];
      if (!row.attachments.some(file => file.id === event.attachment.id)) row.attachments.push(event.attachment);
    }
  }
  for (const item of pending) {
    if (!userIds.has(item.client_msg_id)) rows.push({id: item.client_msg_id, role: 'user', text: item.body, pending: true, at: item.created_at,
      ...(item.attachments && {attachments: item.attachments})});
  }
  return rows;
}

export function executionSteps(records) {
  const steps = new Map();
  for (const item of records) {
    const event = item.body?.event;
    if (!event || !['tool', 'approval', 'artifact', 'task', 'end'].includes(event.kind)) continue;
    const key = [event.runId, event.kind, event.toolCallId || event.taskId || event.appId || ''].join(':');
    const previous = steps.get(key);
    steps.delete(key);
    steps.set(key, {...previous, ...event, at: item.created_at, key});
  }
  return [...steps.values()];
}

export function activeRun(records) {
  const runs = new Map();
  const finished = new Set();
  for (const item of records) {
    const event = item.body?.event;
    if (!event?.runId) continue;
    if (event.kind === 'end') {
      finished.add(event.runId);
      runs.delete(event.runId);
    } else if (!finished.has(event.runId) && !runs.has(event.runId)) runs.set(event.runId, event);
  }
  return [...runs.keys()].at(-1) || null;
}
