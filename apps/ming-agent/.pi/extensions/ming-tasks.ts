import type { ExtensionAPI } from '@earendil-works/pi-coding-agent';
import { objectSchema, TaskStore, taskStatuses, toolResult } from '../../lib/tasks.mjs';

export default function (pi: ExtensionAPI) {
  let store: TaskStore;
  let active: { runId: string; jobId: string } | undefined;
  let prompt = '';
  let toolFailed = false;
  let agentFailed = false;
  let queued: { jobId: string; prompt: string } | undefined;
  let replay: typeof queued;
  const calls = new Map<string, { id: number; topic?: string; retryOf?: number }>();
  const failedSearches = new Map<string, number>();
  const db = () => store ??= new TaskStore();
  const sessionId = process.env.MING_AGENT_DESKTOP_SESSION;
  const desktopRunId = process.env.MING_AGENT_DESKTOP_RUN;
  const desktopSource = process.env.MING_AGENT_DESKTOP_SOURCE ? JSON.parse(process.env.MING_AGENT_DESKTOP_SOURCE) : null;

  pi.on('before_agent_start', (event) => { prompt = event.messageType === 'user' ? event.prompt : ''; });
  pi.on('agent_start', () => {
    if (active) return;
    const trigger = ['schedule', 'event', 'resume'].includes(desktopSource?.type) ? desktopSource.type : 'pi';
    const reason = desktopSource ? [desktopSource.id && `goal=${desktopSource.id}`, desktopSource.reason].filter(Boolean).join(' ') : '';
    active = db().begin(prompt || 'Pi agent turn', replay ? 'rerun' : trigger, replay?.jobId,
      replay ? `Rerun requested for job_id ${replay.jobId}` : reason || null,
      { sessionId, ...(replay ? { parentRunId: desktopRunId } : { runId: desktopRunId }) });
    toolFailed = false;
    agentFailed = false;
  });

  pi.on('tool_call', (event) => {
    if (!active) throw new Error('Cannot start tool without an active task audit.');
    const id = db().record(active.runId, event.toolName, event.input);
    const topic = event.toolName === 'search_web' && typeof event.input.topic === 'string'
      ? event.input.topic : undefined;
    calls.set(event.toolCallId, {id, topic, retryOf: topic ? failedSearches.get(topic) : undefined});
  });

  pi.on('tool_result', (event) => {
    const activity = calls.get(event.toolCallId);
    if (activity === undefined) return;
    db().result(activity.id, { content: event.content, details: event.details, isError: event.isError });
    const {topic, retryOf} = activity;
    if (!topic) {
      toolFailed ||= Boolean(event.isError);
    } else if (event.isError) {
      failedSearches.set(topic, activity.id);
    } else if (retryOf !== undefined && failedSearches.get(topic) === retryOf) {
      // A parallel search started before the failure cannot count as a retry.
      const details = event.details as {results?: unknown[]; answer?: string} | undefined;
      if (details?.results?.length || details?.answer?.trim()) failedSearches.delete(topic);
    }
    calls.delete(event.toolCallId);
  });

  pi.on('agent_end', (event) => {
    const lastReply = event.messages.findLast((message) => message.role === 'assistant');
    agentFailed = lastReply?.stopReason === 'error' || lastReply?.stopReason === 'aborted';
  });

  pi.on('agent_settled', (event) => {
    const failed = toolFailed || failedSearches.size > 0 || agentFailed || calls.size > 0;
    if (active) db().finish(active.runId, failed || event.aborted);
    if (sessionId && failed) pi.events.emit('ming:run-failed', null);
    active = undefined;
    calls.clear();
    failedSearches.clear();
    prompt = '';
    replay = event.aborted ? undefined : queued;
    queued = undefined;
    if (replay) pi.sendUserMessage(replay.prompt);
  });

  pi.on('session_shutdown', () => {
    if (active) db().finish(active.runId, true);
    store?.close();
  });

  pi.registerTool({
    name: 'list_tasks', label: '正在查询任务列表...', description: 'List up to 100 recent Ming tasks and their latest run triggers.',
    parameters: objectSchema({ filter: { type: 'string', enum: taskStatuses } }, []),
    async execute(_id, { filter }) { return toolResult(db().list(filter, sessionId)); },
  });

  pi.registerTool({
    name: 'get_task_status', label: '正在读取任务状态...', description: 'Get task status, recent runs and their activity triggers.',
    parameters: objectSchema({ job_id: { type: 'string' } }),
    async execute(_id, { job_id: jobId }) {
      const task = db().status(jobId, sessionId);
      if (!task) throw new Error('Task not found.');
      return toolResult(task);
    },
  });

  pi.registerTool({
    name: 'rerun_task', label: '正在排队重新执行任务...', description: 'Run a previous Pi task prompt again after this turn.',
    parameters: objectSchema({ job_id: { type: 'string' } }),
    async execute(_id, { job_id: jobId }) {
      if (queued || replay) throw new Error('A rerun is already queued or active.');
      const task = db().status(jobId, sessionId);
      if (!task || !task.runs.some((run) => run.source === 'pi') || task.status === 'running') {
        throw new Error('Select a finished Pi task.');
      }
      queued = { jobId, prompt: task.prompt };
      return toolResult({ job_id: jobId, queued: true });
    },
  });
}
