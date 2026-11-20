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
  const calls = new Map<string, number>();
  const db = () => store ??= new TaskStore();

  pi.on('before_agent_start', (event) => { prompt = event.messageType === 'user' ? event.prompt : ''; });
  pi.on('agent_start', () => {
    if (active) return;
    active = db().begin(prompt || 'Pi agent turn', replay ? 'rerun' : 'pi', replay?.jobId,
      replay ? `Rerun requested for job_id ${replay.jobId}` : null);
    toolFailed = false;
    agentFailed = false;
  });

  pi.on('tool_call', (event) => {
    if (!active) throw new Error('Cannot start tool without an active task audit.');
    calls.set(event.toolCallId, db().record(active.runId, event.toolName, event.input));
  });

  pi.on('tool_result', (event) => {
    const activity = calls.get(event.toolCallId);
    if (activity === undefined) return;
    db().result(activity, { content: event.content, details: event.details, isError: event.isError });
    toolFailed ||= Boolean(event.isError);
    calls.delete(event.toolCallId);
  });

  pi.on('agent_end', (event) => {
    const lastReply = event.messages.findLast((message) => message.role === 'assistant');
    agentFailed = lastReply?.stopReason === 'error' || lastReply?.stopReason === 'aborted';
  });

  pi.on('agent_settled', (event) => {
    if (active) db().finish(active.runId, toolFailed || agentFailed || event.aborted || calls.size > 0);
    active = undefined;
    calls.clear();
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
    name: 'list_tasks', label: 'List tasks', description: 'List up to 100 recent Ming tasks and their latest run triggers.',
    parameters: objectSchema({ filter: { type: 'string', enum: taskStatuses } }, []),
    async execute(_id, { filter }) { return toolResult(db().list(filter)); },
  });

  pi.registerTool({
    name: 'get_task_status', label: 'Task status', description: 'Get task status, recent runs and their activity triggers.',
    parameters: objectSchema({ job_id: { type: 'string' } }),
    async execute(_id, { job_id: jobId }) {
      const task = db().status(jobId);
      if (!task) throw new Error('Task not found.');
      return toolResult(task);
    },
  });

  pi.registerTool({
    name: 'rerun_task', label: 'Rerun task', description: 'Run a previous Pi task prompt again after this turn.',
    parameters: objectSchema({ job_id: { type: 'string' } }),
    async execute(_id, { job_id: jobId }) {
      if (queued || replay) throw new Error('A rerun is already queued or active.');
      const task = db().status(jobId);
      if (!task || !task.runs.some((run) => run.source === 'pi') || task.status === 'running') {
        throw new Error('Select a finished Pi task.');
      }
      queued = { jobId, prompt: task.prompt };
      return toolResult({ job_id: jobId, queued: true });
    },
  });
}
