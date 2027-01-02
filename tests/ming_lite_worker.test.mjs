import { test } from 'node:test';
import assert from 'node:assert/strict';
import { mkdtemp, readFile, rm, mkdir, symlink, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { spawn } from 'node:child_process';
import { createInterface } from 'node:readline';

const worker = new URL('../apps/ming-agent/lib/lite-worker.mjs', import.meta.url).href;

async function runTask(directory, prompt, respond, allowed = true) {
  const child = spawn(process.execPath, ['--input-type=module', '-e',
    `import {runLiteWorker} from ${JSON.stringify(worker)}; await runLiteWorker(${JSON.stringify({
      workspace: join(directory, 'workspace'), state: join(directory, 'state')})});`], {stdio: ['pipe', 'pipe', 'pipe']});
  const events = [];
  let error = '';
  child.stderr.on('data', bytes => { error += bytes; });
  const send = message => child.stdin.write(`${JSON.stringify(message)}\n`);
  const timer = setTimeout(() => child.kill('SIGKILL'), 30_000);
  try {
    for await (const line of createInterface({input: child.stdout})) {
      const event = JSON.parse(line);
      events.push(event);
      if (event.kind === 'ready') send({type: 'prompt', text: prompt, effort: 'medium'});
      if (event.kind === 'model-request') {
        send({type: 'model-start', requestId: event.requestId, status: 200, contentType: 'text/event-stream'});
        const chunks = respond(event.body);
        const body = chunks.map(chunk => `data: ${JSON.stringify({id: 'test', object: 'chat.completion.chunk',
          created: 0, model: 'auto', choices: [{index: 0, ...chunk}]})}\n\n`).join('') + 'data: [DONE]\n\n';
        // Deliberately split UTF-8 bytes across transport frames.
        const bytes = Buffer.from(body);
        for (let i = 0; i < bytes.length; i += 7) send({type: 'model-data', requestId: event.requestId,
          data: bytes.subarray(i, i + 7).toString('base64')});
        send({type: 'model-end', requestId: event.requestId});
      }
      if (event.kind === 'approval') send({type: 'approval-result', requestId: event.requestId, allowed});
      if (event.kind === 'end') { child.stdin.end(); break; }
    }
  } finally { clearTimeout(timer); child.kill(); }
  assert.equal(events.find(event => event.kind === 'end')?.status, 'completed', JSON.stringify({events, error}));
  return events;
}

for (const allowed of [true, false]) test(`Lite real Pi tool loop, file approval ${allowed}`, async () => {
  const directory = await mkdtemp(join(tmpdir(), 'ming-lite-worker-'));
  let requests = 0;
  try {
    const events = await runTask(directory, '保存笔记', body => {
      requests++;
      assert.equal(body.reasoning_effort, 'medium');
      assert.ok(body.tools.some(tool => tool.function.name === 'write_file'));
      if (!body.messages.some(message => message.role === 'tool')) return [
        {delta: {role: 'assistant', tool_calls: [{index: 0, id: 'call-1', type: 'function',
          function: {name: 'write_file', arguments: '{"path":"note.txt",'}}]}},
        {delta: {tool_calls: [{index: 0, function: {arguments: '"content":"你好，手机本机"}'}}]}},
        {delta: {}, finish_reason: 'tool_calls'},
      ];
      const result = body.messages.findLast(message => message.role === 'tool');
      assert.match(result.content, allowed ? /已保存/ : /拒绝/);
      return [{delta: {role: 'assistant', content: allowed ? '已保存笔记。' : '已取消保存。'}}, {delta: {}, finish_reason: 'stop'}];
    }, allowed);
    assert.equal(requests, 2);
    assert.equal(events.filter(event => event.kind === 'approval').length, 1);
    if (allowed) assert.equal(await readFile(join(directory, 'workspace/note.txt'), 'utf8'), '你好，手机本机');
    else await assert.rejects(readFile(join(directory, 'workspace/note.txt')), {code: 'ENOENT'});
    const session = await readFile(join(directory, 'state/main.jsonl'), 'utf8');
    assert.match(session, /toolResult/);
    assert.match(session, /保存笔记/);
  } finally { await rm(directory, {recursive: true, force: true}); }
});

for (const [name, tool, path] of [
  ['parent traversal', 'write_file', '../outside.txt'],
  ['private state', 'read_file', '../state/main.jsonl'],
  ['read symlink', 'read_file', 'outside-link/secret.txt'],
  ['write symlink', 'write_file', 'outside-link/secret.txt'],
]) test(`Lite refuses ${name} before approval`, async () => {
  const directory = await mkdtemp(join(tmpdir(), 'ming-lite-path-'));
  try {
    await mkdir(join(directory, 'workspace'));
    await mkdir(join(directory, 'outside'));
    await writeFile(join(directory, 'outside/secret.txt'), 'private value');
    await symlink(join(directory, 'outside'), join(directory, 'workspace/outside-link'));
    const events = await runTask(directory, '检查工作文件', body => {
      const result = body.messages.findLast(message => message.role === 'tool');
      if (!result) return [{delta: {role: 'assistant', tool_calls: [{index: 0, id: 'bad-path', type: 'function',
        function: {name: tool, arguments: JSON.stringify({path, ...(tool === 'write_file' ? {content: 'overwrite'} : {})})}}]}},
        {delta: {}, finish_reason: 'tool_calls'}];
      assert.match(result.content, /工作区/);
      assert.doesNotMatch(result.content, /private value/);
      return [{delta: {content: '路径已拒绝。'}}, {delta: {}, finish_reason: 'stop'}];
    });
    assert.equal(events.some(event => event.kind === 'approval'), false);
    assert.equal(await readFile(join(directory, 'outside/secret.txt'), 'utf8'), 'private value');
  } finally { await rm(directory, {recursive: true, force: true}); }
});

for (const interruption of ['abort', 'disconnect']) test(`Lite recovers after model ${interruption}`, async () => {
  const directory = await mkdtemp(join(tmpdir(), 'ming-lite-abort-'));
  const child = spawn(process.execPath, ['--input-type=module', '-e',
    `import {runLiteWorker} from ${JSON.stringify(worker)}; await runLiteWorker(${JSON.stringify({
      workspace: join(directory, 'workspace'), state: join(directory, 'state')})});`]);
  const send = message => child.stdin.write(`${JSON.stringify(message)}\n`);
  let ends = 0;
  let requests = 0;
  let activeRequest;
  const timer = setTimeout(() => child.kill('SIGKILL'), 15000);
  try {
    for await (const line of createInterface({input: child.stdout})) {
      const event = JSON.parse(line);
      if (event.kind === 'ready') send({type: 'prompt', text: '开始'});
      if (event.kind === 'model-request') {
        activeRequest = event.requestId;
        requests++;
        send({type: 'model-start', requestId: event.requestId, status: 200, contentType: 'text/event-stream'});
        const body = `data: ${JSON.stringify({id: 'stream', object: 'chat.completion.chunk', model: 'auto',
          choices: [{index: 0, delta: {role: 'assistant', content: ends ? '继续成功' : '部分回复'}}]})}\n\n`;
        send({type: 'model-data', requestId: event.requestId, data: Buffer.from(body).toString('base64')});
        if (ends) {
          const finish = {id: 'stream', object: 'chat.completion.chunk', model: 'auto',
            choices: [{index: 0, delta: {}, finish_reason: 'stop'}]};
          send({type: 'model-data', requestId: event.requestId,
            data: Buffer.from(`data: ${JSON.stringify(finish)}\n\n`).toString('base64')});
          send({type: 'model-data', requestId: event.requestId, data: Buffer.from('data: [DONE]\n\n').toString('base64')});
          send({type: 'model-end', requestId: event.requestId});
        }
      }
      if (event.kind === 'text' && ends === 0) {
        if (interruption === 'abort') send({type: 'abort'});
        else send({type: 'model-end', requestId: activeRequest, error: true});
      }
      if (event.kind === 'end') {
        assert.equal(event.status, ends ? 'completed' : interruption === 'abort' ? 'stopped' : 'failed');
        ends++;
        if (ends === 2) break;
        send({type: 'prompt', text: '继续'});
      }
    }
    assert.equal(ends, 2);
    assert.equal(requests, 2);
  } finally {
    clearTimeout(timer);
    child.kill();
    await rm(directory, {recursive: true, force: true});
  }
});
