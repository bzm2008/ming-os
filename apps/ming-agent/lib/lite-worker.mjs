import http from 'node:http';
import { once } from 'node:events';
import { randomBytes, timingSafeEqual, randomUUID } from 'node:crypto';
import { createInterface } from 'node:readline';
import { mkdir, realpath, readdir, open, rename, unlink } from 'node:fs/promises';
import { join, resolve, relative, isAbsolute } from 'node:path';
import { createAgentSession, DefaultResourceLoader, ModelRuntime, SessionManager,
  SettingsManager } from '@earendil-works/pi-coding-agent';

const schema = properties => ({type: 'object', properties, required: Object.keys(properties), additionalProperties: false});
const text = value => ({content: [{type: 'text', text: value}]});
const MAX_MODEL_BYTES = 16 * 1024 * 1024;

/** Android owns SCA credentials. Only request-scoped model data crosses this pipe. */
export async function runLiteWorker({workspace = '/workspace', state = '/ming-state', input = process.stdin,
  output = process.stdout} = {}) {
  process.umask(0o077);
  await mkdir(workspace, {recursive: true});
  await mkdir(state, {recursive: true});
  const root = await realpath(workspace);
  const emit = value => output.write(`${JSON.stringify(value)}\n`);
  const requests = new Map();
  const approvals = new Map();
  const key = randomBytes(32).toString('hex');
  let running;
  let session;
  let closed = false;
  let stopping = false;
  const sockets = new Set();
  const server = http.createServer({maxHeaderSize: 8192, requestTimeout: 10_000}, async (req, res) => {
    const auth = Buffer.from(req.headers.authorization || '');
    const expected = Buffer.from(`Bearer ${key}`);
    if (req.method !== 'POST' || req.url !== '/v1/chat/completions' || auth.length !== expected.length ||
        !timingSafeEqual(auth, expected)) {
      res.writeHead(403).end();
      return;
    }
    const id = randomUUID();
    let timer;
    try {
      const chunks = [];
      let size = 0;
      for await (const chunk of req) {
        size += chunk.length;
        if (size > 2 * 1024 * 1024) throw new Error('Model request too large');
        chunks.push(chunk);
      }
      const body = JSON.parse(Buffer.concat(chunks).toString('utf8'));
      const item = {res, bytes: 0};
      requests.set(id, item);
      const done = () => {
        clearTimeout(timer);
        if (requests.delete(id)) emit({kind: 'model-cancel', requestId: id});
      };
      res.once('close', done);
      timer = setTimeout(() => res.destroy(new Error('Model response timeout')), 135_000);
      emit({kind: 'model-request', requestId: id, body});
    } catch {
      clearTimeout(timer);
      requests.delete(id);
      if (!res.headersSent) res.writeHead(502, {'Content-Type': 'application/json'});
      res.end(JSON.stringify({error: {message: '模型通信失败，请核对本轮结果后重试。'}}));
    }
  });
  server.on('connection', socket => { sockets.add(socket); socket.once('close', () => sockets.delete(socket)); });
  server.listen(0, '127.0.0.1');
  await once(server, 'listening');
  const provider = `http://127.0.0.1:${server.address().port}/v1`;
  const lines = createInterface({input, crlfDelay: Infinity});
  async function checkedPath(name, writing = false) {
    if (typeof name !== 'string' || !name || name.length > 512 || name.includes('\0')) throw new Error('文件路径无效');
    const candidate = resolve(root, name);
    const rel = relative(root, candidate);
    if (!rel || isAbsolute(rel) || rel.split('/').some(part => part === '..' || part.startsWith('.'))) {
      throw new Error('只能访问本机会话工作区内的普通文件');
    }
    const actual = await realpath(writing ? resolve(candidate, '..') : candidate);
    const inside = relative(root, actual);
    if (isAbsolute(inside) || inside === '..' || inside.startsWith('../')) throw new Error('文件路径超出工作区');
    return candidate;
  }
  const tools = [{name: 'list_files', label: '查看本机工作文件', description: '列出当前手机工作区中的文件名。',
    parameters: schema({}), async execute() {
      return text(JSON.stringify((await readdir(root, {withFileTypes: true})).filter(entry => !entry.name.startsWith('.'))
        .slice(0, 1000).map(entry => ({name: entry.name, directory: entry.isDirectory()}))));
    }}, {name: 'read_file', label: '读取本机文件', description: '读取手机工作区中的 UTF-8 文本，最多 64 KiB。',
    parameters: schema({path: {type: 'string'}}), async execute(_id, {path}, signal) {
      signal?.throwIfAborted();
      const filename = await checkedPath(path);
      const file = await open(filename, 'r');
      try {
        const info = await file.stat();
        if (!info.isFile() || info.size > 65536) throw new Error('只支持不超过 64 KiB 的文本文件');
        return text(await file.readFile('utf8'));
      } finally { await file.close(); }
    }}, {name: 'write_file', label: '保存本机文件', description: '向手机工作区保存 UTF-8 文本，写入前由用户确认。',
    parameters: schema({path: {type: 'string'}, content: {type: 'string', maxLength: 65536}}),
    async execute(toolCallId, {path, content}, signal) {
      signal?.throwIfAborted();
      if (typeof content !== 'string' || Buffer.byteLength(content) > 65536) throw new Error('文件超过 64 KiB');
      const filename = await checkedPath(path, true);
      const requestId = randomUUID();
      let cancel;
      let timer;
      const result = new Promise((resolveApproval, reject) => {
        cancel = () => { approvals.delete(requestId); reject(new Error('文件保存已取消')); };
        approvals.set(requestId, resolveApproval);
        timer = setTimeout(cancel, 120_000);
      });
      signal?.addEventListener('abort', cancel, {once: true});
      emit({kind: 'approval', requestId, toolCallId, path, size: Buffer.byteLength(content)});
      try {
        if (await result !== true) return text('用户拒绝了文件保存。');
        signal?.throwIfAborted();
        await checkedPath(path, true);
        const temporary = join(resolve(filename, '..'), `.ming-write-${randomUUID()}`);
        try {
          const file = await open(temporary, 'wx', 0o600);
          try { await file.writeFile(content, 'utf8'); await file.sync(); } finally { await file.close(); }
          signal?.throwIfAborted();
          await rename(temporary, filename);
        } finally { await unlink(temporary).catch(error => { if (error.code !== 'ENOENT') throw error; }); }
        return text(`已保存 ${path}`);
      } finally {
        clearTimeout(timer);
        approvals.delete(requestId);
        signal?.removeEventListener('abort', cancel);
      }
    }}];

  async function prompt(command) {
    stopping = false;
    let unsubscribe;
    let outcome;
    try {
      const effort = command.effort ?? 'auto';
      if (!['auto', 'low', 'medium', 'high'].includes(effort)) throw new Error('思考强度无效');
      const modelId = command.model || 'auto';
      if (typeof modelId !== 'string' || !modelId || modelId.length > 256 || /[\x00-\x1f\x7f]/u.test(modelId)) throw new Error('模型选择无效');
      const modelsPath = join(state, 'models.json');
      const modelFile = await open(modelsPath, 'w', 0o600);
      try { await modelFile.writeFile(JSON.stringify({providers: {'ming-sca': {baseUrl: provider,
        api: 'openai-completions', apiKey: key, models: [{id: modelId, name: modelId, input: ['text'],
          contextWindow: 32768, maxTokens: 4096, compat: {supportsDeveloperRole: false, supportsStore: false,
            supportsUsageInStreaming: true}}]}}})); } finally { await modelFile.close(); }
      const modelRuntime = await ModelRuntime.create({modelsPath, authPath: join(state, 'auth.json'), allowModelNetwork: false});
      if (stopping || closed) throw new Error('Cancelled before model startup');
      const model = modelRuntime.getModel('ming-sca', modelId);
      const settings = SettingsManager.inMemory({compaction: {enabled: false}, retry: {enabled: false},
        cacheWarming: 'off', enableInstallTelemetry: false});
      const loader = new DefaultResourceLoader({cwd: root, agentDir: state, settingsManager: settings,
        noExtensions: true, disabledBuiltinExtensions: ['mcp'], noContextFiles: true, noSkills: true,
        noPromptTemplates: true, noThemes: true,
        extensionFactories: [pi => {
          pi.on('before_provider_request', ({payload}) => ({...payload, reasoning_effort: effort}));
        }],
        systemPrompt: '你是手机上的铭荼，运行在 Ming OS Lite。本机工具只能访问本机会话工作区。保存文件需要用户确认。远程主机的历史、工具和文件不可用。说明实际执行结果。'});
      await loader.reload();
      if (stopping || closed) throw new Error('Cancelled before session startup');
      ({session} = await createAgentSession({cwd: root, agentDir: state, modelRuntime, model,
        settingsManager: settings, resourceLoader: loader, noTools: 'builtin', tools: tools.map(tool => tool.name),
        customTools: tools, sessionManager: SessionManager.open(join(state, 'main.jsonl'), state, root), thinkingLevel: 'off'}));
      if (stopping || closed) throw new Error('Cancelled before sending');
      unsubscribe = session.subscribe(event => {
        if (event.type === 'message_update' && event.assistantMessageEvent.type === 'text_delta') {
          emit({kind: 'text', text: event.assistantMessageEvent.delta});
        } else if (event.type === 'tool_execution_start' || event.type === 'tool_execution_end') {
          emit({kind: 'tool', toolCallId: event.toolCallId, toolName: event.toolName,
            status: event.type === 'tool_execution_start' ? 'running' : event.isError ? 'failed' : 'completed'});
        }
      });
      await session.bindExtensions({mode: 'json'});
      await session.prompt(command.text, {source: 'rpc', expandPromptTemplates: false});
      await session.waitForIdle();
      const reply = session.messages.findLast(message => message.role === 'assistant');
      const failed = reply?.stopReason === 'error';
      outcome = {kind: 'end', status: stopping ? 'stopped' : failed ? 'failed' : 'completed',
        ...(failed ? {detail: '模型请求未完成，请检查账户、用量和网络。'} : {})};
    } catch {
      outcome = {kind: 'end', status: stopping ? 'stopped' : 'failed', detail: '本机 Pi 未能完成本轮，请检查运行记录后重试。'};
    } finally {
      unsubscribe?.();
      session?.dispose();
      session = undefined;
      running = undefined;
    }
    emit(outcome);
  }
  const abort = async (shutdown = false) => {
    if (shutdown) closed = true;
    stopping = true;
    for (const resolveApproval of approvals.values()) resolveApproval(false);
    approvals.clear();
    await session?.abort();
    for (const {res} of requests.values()) res.destroy();
  };
  lines.on('close', () => { void abort(true); });
  emit({kind: 'ready', platform: process.platform, arch: process.arch});
  try {
    for await (const line of lines) {
      if (line.length > 3 * 1024 * 1024) continue;
      let command;
      try { command = JSON.parse(line); } catch { continue; }
      if (command.type === 'abort') { await abort(); continue; }
      if (command.type === 'approval-result') { approvals.get(command.requestId)?.(command.allowed === true); continue; }
      if (command.type === 'model-start') {
        const item = requests.get(command.requestId);
        if (item && Number.isInteger(command.status) && command.status >= 200 && command.status <= 599 &&
            /^(application\/json|text\/event-stream)(;|$)/iu.test(command.contentType || '')) {
          item.res.writeHead(command.status, {'Content-Type': command.contentType, 'Cache-Control': 'no-store'});
        }
      } else if (command.type === 'model-data') {
        const item = requests.get(command.requestId);
        if (item && item.res.headersSent && typeof command.data === 'string' && command.data.length <= 100_000) {
          const bytes = Buffer.from(command.data, 'base64');
          item.bytes += bytes.length;
          if (item.bytes > MAX_MODEL_BYTES || item.res.writableLength > 1024 * 1024) item.res.destroy();
          else item.res.write(bytes);
        }
      } else if (command.type === 'model-end') {
        const item = requests.get(command.requestId);
        if (item) {
          if (command.error || !item.res.headersSent) item.res.destroy();
          else item.res.end();
        }
      } else if (command.type === 'prompt' && !running && !closed && typeof command.text === 'string' &&
          command.text.trim() && command.text.length <= 16000) running = prompt(command);
    }
    await running;
  } finally {
    await abort(true);
    server.close();
    for (const socket of sockets) socket.destroy();
    lines.close();
  }
}
