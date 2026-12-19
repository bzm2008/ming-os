import assert from 'node:assert/strict';
import { chmod, mkdir, mkdtemp, readFile, rm, stat, symlink, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { DatabaseSync } from 'node:sqlite';
import { spawn } from 'node:child_process';
import { once } from 'node:events';
import { fileURLToPath } from 'node:url';
import { createServer } from 'node:http';
import test from 'node:test';
import {officeAvailable, officeTools} from '../apps/ming-agent/lib/office-export.mjs';
import {installedPapyrusTools} from '../apps/ming-agent/lib/papyrus.mjs';

const controllerUrl = new URL('../apps/ming-agent/lib/desktop-controller.mjs', import.meta.url);

test('桌面会话在进程间恢复模型上下文和事件序号，并保留任务关联', async () => {
  await stat(controllerUrl).catch(() => assert.fail('Desktop controller entry point is missing'));
  const { DesktopController } = await import(controllerUrl);
  const state = await mkdtemp(join(tmpdir(), 'ming-desktop-test-'));
  const runtime = await mkdtemp('/tmp/ming-desktop-test-');
  const previousState = process.env.MING_AGENT_STATE_DIR;
  const previousRuntime = process.env.XDG_RUNTIME_DIR;
  process.env.MING_AGENT_STATE_DIR = state;
  process.env.XDG_RUNTIME_DIR = runtime;
  const path = join(runtime, 'ming-ai', 'sca.sock');
  const errors = [];
  let rerunJob;
  let replayRequested = false;
  const delegated = new Set();
  let childCancels = 0;
  let stopChildWasStarted = false;
  let contextUserId;
  let reacted = false;
  let expectedModel = 'auto';
  const server = createServer(async (request, response) => {
    try {
      assert.equal(request.url, '/v1/chat/completions');
      assert.equal(request.headers.authorization, undefined);
      const chunks = [];
      for await (const chunk of request) chunks.push(chunk);
      const {model, messages, tools, reasoning_effort} = JSON.parse(Buffer.concat(chunks));
      if (expectedModel === 'fixture-model') assert.equal(reasoning_effort, 'medium');
      assert.equal(model, expectedModel);
      const toolNames = tools.map(({function: tool}) => tool.name).sort();
      const child = !toolNames.includes('create_app');
      const system = messages.find(({role}) => role === 'system').content;
      assert.match(system, child ? /只读子任务代理/ : /我无法执行命令。/);
      if (!child) assert.deepEqual(toolNames, [
        'create_app', 'delete_app', 'delegate_task', 'edit_app', 'get_task_status', 'list_apps', 'list_tasks', 'preview_app', 'propose_goal', 'read',
        ...(officeAvailable() ? Object.values(officeTools) : []), ...installedPapyrusTools(),
        ...(tools.some(({function: tool}) => tool.name === 'react_to_message') ? ['react_to_message'] : []), 'rerun_task', 'search_web',
      ].sort());
      const user = messages.filter(({role}) => role === 'user').map(({content}) =>
        typeof content === 'string' ? content : content.filter(({type}) => type === 'text').map(({text}) => text).join(''));
      const last = user.at(-1);
      if (last === 'after cancellation') {
        assert.ok(user.includes('first desktop input'));
        assert.ok(!user.includes('stop after first chunk'));
      }
      if (last === 'context demonstration') {
        assert.ok(system.includes('PRIVATE-SIDE-CONTEXT'));
        assert.ok(system.includes(contextUserId));
        assert.ok(!user.some((entry) => entry.includes('PRIVATE-SIDE-CONTEXT')));
      } else assert.ok(!system.includes('PRIVATE-SIDE-CONTEXT'));
      if (child) {
        assert.equal(user.length, 1);
        assert.ok(['isolated child prompt', 'isolated stop child'].includes(last));
        assert.deepEqual(toolNames, ['delegate_task', 'read']);
      }
      const requestReaction = last === 'context demonstration' && !reacted;
      if (requestReaction) reacted = true;
      const readResult = messages.find(({role}) => role === 'tool');
      const childReads = child && last !== 'isolated stop child' && !readResult;
      if (child && readResult) assert.match(JSON.stringify(readResult), /scope-fixture-contents/);
      const stop = last === 'stop after first chunk';
      const replay = last === 'first desktop input' && replayRequested;
      const requestRerun = last === 'rerun first task' && !replayRequested;
      if (requestRerun) replayRequested = true;
      const parentDelegates = ['delegate once', 'delegate and stop'].includes(last);
      const requestChild = parentDelegates && !delegated.has(last);
      if (requestChild) delegated.add(last);
      const slowChild = child && last === 'isolated stop child';
      if (slowChild) { stopChildWasStarted = true; response.once('close', () => { childCancels++; }); }
      const answer = child ? 'PRIVATE-CHILD-RESULT' : parentDelegates ? 'PARENT-USED-RESULT' :
        replay ? 'REPLAYED' : user.length === 1 ? 'FIRST' : 'RESTORED';
      if (user.length > 1) assert.ok(JSON.stringify(messages).includes('FIRST'));
      const chunk = (delta, finish_reason = null) => 'data: ' + JSON.stringify({id: 'fixture', object: 'chat.completion.chunk', model,
        choices: [{index: 0, delta, finish_reason}]}) + '\n\n';
      response.writeHead(200, {'content-type': 'text/event-stream'});
      if (requestReaction || childReads) {
        const name = requestReaction ? 'react_to_message' : 'read';
        const args = requestReaction ? {messageId: contextUserId, emoji: '👍'} : {path: 'fixture.txt'};
        response.write(chunk({role: 'assistant', tool_calls: [{index: 0, id: 'scope-fixture-call', type: 'function',
          function: {name, arguments: JSON.stringify(args)}}]}));
      } else if (requestChild) {
        response.write(chunk({role: 'assistant', tool_calls: [{index: 0, id: 'delegate-fixture-call', type: 'function',
          function: {name: 'delegate_task', arguments: JSON.stringify({title: 'Check sources',
            prompt: last === 'delegate once' ? 'isolated child prompt' : 'isolated stop child'})}}]}));
      } else if (requestRerun) {
        response.write(chunk({role: 'assistant', tool_calls: [{index: 0, id: 'rerun-fixture-call', type: 'function',
          function: {name: 'rerun_task', arguments: JSON.stringify({job_id: rerunJob})}}]}));
      } else {
        if (parentDelegates) {
          const content = messages.findLast(message => message.role === 'tool').content;
          const handoff = JSON.parse(typeof content === 'string' ? content : content.map(item => item.text).join(''));
          assert.equal(handoff.result, 'PRIVATE-CHILD-RESULT');
          assert.deepEqual(handoff.evidence, [{tool: 'read', status: 'completed', path: 'fixture.txt'}]);
        }
        response.write(chunk({role: 'assistant', content: stop ? 'PARTIAL' : answer}));
      }
      if (!stop && !slowChild) response.end(chunk({}, requestRerun || requestChild || requestReaction || childReads ? 'tool_calls' : 'stop') + 'data: [DONE]\n\n');
    } catch (error) {
      errors.push(error);
      response.destroy();
    }
  });
  let controller;
  try {
    await mkdir(join(runtime, 'ming-ai'), {mode: 0o700});
    server.listen(path);
    await once(server, 'listening');
    await chmod(path, 0o600);
    controller = new DesktopController();
    const { id } = controller.createSession();
    const legacy = new DatabaseSync(join(state, 'desktop', 'events.sqlite3'));
    legacy.prepare('INSERT INTO session_models(session_id,model_id) VALUES(?,?)').run(id, 'free');
    legacy.close();
    assert.equal(controller.getModelPolicy(id).main.model, 'auto');
    const first = await sendAndSettle(controller, id, 'first desktop input');
    assert.deepEqual(first.map(({kind}) => kind), ['user', 'text', 'end']);
    assert.equal(first[1].text, 'FIRST');
    assert.equal(controller.getSessionModel(id), 'auto');
    controller.setModelPolicy(id, {main: {model: 'fixture-model', effort: 'medium'}, child: {effort: 'low'}});
    expectedModel = 'fixture-model';
    await controller.close();

    controller = new DesktopController();
    assert.equal(controller.getSessionModel(id), 'fixture-model');
    assert.deepEqual(controller.getModelPolicy(id), {
      main: {model: 'fixture-model', effort: 'medium'}, child: {model: 'auto', effort: 'low'},
      grandchild: {model: 'auto', effort: 'auto'},
    });
    assert.equal(controller.listSessions()[0].title, 'first desktop input');
    assert.deepEqual(controller.openSession(id), {sessionId: id, events: first, activeRunId: null});
    const second = await sendAndSettle(controller, id, 'second desktop input');
    assert.equal(second[1].text, 'RESTORED');
    assert.equal(second[2].status, 'completed');
    controller.setModelPolicy(id, {});
    expectedModel = 'auto';
    assert.deepEqual(controller.openSession(id).events.map(({seq}) => seq), [1, 2, 3, 4, 5, 6]);
    const audit = new DatabaseSync(join(state, 'tasks.sqlite3'), {readOnly: true});
    assert.deepEqual(audit.prepare('SELECT run_id, session_id FROM runs ORDER BY rowid').all()
      .map(({run_id, session_id}) => [run_id, session_id]), [[first[0].runId, id], [second[0].runId, id]]);
    rerunJob = audit.prepare('SELECT job_id FROM runs WHERE run_id=?').get(first[0].runId).job_id;
    audit.close();
    const rerun = await sendAndSettle(controller, id, 'rerun first task');
    assert.ok(rerun.some(({text}) => text === 'REPLAYED'), JSON.stringify(rerun));
    const runId = rerun[0].runId;
    assert.equal(rerun.filter(({kind}) => kind === 'end').length, 1);
    assert.equal(controller.getDetail(id, runId, 'rerun-fixture-call'), JSON.stringify({job_id: rerunJob, queued: true}));
    assert.equal(controller.getDetail(controller.createSession().id, runId, 'rerun-fixture-call'), '');
    const replayAudit = new DatabaseSync(join(state, 'tasks.sqlite3'), {readOnly: true});
    const replay = replayAudit.prepare("SELECT * FROM runs WHERE source='rerun'").get();
    replayAudit.close();
    assert.equal(replay.session_id, id);
    assert.equal(replay.parent_run_id, runId);
    assert.notEqual(replay.run_id, runId);
    const firstMessage = controller.getMessage(id, first[1].messageId);
    assert.deepEqual(firstMessage, {role: 'assistant', text: 'FIRST', runId: first[1].runId, seq: 2});
    const side = controller.createSession({title: 'Side'});
    const note = controller.appendNote(side.id, firstMessage.text, {sessionId: id, messageId: first[1].messageId});
    assert.deepEqual(controller.appendNote(side.id, firstMessage.text, {sessionId: id, messageId: first[1].messageId}), note);
    assert.equal(note.messageId, `${side.id}:1`);
    contextUserId = `${side.id}:2`;
    controller.setContextProvider(async (sessionId) => sessionId === side.id ? 'PRIVATE-SIDE-CONTEXT' : '');
    const reactions = [];
    controller.setReactionHandler((sessionId, event) => reactions.push([sessionId, event.messageId, event.emoji, event.present]));
    const contextual = await sendAndSettle(controller, side.id, 'context demonstration');
    assert.equal(contextual[0].messageId, contextUserId);
    assert.ok(!JSON.stringify(controller.openSession(side.id)).includes('PRIVATE-SIDE-CONTEXT'));
    assert.deepEqual(reactions, [[side.id, contextUserId, '👍', true]]);
    await writeFile(join(state, 'workspace', id, 'fixture.txt'), 'scope-fixture-contents');

    const delegatedRun = await sendAndSettle(controller, id, 'delegate once');
    const childTasks = delegatedRun.filter(({kind, taskGroup}) => kind === 'task' && taskGroup === 'child');
    assert.deepEqual(childTasks.map(({status}) => status), ['running', 'completed']);
    assert.ok(childTasks.every(({title, parentTaskId}) => title === 'Check sources' && parentTaskId === delegatedRun[0].runId));
    assert.ok(delegatedRun.some(({text}) => text === 'PARENT-USED-RESULT'));
    assert.match(controller.getDetail(id, delegatedRun[0].runId, 'delegate-fixture-call'), /PRIVATE-CHILD-RESULT/);
    const childAudit = new DatabaseSync(join(state, 'tasks.sqlite3'), {readOnly: true});
    const child = childAudit.prepare('SELECT session_id, parent_run_id, status FROM runs WHERE run_id=?').get(childTasks[0].taskId);
    childAudit.close();
    assert.deepEqual({...child}, {session_id: id, parent_run_id: delegatedRun[0].runId, status: 'completed'});
    const commands = [];
    const onCommand = (event) => commands.push(event);
    controller.on('event', onCommand);
    const refused = once(controller, 'event', {signal: AbortSignal.timeout(5000)});
    await controller.send(id, '!printf forbidden');
    await refused;
    assert.deepEqual(commands.map(({kind, text}) => [kind, text]), [
      ['user', '!printf forbidden'], ['text', '我无法执行命令。'], ['end', undefined],
    ]);
    controller.off('event', onCommand);
    assert.equal(controller.stop(id), false);

    const childDone = Promise.withResolvers();
    const stopChild = (event) => { if (event.sessionId === id && event.kind === 'end') childDone.resolve(event); };
    controller.on('event', stopChild);
    const cascade = controller.send(id, 'delegate and stop');
    await waitFor(() => stopChildWasStarted);
    assert.equal(controller.stop(id, cascade.runId), true);
    try {
      const timeout = AbortSignal.timeout(10_000);
      const end = await Promise.race([childDone.promise, once(timeout, 'abort').then(() => { throw new Error('Child run did not settle'); })]);
      assert.equal(end.status, 'stopped');
    } finally {
      controller.off('event', stopChild);
    }
    await waitFor(() => childCancels === 1);
    const stoppedChild = controller.openSession(id).events.filter(({runId, taskGroup}) => runId === cascade.runId && taskGroup === 'child');
    assert.deepEqual(stoppedChild.map(({status}) => status), ['running', 'stopped']);

    const events = [];
    const done = Promise.withResolvers();
    controller.prependOnceListener('event', () => { throw new Error('broken observer'); });
    controller.prependOnceListener('event', async () => { throw new Error('broken async observer'); });
    controller.on('event', (event) => {
      events.push(event);
      if (event.text === 'PARTIAL') assert.equal(controller.stop(id), true);
      if (event.kind === 'end') done.resolve();
    });
    const timer = setTimeout(() => done.reject(new Error('Cancelled run did not settle')), 10_000);
    try {
      const {runId} = controller.send(id, 'stop after first chunk');
      assert.equal(controller.openSession(id).activeRunId, runId);
      const next = controller.createSession();
      const queued = controller.send(next.id, 'queued other session');
      assert.deepEqual(controller.openSession(next.id).queuedRunIds, [queued.runId]);
      await done.promise;
      assert.deepEqual(events.filter((event) => event.sessionId === id).map(({kind, status}) => [kind, status]), [
        ['user', undefined], ['text', undefined], ['end', 'stopped'],
      ]);
      assert.equal(controller.openSession(id).activeRunId, null);
      const recovered = controller.openSession(next.id);
      assert.equal(recovered.events[0].messageId, `${next.id}:1`);
      await waitFor(() => controller.openSession(next.id).events.some(({kind, status}) => kind === 'end' && status === 'completed'));
      assert.deepEqual(errors, []);
    } finally {
      clearTimeout(timer);
    }
    const after = controller.send(id, 'after cancellation');
    await waitFor(() => controller.openSession(id).events.some(event => event.runId === after.runId && event.kind === 'end'));
    assert.equal(controller.openSession(id).events.at(-1).status, 'completed');
    assert.deepEqual(errors, []);
    const timeline = controller.createSession({title: 'Schedule'});
    const metadata = {title: 'Daily review', source: {type: 'schedule', id: 'goal-1'}, dispatchId: 'goal-1#1'};
    const goal = await controller.dispatchGoal(timeline.id, 'review scheduled work', metadata);
    assert.equal(goal.status, 'completed');
    assert.deepEqual(await controller.dispatchGoal(timeline.id, 'review scheduled work', metadata), goal);
    const goalEvents = controller.openSession(timeline.id).events;
    assert.deepEqual(goalEvents.filter(({kind}) => kind === 'task').map(({status}) => status), ['queued', 'running', 'completed']);
    assert.ok(goalEvents.every(({kind}) => kind !== 'user'));
    assert.deepEqual(goalEvents[0].source, {type: 'schedule', id: 'goal-1'});
    const goalAudit = new DatabaseSync(join(state, 'tasks.sqlite3'), {readOnly: true});
    assert.deepEqual({...goalAudit.prepare('SELECT source, trigger_source, trigger_reason FROM runs WHERE run_id=?').get(goal.runId)},
      {source: 'schedule', trigger_source: 'schedule', trigger_reason: 'goal=goal-1'});
    const resumed = await controller.dispatchGoal(timeline.id, 'resume scheduled work', {
      title: '恢复计划', source: { type: 'resume', id: 'goal-2' }, dispatchId: 'goal-2#resume',
    });
    const resumeEvent = controller.openSession(timeline.id).events.find(event => event.runId === resumed.runId && event.kind === 'task');
    assert.equal(resumeEvent.source.type, 'resume');
    assert.deepEqual({...goalAudit.prepare('SELECT source, trigger_source, trigger_reason FROM runs WHERE run_id=?').get(resumed.runId)},
      {source: 'resume', trigger_source: 'resume', trigger_reason: 'goal=goal-2'});
    goalAudit.close();

    const restarting = controller.send(id, 'stop after first chunk');
    const acrossRestart = controller.createSession();
    const pendingRun = controller.send(acrossRestart.id, 'restart preserves this queued prompt');
    assert.deepEqual(controller.openSession(acrossRestart.id).queuedRunIds, [pendingRun.runId]);
    await controller.close();
    controller = new DesktopController();
    assert.equal(controller.openSession(id).events.findLast(({runId, kind}) => runId === restarting.runId && kind === 'end').status, 'stopped');
    await waitFor(() => controller.openSession(acrossRestart.id).events.some(({runId, kind, status}) =>
      runId === pendingRun.runId && kind === 'end' && status === 'completed'));

    await controller.close();
    const crash = spawn(process.execPath, ['--input-type=module', '-e', `
      import {join} from 'node:path';
      import {DatabaseSync} from 'node:sqlite';
      import { DesktopController } from ${JSON.stringify(controllerUrl.href)};
      const controller = new DesktopController();
      const crashed = controller.createSession({title: 'Interrupted process'});
      const waiting = controller.createSession({title: 'Durable pending'});
      const ambiguous = controller.send(crashed.id, 'interrupted operation');
      const durable = controller.send(waiting.id, 'continue queued safely');
      const db = new DatabaseSync(join(process.env.MING_AGENT_STATE_DIR, 'desktop', 'events.sqlite3'));
      const parentId = '33333333-3333-3333-3333-333333333333';
      const childId = '44444444-4444-4444-4444-444444444444';
      const insert = db.prepare('INSERT INTO events VALUES (?, ?, ?)');
      for (const [index, taskId, parentTaskId] of [[0, parentId, ambiguous.runId], [1, childId, parentId]]) {
        const seq = index + 2;
        insert.run(crashed.id, seq, JSON.stringify({sessionId: crashed.id, runId: ambiguous.runId, seq,
          kind: 'task', taskGroup: 'child', taskId, parentTaskId, title: 'Interrupted review', status: 'running',
          agentId: taskId, agentDepth: index + 1, parentAgentId: parentTaskId, parentToolCallId: 'tool-' + index}));
      }
      db.prepare('UPDATE sessions SET seq=3 WHERE id=?').run(crashed.id);
      db.close();
      console.log(JSON.stringify({crashed, waiting, ambiguous, durable}));
      process.exit(0);
    `], {env: {...process.env}, stdio: ['ignore', 'pipe', 'ignore']});
    let ids = '';
    crash.stdout.setEncoding('utf8').on('data', (chunk) => { ids += chunk; });
    assert.equal((await once(crash, 'close'))[0], 0);
    const {crashed, waiting, ambiguous, durable} = JSON.parse(ids);
    controller = new DesktopController();
    const finished = controller.openSession(crashed.id).events.find((event) => event.kind === 'end');
    assert.equal(finished.runId, ambiguous.runId);
    assert.equal(finished.status, 'failed');
    const interrupted = controller.openSession(crashed.id).events.filter(event => event.taskGroup === 'child');
    for (const original of interrupted.filter(event => event.status === 'running')) {
      const recovered = interrupted.find(event => event.taskId === original.taskId && event.status === 'failed');
      assert.deepEqual(recovered, {...original, seq: recovered?.seq, status: 'failed'});
    }
    await waitFor(() => controller.openSession(waiting.id).events.some(({runId, kind, status}) =>
      runId === durable.runId && kind === 'end' && status === 'completed'));
  } finally {
    await controller?.close();
    server.closeAllConnections();
    if (server.listening) await new Promise((resolve) => server.close(resolve));
    if (previousState === undefined) delete process.env.MING_AGENT_STATE_DIR;
    else process.env.MING_AGENT_STATE_DIR = previousState;
    if (previousRuntime === undefined) delete process.env.XDG_RUNTIME_DIR;
    else process.env.XDG_RUNTIME_DIR = previousRuntime;
    await rm(state, {recursive: true, force: true});
    await rm(runtime, {recursive: true, force: true});
  }
});

test('动态引用结构化持久化并以可解析边界传给 Pi', async (t) => {
  const state = await mkdtemp(join(tmpdir(), 'ming-desktop-reference-'));
  const runtime = await mkdtemp('/tmp/ming-desktop-reference-');
  const previousState = process.env.MING_AGENT_STATE_DIR;
  const previousRuntime = process.env.XDG_RUNTIME_DIR;
  process.env.MING_AGENT_STATE_DIR = state;
  process.env.XDG_RUNTIME_DIR = runtime;
  const socketPath = join(runtime, 'ming-ai', 'sca.sock');
  await mkdir(join(runtime, 'ming-ai'), { mode: 0o700 });
  const received = [];
  const server = createServer(async (request, response) => {
    const chunks = [];
    for await (const chunk of request) chunks.push(chunk);
    const payload = JSON.parse(Buffer.concat(chunks).toString('utf8'));
    const last = payload.messages.findLast((message) => message.role === 'user');
    received.push(typeof last.content === 'string' ? last.content : last.content
      .filter((part) => part.type === 'text').map((part) => part.text).join(''));
    const chunk = (delta, finish_reason = null) => 'data: ' + JSON.stringify({ id: 'fixture',
      object: 'chat.completion.chunk', model: payload.model,
      choices: [{ index: 0, delta, finish_reason }] }) + '\n\n';
    response.writeHead(200, { 'content-type': 'text/event-stream' });
    response.end(chunk({ role: 'assistant', content: '我会结合这条动态继续处理。' }) +
      chunk({}, 'stop') + 'data: [DONE]\n\n');
  });
  server.listen(socketPath);
  await once(server, 'listening');
  await chmod(socketPath, 0o600);
  t.after(async () => {
    await new Promise((resolve) => server.close(resolve));
    if (previousState === undefined) delete process.env.MING_AGENT_STATE_DIR;
    else process.env.MING_AGENT_STATE_DIR = previousState;
    if (previousRuntime === undefined) delete process.env.XDG_RUNTIME_DIR;
    else process.env.XDG_RUNTIME_DIR = previousRuntime;
    await rm(state, { recursive: true, force: true });
    await rm(runtime, { recursive: true, force: true });
  });

  const { DesktopController } = await import(controllerUrl);
  const controller = new DesktopController();
  t.after(() => controller.close());
  const sessionId = controller.createSession().id;
  const target = { type: 'feed_unit', unitId: 'feed-123', text: '周预算建议为 300 元。' };
  const events = await sendAndSettle(controller, sessionId, '请按这条动态更新预算。', { replyToTarget: target });

  assert.deepEqual(events[0].replyToTarget, target);
  assert.match(events[0].text, /引用资讯（feed-123）/);
  const history = new DatabaseSync(join(state, 'desktop', 'events.sqlite3'), { readOnly: true });
  const stored = history.prepare('SELECT text,reply_to_target FROM desktop_runs WHERE id=?').get(events[0].runId);
  assert.equal(stored.text, '请按这条动态更新预算。');
  assert.deepEqual(JSON.parse(stored.reply_to_target), target);
  history.close();

  const wire = received.at(-1);
  assert.match(wire, /^MING_USER_MESSAGE_V1\n/u);
  const envelope = JSON.parse(wire.slice('MING_USER_MESSAGE_V1\n'.length));
  assert.deepEqual(envelope, { text: '请按这条动态更新预算。', reply_to_target: target });
});

test('受限读取识别同一私有目录的路径别名，并拒绝范围外的文件', async () => {
  const directory = await mkdtemp(join(tmpdir(), 'ming-scope-'));
  try {
    const root = join(directory, 'root');
    await mkdir(root);
    await writeFile(join(root, 'fixture.txt'), 'fixture contents');
    await writeFile(join(directory, 'foreign.txt'), 'outside contents');
    const alias = join(directory, 'alias');
    await symlink(root, alias);
    const {restrictedRead} = await import('../apps/ming-agent/.pi/extensions/ming-permissions.ts');
    const read = restrictedRead(alias);
    const result = await read.execute('ok', {path: 'fixture.txt'});
    assert.match(result.content[0].text, /fixture contents/);
    await assert.rejects(read.execute('scope', {path: '../foreign.txt'}), /inside the working directory/);
  } finally {
    await rm(directory, {recursive: true, force: true});
  }
});

async function waitFor(check) {
  const deadline = performance.now() + 10_000;
  while (!check()) {
    if (performance.now() >= deadline) throw new Error('Timed out waiting for desktop activity');
    await new Promise((resolve) => setTimeout(resolve, 10));
  }
}

test('真实 Pi 工具流保留调用身份并使用 Sentinel 审批结果', async () => {
  const state = await mkdtemp(join(tmpdir(), 'ming-desktop-worker-'));
  try {
    const preload = join(state, 'mock.mjs');
    await writeFile(preload, `
      import assert from 'node:assert/strict';
      import { syncBuiltinESMExports, createRequire } from 'node:module';
      const cp = createRequire(import.meta.url)('node:child_process');
      cp.execFile = (binary, args, options, callback) => {
        assert.equal(binary, '/usr/bin/busctl');
        assert.equal(args[7], 'RequestPermission');
        assert.equal(args[9], 'create_app');
        assert.equal(options.env.MING_SCA_SESSION_KEY, undefined);
        setImmediate(() => callback(null, {stdout: JSON.stringify({type: 'ba{sv}', data: [true, {}]})}));
      };
      syncBuiltinESMExports();
      let turn = 0;
      globalThis.fetch = async (input, init) => {
        const request = new Request(input, init);
        assert.equal(new URL(request.url).hostname, '127.0.0.1');
        const payload = await request.json();
        if (++turn === 2) assert.ok(JSON.stringify(payload.messages).includes('fixture-app-'));
        const chunk = (delta, finish_reason = null) => 'data: ' + JSON.stringify({id: 'fixture', object: 'chat.completion.chunk',
          model: 'auto', choices: [{index: 0, delta, finish_reason}]}) + '\\n\\n';
        const response = turn === 1 ? chunk({role: 'assistant', tool_calls: [{index: 0, id: 'fixture-call', type: 'function',
          function: {name: 'create_app', arguments: JSON.stringify({name: 'fixture-app', template: 'basic'})}}]}) +
          chunk({}, 'tool_calls') : chunk({role: 'assistant', content: 'CREATED'}) + chunk({}, 'stop');
        return new Response(response + 'data: [DONE]\\n\\n', {headers: {'content-type': 'text/event-stream'}});
      };
    `);
    const events = await launchWorker(state, preload, 'create a mini app');
    const tool = events.filter(({kind}) => kind === 'tool' || kind === 'approval' || kind === 'artifact');
    assert.deepEqual(tool.map(({kind, status}) => [kind, status]), [
      ['tool', 'running'], ['approval', 'waiting'], ['approval', 'allowed'], ['tool', 'completed'], ['artifact', 'completed'],
    ]);
    assert.ok(tool.every(({toolCallId, toolName}) => toolCallId === 'fixture-call' && toolName === 'create_app'));
    assert.deepEqual(tool.filter(({kind}) => kind === 'approval').map(({detail}) => detail),
      ['小程序名称：fixture-app', '小程序名称：fixture-app']);
    assert.match(tool.at(-1).appId, /^fixture-app-/);
    assert.ok((await stat(join(state, 'apps', tool.at(-1).appId, 'index.html'))).isFile());
    assert.equal(events.at(-1).status, 'completed', JSON.stringify(events));
  } finally {
    await rm(state, {recursive: true, force: true});
  }
});

test('Pi generates an approved document in the local Library and skips a denied export', async () => {
  const state = await mkdtemp(join(tmpdir(), 'ming-desktop-document-'));
  try {
    const preload = join(state, 'document.mjs');
    await writeFile(preload, `
      import assert from 'node:assert/strict';
      import {createRequire, syncBuiltinESMExports} from 'node:module';
      import {PassThrough} from 'node:stream';
      import {writeFileSync} from 'node:fs';
      const require = createRequire(import.meta.url);
      const fs = require('node:fs');
      const exists = fs.existsSync;
      fs.existsSync = path => path === '/usr/bin/papyrus-workbench' ? false :
        typeof path === 'string' && path.endsWith('/office/vendor/pptx/__init__.py') || exists(path);
      const cp = require('node:child_process');
      cp.execFile = (binary, args, options, callback) => {
        if (binary === '/usr/bin/busctl') {
          assert.equal(args[9], 'document.create');
          const details = JSON.parse(args[13]);
          assert.equal(details.kind, 'pdf');
          const allowed = details.title === '允许的报告';
          setImmediate(() => callback(null, {stdout: JSON.stringify({type: 'ba{sv}', data: [allowed, {}]})}));
          return;
        }
        assert.equal(binary, '/usr/bin/python3');
        assert.equal(options.env.MING_SCA_SESSION_KEY, undefined);
        const stdin = new PassThrough();
        const buffers = [];
        stdin.on('data', chunk => buffers.push(chunk));
        stdin.on('finish', () => {
          const request = JSON.parse(Buffer.concat(buffers));
          assert.equal(request.title, '允许的报告');
          assert.equal(request.data.blocks[0].text, '验收内容');
          writeFileSync(args.at(-1), '%PDF-fixture', {mode: 0o600, flag: 'wx'});
          callback(null, JSON.stringify({ok: true, size: 12}));
        });
        return {stdin};
      };
      syncBuiltinESMExports();
      let turn = 0;
      globalThis.fetch = async (input, init) => {
        const payload = await new Request(input, init).json();
        const tools = payload.tools.map(entry => entry.function.name);
        for (const name of ['create_pdf', 'create_docx', 'create_pptx', 'create_xlsx']) assert.ok(tools.includes(name));
        assert.ok(!tools.includes('papyrus_create'));
        const content = turn++ === 0
          ? {tool_calls: ['允许的报告', '拒绝的报告'].map((title, index) => ({index, id: 'doc-' + index, type: 'function',
              function: {name: 'create_pdf', arguments: JSON.stringify({title,
                blocks: [{style: 'paragraph', text: '验收内容'}]})}}))}
          : {content: '请在资源库查看已生成的报告。'};
        if (turn > 1) assert.match(JSON.stringify(payload.messages), /artifacts\//u);
        const frame = (delta, finish_reason = null) => 'data: ' + JSON.stringify({id: 'office-fixture', object: 'chat.completion.chunk',
          model: 'auto', choices: [{index: 0, delta, finish_reason}]}) + '\\n\\n';
        return new Response(frame({role: 'assistant', ...content}) + frame({}, turn === 1 ? 'tool_calls' : 'stop') + 'data: [DONE]\\n\\n',
          {headers: {'content-type': 'text/event-stream'}});
      };
    `);
    const events = await launchWorker(state, preload, '生成两份 PDF');
    assert.deepEqual(events.filter(e => e.kind === 'approval').map(e => [e.toolCallId, e.status]),
      [['doc-0', 'waiting'], ['doc-0', 'allowed'], ['doc-1', 'waiting'], ['doc-1', 'denied']]);
    const result = JSON.parse(events.find(e => e.kind === 'tool' && e.toolCallId === 'doc-0' && e.status === 'completed').result);
    assert.equal(result.size, 12);
    const {LibraryFiles} = await import('../apps/ming-agent/lib/library-files.mjs');
    const library = await new LibraryFiles({root: join(state, 'workspace')}).initialize();
    const files = await library.list({section: 'artifacts'});
    assert.equal(files.total, 1);
    assert.equal(files.entries[0].path, result.libraryPath);
    assert.equal((await stat(await library.open({path: result.libraryPath}))).size, result.size);
    const exported = events.filter(event => event.kind === 'file');
    assert.equal(exported.length, 1);
    assert.equal(exported[0].libraryPath, result.libraryPath);
    const {ChatFiles} = await import('../apps/ming-agent/lib/chat-files.mjs');
    const sessionId = '11111111-1111-1111-1111-111111111111';
    const root = join(state, 'workspace');
    const attachment = await new ChatFiles({root}).importArtifact(sessionId, exported[0].libraryPath);
    const reopened = new ChatFiles({root});
    const saved = await reopened.get(sessionId, attachment.id);
    assert.deepEqual(saved.metadata, attachment);
    assert.equal(saved.metadata.mimeType, 'application/pdf');
    assert.equal(await readFile(saved.path, 'utf8'), '%PDF-fixture');
    assert.equal((await reopened.saveToLibrary(sessionId, attachment.id)).path, result.libraryPath);
  } finally {
    await rm(state, {recursive: true, force: true});
  }
});

test('Pi 可以在对话中创建待确认目标提案', async () => {
  const state = await mkdtemp(join(tmpdir(), 'ming-goal-proposal-'));
  try {
    const preload = join(state, 'goal-proposal.mjs');
    await writeFile(preload, `
      let turn = 0;
      globalThis.fetch = async (input, init) => {
        const request = new Request(input, init);
        const payload = await request.json();
        const chunk = (delta, finish_reason = null) => 'data: ' + JSON.stringify({id: 'goal-fixture', object: 'chat.completion.chunk',
          model: 'auto', choices: [{index: 0, delta, finish_reason}]}) + '\\n\\n';
        if (++turn === 1) return new Response(chunk({role: 'assistant', tool_calls: [{index: 0, id: 'goal-call', type: 'function',
          function: {name: 'propose_goal', arguments: JSON.stringify({title: '每周整理家庭账目', condition: '持续记录收支并每周复核',
            steps: ['记录日常收支', '每周检查分类'], repeat: 'weekly', dueAt: '2027-01-03T09:00:00+08:00'})}}]}) + chunk({}, 'tool_calls') + 'data: [DONE]\\n\\n',
          {headers: {'content-type': 'text/event-stream'}});
        if (!JSON.stringify(payload.messages).includes('目标提案已保存')) throw new Error('Pi did not receive the saved proposal result.');
        return new Response(chunk({role: 'assistant', content: '目标提案已保存，等待你确认。'}) + chunk({}, 'stop') + 'data: [DONE]\\n\\n',
          {headers: {'content-type': 'text/event-stream'}});
      };
    `);
    let proposalRequest;
    const events = await launchWorker(state, preload, '帮我长期跟踪家庭收支', {
      messageId: '11111111-1111-1111-1111-111111111111:1',
      onEvent(event, child) {
        if (event.kind !== 'goal-proposal-request') return;
        proposalRequest = event;
        child.stdin.write(`${JSON.stringify({type: 'goal-proposal-result', requestId: event.requestId,
          goal: {id: 'saved-goal', title: event.title, status: 'proposed', message: '目标提案已保存，等待用户确认。'}})}\n`);
      },
    });
    assert.equal(proposalRequest?.toolCallId, 'goal-call');
    assert.equal(proposalRequest?.title, '每周整理家庭账目');
    assert.equal(proposalRequest?.repeat, 'weekly');
    assert.equal(proposalRequest?.dueAt, '2027-01-03T09:00:00+08:00');
    assert.ok(events.some(event => event.kind === 'tool' && event.toolName === 'propose_goal' && event.status === 'completed'));
    assert.equal(events.at(-1).status, 'completed', JSON.stringify(events));
  } finally {
    await rm(state, {recursive: true, force: true});
  }
});

test('目标提案经工作区主进程持久化，并保持待确认状态', async () => {
  const state = await mkdtemp(join(tmpdir(), 'ming-goal-persist-'));
  const runtime = await mkdtemp('/tmp/ming-goal-persist-');
  const previousState = process.env.MING_AGENT_STATE_DIR;
  const previousRuntime = process.env.XDG_RUNTIME_DIR;
  process.env.MING_AGENT_STATE_DIR = state;
  process.env.XDG_RUNTIME_DIR = runtime;
  const socketPath = join(runtime, 'ming-ai', 'sca.sock');
  await mkdir(join(runtime, 'ming-ai'), {mode: 0o700});
  let controller;
  let attached;
  const server = createServer(async (request, response) => {
    const chunks = [];
    for await (const chunk of request) chunks.push(chunk);
    const payload = JSON.parse(Buffer.concat(chunks).toString('utf8'));
    const names = payload.tools.map(({function: tool}) => tool.name);
    const hasResult = payload.messages.at(-1).role === 'tool';
    const user = payload.messages.findLast(message => message.role === 'user').content;
    const userText = typeof user === 'string' ? user : user.map(item => item.text).join('');
    assert.ok(names.includes('propose_goal'));
    const frame = (delta, finish_reason = null) => 'data: ' + JSON.stringify({id: 'goal-persist', object: 'chat.completion.chunk',
      model: payload.model, choices: [{index: 0, delta, finish_reason}]}) + '\n\n';
    response.writeHead(200, {'content-type': 'text/event-stream'});
    if (!hasResult) response.end(frame({role: 'assistant', tool_calls: [{index: 0, id: 'save-goal', type: 'function',
      function: {name: 'propose_goal', arguments: JSON.stringify({title: '整理家庭账目', condition: '每周记录和复核收支',
        repeat: 'weekly', steps: ['记录收支', '复核分类'],
        ...(userText.startsWith('每周一早上九点执行') ? {dueAt: '2027-01-04T09:00:00+08:00'} : {})})}}]}) +
      frame({}, 'tool_calls') + 'data: [DONE]\n\n');
    else {
      if (userText.endsWith('模拟断流')) return response.end(frame({role: 'assistant', content: '已保存'}));
      const reply = JSON.stringify(payload.messages.at(-1)).includes('目标提案已保存')
        ? '我已整理目标提案，请确认后开始追踪。' : '请告诉我开始时间和时区。';
      response.end(frame({role: 'assistant', content: reply}) + frame({}, 'stop') + 'data: [DONE]\n\n');
    }
  });
  server.listen(socketPath);
  await once(server, 'listening');
  await chmod(socketPath, 0o600);
  try {
    const {DesktopController} = await import(controllerUrl);
    const {attachWorkspace} = await import('../apps/ming-agent/lib/workspace-runtime.mjs');
    controller = new DesktopController();
    attached = attachWorkspace(controller);
    const sessionId = controller.createSession().id;
    const incomplete = await sendAndSettle(controller, sessionId, '帮我长期跟踪家庭收支');
    assert.equal(attached.workspace.goals().length, 0);
    const clarification = incomplete.findLast(event => event.kind === 'tool');
    assert.match(controller.getDetail(sessionId, clarification.runId, clarification.toolCallId), /needs_input/u);
    assert.ok(incomplete.some(event => event.kind === 'text' && event.text.includes('时区')));
    const events = await sendAndSettle(controller, sessionId, '每周一早上九点执行');
    const proposalEvent = events.find(event => event.kind === 'goal-proposal');
    assert.ok(proposalEvent);
    assert.equal(events.findLast(event => event.toolName === 'propose_goal').goalId, proposalEvent.goalId);
    assert.equal(proposalEvent.dueAt, '2027-01-04T01:00:00.000Z');
    const snapshot = attached.workspace.home();
    assert.equal(snapshot.goals.length, 1);
    assert.equal(snapshot.goals[0].status, 'proposed');
    assert.equal(snapshot.goals[0].dueAt, '2027-01-04T01:00:00.000Z');
    assert.equal(snapshot.goals[0].sourceSessionId, sessionId);
    assert.equal(snapshot.goals[0].sourceMessageId, events.find(event => event.kind === 'user').messageId);
    assert.equal(attached.workspace.confirmGoal({id: snapshot.goals[0].id}).status, 'active');
    const interrupted = await sendAndSettle(controller, controller.createSession().id, '每周一早上九点执行，模拟断流', {}, 'failed');
    assert.equal(interrupted.filter(event => event.kind === 'goal-proposal').length, 1);
    assert.match(interrupted.at(-1).detail, /目标提案已保存.*无需重复创建/u);
    await attached.close();
    attached = undefined;
    controller = undefined;
  } finally {
    await attached?.close();
    await controller?.close();
    server.closeAllConnections();
    if (server.listening) await new Promise(resolve => server.close(resolve));
    if (previousState === undefined) delete process.env.MING_AGENT_STATE_DIR;
    else process.env.MING_AGENT_STATE_DIR = previousState;
    if (previousRuntime === undefined) delete process.env.XDG_RUNTIME_DIR;
    else process.env.XDG_RUNTIME_DIR = previousRuntime;
    await rm(state, {recursive: true, force: true});
    await rm(runtime, {recursive: true, force: true});
  }
});

test('桌面打开小程序请求将 Sentinel 超时传给界面和审计', async () => {
  const state = await mkdtemp(join(tmpdir(), 'ming-desktop-open-'));
  try {
    const preload = join(state, 'sentinel-timeout.mjs');
    await writeFile(preload, `
      import assert from 'node:assert/strict';
      import { syncBuiltinESMExports, createRequire } from 'node:module';
      const cp = createRequire(import.meta.url)('node:child_process');
      cp.execFile = (binary, args, _options, callback) => {
        assert.equal(binary, '/usr/bin/busctl');
        assert.equal(args[9], 'preview_app');
        setImmediate(() => callback(null, {stdout: JSON.stringify({type: 'ba{sv}', data: [false, {status: {type: 's', data: 'timeout'}}]})}));
      };
      syncBuiltinESMExports();
    `);
    const appsUrl = new URL('../apps/ming-agent/lib/apps.mjs', import.meta.url).href;
    const source = `
      import assert from 'node:assert/strict';
      import { DatabaseSync } from 'node:sqlite';
      import { join } from 'node:path';
      import { DesktopController } from ${JSON.stringify(controllerUrl.href)};
      import { createApp } from ${JSON.stringify(appsUrl)};
      const controller = new DesktopController();
      const { id } = controller.createSession();
      const { app_id: appId } = createApp('fixture-app', 'basic');
      const settled = Promise.withResolvers();
      controller.on('event', (event) => { if (event.kind === 'end') settled.resolve(); });
      const { runId } = controller.openApp(id, appId);
      await settled.promise;
      const {events, activeRunId} = controller.openSession(id);
      assert.equal(activeRunId, null);
      assert.deepEqual(events.map(({kind, status}) => [kind, status]), [
        ['tool', 'running'], ['approval', 'waiting'], ['approval', 'timeout'], ['tool', 'failed'], ['end', 'failed'],
      ]);
      assert.deepEqual(events.filter(({kind}) => kind === 'approval').map(({detail}) => detail),
        [\`小程序 ID：\${appId}\`, \`小程序 ID：\${appId}\`]);
      assert.equal(controller.getDetail(id, runId, events[0].toolCallId), '权限审批超时。');
      const audit = new DatabaseSync(join(process.env.MING_AGENT_STATE_DIR, 'tasks.sqlite3'), {readOnly: true});
      const run = audit.prepare('SELECT session_id, status FROM runs WHERE run_id=?').get(runId);
      audit.close();
      assert.equal(run.session_id, id);
      assert.equal(run.status, 'failed');
      await controller.close();
    `;
    const child = spawn(process.execPath, ['--import', preload, '--input-type=module', '-e', source], {
      env: {...process.env, MING_AGENT_STATE_DIR: state}, stdio: ['ignore', 'ignore', 'pipe'],
    });
    let diagnostics = '';
    child.stderr.setEncoding('utf8').on('data', (chunk) => { diagnostics += chunk; });
    const timer = setTimeout(() => child.kill('SIGKILL'), 10_000);
    try {
      const [code] = await once(child, 'close');
      assert.equal(code, 0, diagnostics);
    } finally {
      clearTimeout(timer);
    }
  } finally {
    await rm(state, {recursive: true, force: true});
  }
});

for (const mode of ['paid', 'free', 'payg']) test(`只读子代理可有限嵌套并关联父任务和委派调用 · ${mode}`, async () => {
  const state = await mkdtemp(join(tmpdir(), 'ming-desktop-nested-agents-'));
  const runtime = await mkdtemp('/tmp/ming-desktop-nested-agents-');
  const previousState = process.env.MING_AGENT_STATE_DIR;
  const previousRuntime = process.env.XDG_RUNTIME_DIR;
  process.env.MING_AGENT_STATE_DIR = state;
  process.env.XDG_RUNTIME_DIR = runtime;
  const socketPath = join(runtime, 'ming-ai', 'sca.sock');
  await mkdir(join(runtime, 'ming-ai'), {mode: 0o700});
  let controller;
  const server = createServer(async (request, response) => {
    const chunks = [];
    for await (const chunk of request) chunks.push(chunk);
    const payload = JSON.parse(Buffer.concat(chunks).toString('utf8'));
    const names = payload.tools.map(({function: tool}) => tool.name).sort();
    const messages = payload.messages;
    const lastUser = messages.filter(({role}) => role === 'user').at(-1)?.content;
    const lastText = typeof lastUser === 'string' ? lastUser : lastUser?.filter?.(({type}) => type === 'text').map(({text}) => text).join('');
    const hasToolResult = messages.some(({role}) => role === 'tool');
    const isRoot = names.includes('create_app');
    const isGrandchild = !isRoot && lastText === 'grandchild research';
    const isChild = !isRoot && !isGrandchild;
    if (isRoot && !names.includes('delegate_task')) return response.destroy();
    if (isChild && JSON.stringify(names) !== JSON.stringify(['delegate_task', 'read'])) return response.destroy();
    if (isGrandchild) assert.deepEqual(names, ['read']);
    assert.equal(payload.model, mode === 'free' ? 'free' : 'auto');
    assert.equal(payload.reasoning_effort, isRoot ? 'auto' : isChild ? 'medium' : 'high');
    assert.equal(payload.auto_preference, mode === 'free' || isRoot ? undefined : isChild ? 'deepseek-v4.1-flash' : 'glm-5.3');
    const frame = (delta, finish_reason = null) => 'data: ' + JSON.stringify({id: 'nested-fixture',
      object: 'chat.completion.chunk', model: payload.model, choices: [{index: 0, delta, finish_reason}]}) + '\n\n';
    response.writeHead(200, {'content-type': 'text/event-stream'});
    if (isRoot && !hasToolResult) {
      response.end(frame({role: 'assistant', tool_calls: [{index: 0, id: 'same-pi-call-id', type: 'function',
        function: {name: 'delegate_task', arguments: JSON.stringify({title: 'Research', prompt: 'nested child research', model: 'deepseek-v4.1-flash', effort: 'medium'})}}]}) +
        frame({}, 'tool_calls') + 'data: [DONE]\n\n');
    } else if (isChild && !hasToolResult) {
      response.end(frame({role: 'assistant', tool_calls: [{index: 0, id: 'same-pi-call-id', type: 'function',
        function: {name: 'delegate_task', arguments: JSON.stringify({title: 'Verify', prompt: 'grandchild research', model: 'glm-5.3', effort: 'high'})}}]}) +
        frame({}, 'tool_calls') + 'data: [DONE]\n\n');
    } else {
      const result = isGrandchild ? 'DEEP RESULT' : isChild ? 'CHILD RESULT' : 'ROOT RESULT';
      response.end(frame({role: 'assistant', content: result}) + frame({}, 'stop') + 'data: [DONE]\n\n');
    }
  });
  server.listen(socketPath);
  await once(server, 'listening');
  await chmod(socketPath, 0o600);
  try {
    const account = async () => ({loggedIn: true, mode, plan: {key: 'free'}, models: [{id: 'free'}, {id: 'auto'}]});
    controller = new (await import(controllerUrl)).DesktopController({account});
    const sessionId = controller.createSession().id;
    const events = await sendAndSettle(controller, sessionId, 'nested root research');
    assert.equal(controller.getModelPolicy(sessionId).main.model, 'auto');
    assert.equal(events.at(-1).status, 'completed', JSON.stringify(events));
    assert.ok(events.some(({kind, text}) => kind === 'text' && text === 'ROOT RESULT'));
    const tasks = events.filter(({kind, taskGroup}) => kind === 'task' && taskGroup === 'child');
    const running = tasks.filter(({status}) => status === 'running');
    assert.equal(running.length, 2);
    const [child, grandchild] = running;
    assert.equal(child.agentDepth, 1);
    assert.equal(child.parentTaskId, events[0].runId);
    assert.equal(child.parentAgentId, events[0].runId);
    assert.equal(grandchild.agentDepth, 2);
    assert.equal(grandchild.parentTaskId, child.taskId);
    assert.equal(grandchild.parentAgentId, child.taskId);
    const tools = events.filter(({kind, toolName, status}) => kind === 'tool' && toolName === 'delegate_task' && status === 'completed');
    assert.equal(tools.length, 2);
    tools.sort((left, right) => left.agentDepth - right.agentDepth);
    assert.notEqual(tools[0].toolCallId, tools[1].toolCallId);
    assert.equal(tools[0].toolCallId, 'same-pi-call-id');
    assert.ok(tools[1].toolCallId.startsWith(`${child.taskId}:`));
    assert.match(controller.getDetail(sessionId, events[0].runId, tools[0].toolCallId), /CHILD RESULT/);
    assert.match(controller.getDetail(sessionId, events[0].runId, tools[1].toolCallId), /DEEP RESULT/);
    const audit = new DatabaseSync(join(state, 'tasks.sqlite3'), {readOnly: true});
    const columns = audit.prepare('PRAGMA table_info(runs)').all().map(({name}) => name);
    assert.ok(columns.includes('parent_tool_call_id'));
    const childRun = audit.prepare('SELECT parent_run_id, parent_tool_call_id FROM runs WHERE run_id=?').get(child.taskId);
    const grandchildRun = audit.prepare('SELECT parent_run_id, parent_tool_call_id FROM runs WHERE run_id=?').get(grandchild.taskId);
    audit.close();
    assert.deepEqual({...childRun}, {parent_run_id: events[0].runId, parent_tool_call_id: 'same-pi-call-id'});
    assert.deepEqual({...grandchildRun}, {parent_run_id: child.taskId, parent_tool_call_id: 'same-pi-call-id'});
  } finally {
    await controller?.close();
    server.closeAllConnections();
    if (server.listening) await new Promise((resolve) => server.close(resolve));
    if (previousState === undefined) delete process.env.MING_AGENT_STATE_DIR;
    else process.env.MING_AGENT_STATE_DIR = previousState;
    if (previousRuntime === undefined) delete process.env.XDG_RUNTIME_DIR;
    else process.env.XDG_RUNTIME_DIR = previousRuntime;
    await rm(state, {recursive: true, force: true});
    await rm(runtime, {recursive: true, force: true});
  }
});

async function launchWorker(state, preload, text, {messageId, onEvent} = {}) {
  const launcher = fileURLToPath(new URL('../apps/ming-agent/bin/pi', import.meta.url));
  const env = {...process.env, MING_AGENT_STATE_DIR: state, NODE_OPTIONS: `--import=${preload}`,
    MING_SCA_SESSION_URL: 'http://127.0.0.1:11111/v1', MING_SCA_SESSION_KEY: 'fixture-only',
    MING_AGENT_DESKTOP_SESSION: '11111111-1111-1111-1111-111111111111',
    MING_AGENT_DESKTOP_RUN: '22222222-2222-2222-2222-222222222222'};
  const child = spawn(launcher, ['--desktop-worker'], {env});
  let output = '';
  let diagnostics = '';
  let unread = '';
  child.stdout.setEncoding('utf8').on('data', (chunk) => {
    output += chunk;
    unread += chunk;
    const lines = unread.split('\n');
    unread = lines.pop();
    for (const line of lines) {
      if (!line || !onEvent) continue;
      try { onEvent(JSON.parse(line), child); } catch { /* Keep worker diagnostics in the final assertion. */ }
    }
  });
  child.stderr.setEncoding('utf8').on('data', (chunk) => { diagnostics += chunk; });
  child.stdin.write(`${JSON.stringify({type: 'prompt', text, ...(messageId ? {messageId} : {})})}\n`);
  const timer = setTimeout(() => child.kill('SIGKILL'), 10_000);
  try {
    const [code] = await once(child, 'close');
    assert.equal(code, 0, diagnostics || output);
    return output.trim().split('\n').map((line) => JSON.parse(line));
  } finally {
    clearTimeout(timer);
  }
}

async function sendAndSettle(controller, sessionId, text, options = {}, expected = 'completed') {
  const events = [];
  const done = Promise.withResolvers();
  const listener = (event) => {
    if (event.sessionId !== sessionId) return;
    events.push(event);
    if (event.kind === 'end') done.resolve();
  };
  controller.on('event', listener);
  const timeout = setTimeout(() => done.reject(new Error('Pi run did not settle')), 10_000);
  try {
    const {runId} = await controller.send(sessionId, text, options);
    await done.promise;
    assert.ok(events.every((event) => event.runId === runId));
    assert.equal(events.at(-1).status, expected, JSON.stringify(events));
    return events;
  } finally {
    clearTimeout(timeout);
    controller.off('event', listener);
  }
}
