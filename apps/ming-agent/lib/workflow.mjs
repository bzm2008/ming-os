/** Local-only desktop coordinator. No remote workspace route or model tool dispatch. */
import { spawn } from 'node:child_process';
import { createHash, randomUUID } from 'node:crypto';
import { constants, fstatSync, readSync, closeSync } from 'node:fs';
import { open, link, unlink, realpath, lstat, access } from 'node:fs/promises';
import { dirname, join, isAbsolute, basename } from 'node:path';
import { fileURLToPath } from 'node:url';
import { callPapyrus } from './papyrus.mjs';
import { permissionDecision } from './permissions.mjs';
import { getAccountState, summarizeCitation } from './sca-account.mjs';

const hash = bytes => createHash('sha256').update(bytes).digest('hex');
const exact = (object, keys) => object && typeof object === 'object' && !Array.isArray(object) &&
  Object.keys(object).length === keys.length && keys.every(k => Object.hasOwn(object, k));
class Refusal extends Error {}
function check(value, message = '请求无效，请重新预览。') {
  if (!value) throw new Refusal(message);
}
const text = (s, n) => typeof s === 'string' && s.trim() && s.length <= n*2 && [...s].length <= n &&
  !/[\p{Cs}\u0000-\u0008\u000b\u000c\u000e-\u001f\u007f-\u009f\u202a-\u202e\u2066-\u2069]/u.test(s);
const line = value => value.trim().replace(/\s+/gu, ' ');
const cut = (s, n) => [...s].slice(0, n).join('');

export function citationRecord(record) {
  check(exact(record, ['schema','source','quote']) && record.schema === 'os.ming.browser.citation.v1');
  const {source, quote} = record;
  check(exact(source, ['title','url']) && exact(quote, ['text','truncated']) &&
    text(source.title, 300) && text(quote.text, 2000) && typeof quote.truncated === 'boolean');
  check(typeof source.url === 'string' && source.url.length <= 1200 && /^https:\/\/[a-z0-9.-]+\//u.test(source.url) &&
    !/[^!-~]|[<>"\\?#|]/u.test(source.url));
  const url = new URL(source.url);
  const parts = url.hostname.split('.');
  check(url.href === source.url && parts.length >= 2 && url.hostname.length <= 253 &&
    parts.every(label => /^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$/u.test(label)) &&
    /^[a-z][a-z0-9-]{1,62}$/u.test(parts.at(-1)) &&
    !['localhost','local','internal','test','invalid','example','onion','lan','home'].includes(parts.at(-1)));
  return {schema: record.schema, source: {title: source.title, url: url.href},
    quote: {text: quote.text.replace(/\r\n?/gu, '\n'), truncated: quote.truncated}};
}

// A fresh Linux process accepts only the anonymous, bounded descriptor from the browser.
// Re-entry uses Electron's existing local primary-instance channel, never argv or files.
export function receiveCitation(fd = 0) {
  try {
    const info = fstatSync(fd);
    check(info.isFile() && info.nlink === 0 && info.uid === process.getuid() && info.size > 0 && info.size <= 32768);
    const bytes = Buffer.alloc(info.size);
    check(readSync(fd, bytes, 0, bytes.length, 0) === bytes.length);
    return citationRecord(JSON.parse(new TextDecoder('utf-8', {fatal:true}).decode(bytes)));
  } finally {
    try { closeSync(fd); } catch {}
  }
}

function terms(s) {
  const tokens = s.toLowerCase().match(/[a-z0-9]{2,}|[\p{Script=Han}]{2,}/gu) || [];
  return new Set(tokens.flatMap(t => /^[a-z0-9]/u.test(t) ? [t] :
    [...t].slice(1).map((_, i) => t.slice(i, i+2))));
}

export function extract(record) {
  const {source, quote} = citationRecord(record);
  const title = line(source.title);
  const sentences = [...new Set(quote.text.split(/(?<=[。！？!?])|(?<=\.)\s+|\n+/u).map(line).filter(Boolean))];
  const weights = new Map([...terms(title)].map(t => [t, 3]));
  const ranked = sentences.map((sentence, index) => {
    const words = terms(sentence);
    for (const word of words) weights.set(word, (weights.get(word) || 0) + 1);
    return {sentence, index, words};
  });
  for (const item of ranked) {
    item.score = [...item.words].reduce((sum,t) => sum + weights.get(t) - 1, 0) /
      Math.sqrt(item.words.size || 1) + 1/(item.index+1);
  }
  const points = ranked.sort((a,b) => b.score - a.score).slice(0, 4).sort((a,b) => a.index - b.index)
    .map(item => [...item.sentence].length > 240 ? cut(item.sentence,239) + '…' : item.sentence);
  return {topic: cut(title, 92), points};
}

export function documentPlan(record, summary = extract(record), provider = 'offline') {
  const {source, quote} = citationRecord(record);
  check(exact(summary, ['topic','points']) && text(summary.topic, 92) && Array.isArray(summary.points) &&
    summary.points.length > 0 && summary.points.length <= 5 && summary.points.every(p => text(p, 300)),
    '未收到有效要点，仍可使用本机摘录。');
  const blocks = [];
  const add = (style, text) => blocks.push({style, text});
  add('heading', provider === 'offline' ? '要点 · 本机原句提取' : '要点 · Scallion 生成，请核对');
  summary.points.forEach((p,i) => add('paragraph', (i+1) + '. ' + line(p)));
  add('heading', quote.truncated ? '选区原文 · 已截断至 2000 字' : '选区原文');
  add('paragraph', quote.text);
  add('heading','来源');
  add('paragraph',line(source.title));
  add('paragraph',source.url);
  return {kind:'docx', title:line(summary.topic), data:{blocks}};
}

export function localIntent(input) {
  check(exact(input, ['action','query','name']) && ['files','search','playlist'].includes(input.action));
  check(text(input.query, 150) && input.query.length <= 150 && !/[\p{Cc}\p{Cf}]/u.test(input.query),
    '请输入不超过 150 字的查找内容。');
  let query = input.query.trim();
  check(!query.startsWith('-') && !/^(?:https?:|file:|\/|~\/)/iu.test(query), '请提供查找关键词，不要输入路径或网址。');
  if (input.action === 'files') {
    query = query.replace(/^(?:请)?(?:帮我)?(?:找一下|找找|查找|搜索|找出|找)(?:一下)?(?:文件名包含|名为|叫做|叫)?\s*/u,'')
      .replace(/(?:的文件|的文档|这个文件)$/u,'').replace(/^[“「《"]|[”」》"]$/gu,'').trim();
    check(query && !query.startsWith('-'), '请填写文件关键词。');
    return {action:'files',query};
  }
  const request = {version:1, action:input.action, query};
  if (input.action === 'playlist') {
    check(text(input.name, 40) && input.name.length <= 40 && !/[\p{Cc}\p{Cf}]/u.test(input.name), '请填写不超过 40 字的歌单名称。');
    request.name = input.name.trim();
  }
  return request;
}

function environment() {
  const env = {PATH:'/usr/local/bin:/usr/bin:/bin'};
  for (const k of ['HOME','LANG','LC_ALL','LC_CTYPE','DISPLAY','WAYLAND_DISPLAY','XAUTHORITY','XDG_RUNTIME_DIR',
    'DBUS_SESSION_BUS_ADDRESS','XDG_DATA_HOME','XDG_CONFIG_HOME','XDG_CACHE_HOME','XDG_CURRENT_DESKTOP',
    'XMODIFIERS','GTK_IM_MODULE','QT_IM_MODULE']) if (process.env[k]) env[k] = process.env[k];
  return env;
}

export function localLaunch(plan, run = spawn) {
  const file = plan.action === 'files';
  const [command, args] = file ? ['/usr/local/bin/ming-search', ['--query',plan.query]] :
    ['/usr/bin/ming-music', ['--preview-json',JSON.stringify(plan)]];
  return launch(command, args, run);
}

function launch(command, args, run = spawn) {
  return new Promise((resolve,reject) => {
    const proc = run(command,args,{env:environment(), detached:true, stdio:'ignore'});
    proc.once('error',reject);
    proc.once('spawn',() => {proc.unref(); resolve();});
  });
}

function filePermission(details, signal) {
  return new Promise(resolve => {
    const script = fileURLToPath(new URL('./workflow-policy.py',import.meta.url));
    const proc = spawn('/usr/bin/python3',['-I','-B',script], {
      env:environment(), signal, timeout:122000, stdio:['pipe','pipe','ignore'],
    });
    let answer = '';
    proc.on('error', () => resolve(false));
    proc.stdin.on('error', () => resolve(false));
    proc.stdout.on('data', chunk => {if (answer.length < 16) answer += chunk;});
    proc.on('close', code => resolve(!signal.aborted && code === 0 && answer === 'allowed\n'));
    proc.stdin.end(JSON.stringify(details));
  });
}

async function verifySaved(item) {
  const fd = await open(item.path, constants.O_RDONLY | constants.O_NOFOLLOW | constants.O_NONBLOCK);
  try {
    const info = await fd.stat();
    check(info.isFile() && info.uid === process.getuid() && info.size === item.bytes &&
      info.dev === item.dev && info.ino === item.ino && hash(await fd.readFile()) === item.sha256,
      '文档已移动或修改，无法继续这次操作。');
  } finally { await fd.close(); }
}

export async function publish(path, result, signal) {
  check(isAbsolute(path) && path.toLowerCase().endsWith('.docx') && path.length <= 2048 &&
    !/[\p{Cc}\p{Cf}]/u.test(path), '请选择新的 DOCX 文件名。');
  const directory = dirname(path);
  check(await realpath(directory) === directory, '请选择真实目录，不支持符号链接。');
  const folder = await open(directory, constants.O_DIRECTORY | constants.O_NOFOLLOW);
  try {
    const stamp = await folder.stat();
    const same = async () => {
      const current = await lstat(directory);
      check(current.dev === stamp.dev && current.ino === stamp.ino, '保存目录已变化。');
    };
    const base = process.platform === 'linux' ? '/proc/self/fd/' + folder.fd : directory;
    const tmp = join(base,'.ming-document-' + randomUUID());
    const file = await open(tmp,'wx',0o600);
    try {
      await file.writeFile(result.buffer);
      await file.sync();
      const meta = await file.stat();
      const item = {path, dev:meta.dev, ino:meta.ino, bytes:result.bytes, sha256:result.sha256};
      await same();
      signal.throwIfAborted();
      await link(tmp,join(base,basename(path)));
      await verifySaved(item);
      return item;
    } finally {
      await file.close();
      await unlink(tmp);
    }
  } finally { await folder.close(); }
}

function validateOutput(value) {
  check(value?.kind === 'docx' && typeof value.content === 'string' && value.content.length < 480000);
  const buffer = Buffer.from(value.content, 'base64');
  check(buffer.length === value.bytes && buffer.length <= 350000 && buffer.subarray(0,4).equals(Buffer.from('504b0304','hex')) &&
    hash(buffer) === value.sha256, 'Papyrus 输出校验未通过。');
  return {buffer, bytes:value.bytes, sha256:value.sha256};
}

export function workflowDesk(hooks) {
  const {changed, choosePath, confirmCloud, confirmUndo, trash, openDocument = path =>
    launch('/usr/bin/papyrus-workbench', ['ui','--open',path]),
    authorize = permissionDecision, permitFile = filePermission, render = callPapyrus,
    start = localLaunch, account = getAccountState, summarize = summarizeCitation,
    ready = async () => {await access('/usr/bin/papyrus-workbench', constants.X_OK);}} = hooks;
  const tasks = new Map();
  let pending;
  function prune() {
    const now = Date.now();
    for (const [key, task] of tasks) if (task.until < now && task !== pending) tasks.delete(key);
  }
  function snapshot() {
    prune();
    return [...tasks.values()].map(({id, phase, plan, note, saved, provider, type}) =>
      ({id,phase,plan,note,provider,type, filename:saved && basename(saved.path)}));
  }
  function update(task, phase, note) {
    task.phase = phase;
    task.note = note;
    changed();
  }
  function add(type, plan, record) {
    prune();
    check(tasks.size < 8, '请先移除已完成或不再需要的任务。');
    const id = randomUUID();
    tasks.set(id, {type,id,record,plan,provider:'offline',phase:'review',note:'请核对以下内容。',until:Date.now()+900000});
    changed(id);
    return id;
  }
  async function execute(task, action, signal) {
    if (action === 'cloud') {
      const state = await account();
      check(state.loggedIn && /^[a-f0-9]{64}$/u.test(state.revision), '请先在系统设置登录 Scallion。');
      signal.throwIfAborted();
      check(await confirmCloud(task.record), '已取消，没有发送。');
      signal.throwIfAborted();
      check((await account()).revision === state.revision, '账户已改变，没有发送。');
      signal.throwIfAborted();
      update(task,'busy','等待 Scallion 返回要点…');
      const result = await summarize(task.record, state.revision, signal);
      check((await account()).revision === state.revision, '账户已改变，未使用回答。');
      signal.throwIfAborted();
      task.plan = documentPlan(task.record, result, 'cloud');
      task.provider = 'cloud';
      update(task,'review','请逐条核对生成内容和出处。');
    } else if (action === 'save') {
      await ready();
      signal.throwIfAborted();
      const path = await choosePath();
      check(path, '已取消选址，没有保存。');
      signal.throwIfAborted();
      check(path.toLowerCase().endsWith('.docx') && isAbsolute(path), '请选择 DOCX 文件。');
      update(task,'busy','等待系统批准生成文档…');
      const auth = await authorize('document.create', {title:'铭荼 · 网页整理',kind:'docx',
        sha256:hash(JSON.stringify(task.plan))},'/',signal);
      check(auth === 'allowed','未获准生成文档。');
      signal.throwIfAborted();
      const output = validateOutput(await render('render-docx',task.plan,signal));
      signal.throwIfAborted();
      update(task,'busy','已回读文档，等待系统核对目标文件…');
      check(await permitFile({operation:'file.write', path, bytes:output.bytes, sha256:output.sha256},signal),
        '未获准写入指定位置。');
      signal.throwIfAborted();
      update(task,'committing','正在另存新文件…');
      task.saved = await publish(path,output,signal);
      task.until = Date.now()+1800000;
      update(task,'saved','文件已保存并核对，可在 Papyrus 中编辑独立副本。');
    } else if (action === 'undo' || action === 'open') {
      const {path,bytes,sha256} = task.saved;
      await verifySaved(task.saved);
      signal.throwIfAborted();
      if (action === 'open') {
        await openDocument(path);
        update(task,'saved','已请求 Papyrus 打开编辑副本。');
      } else {
        check(await confirmUndo(path), '已保留原文件。');
        signal.throwIfAborted();
        check(await permitFile({operation:'file.delete',path,bytes,sha256}, signal), '未获准移入回收站。');
        await verifySaved(task.saved);
        signal.throwIfAborted();
        update(task,'committing','正在移入回收站…');
        await trash(path);
        delete task.saved;
        update(task,'review','已移入回收站，可重新另存。其他副本未变动。');
      }
    } else {
      signal.throwIfAborted();
      update(task,'committing','正在打开本机应用…');
      await start(task.plan);
      update(task,'sent',task.type === 'files' ? '已请求智能搜索显示匹配项。' :
        '已请求听岚显示预览。请在播放器核对曲目、确认或撤销歌单。');
    }
  }
  return {
    snapshot,
    incoming(value) {
      const record = citationRecord(value);
      return add('docx',documentPlan(record),record);
    },
    prepare(input) {
      const plan = localIntent(input);
      return add(plan.action, plan);
    },
    async run(id, action) {
      prune();
      const task = tasks.get(id);
      check(task,'任务已过期，请重新预览。');
      if (action === 'cancel') {
        check(task.phase !== 'committing','已进入写入阶段，请等待结果。');
        task.control?.abort();
        tasks.delete(id);
        changed();
        return;
      }
      check(!pending,'请先完成当前操作。');
      const actions = task.type !== 'docx' ? ['launch'] :
        (task.saved ? ['undo','open'] : ['save','cloud','offline']);
      check(actions.includes(action));
      if (action === 'offline') {
        task.plan = documentPlan(task.record);
        task.provider = 'offline';
        update(task,'review','已恢复本机提取结果。');
        return;
      }
      const control = new AbortController();
      task.control = control;
      pending = task;
      update(task,'busy','正在核对操作…');
      try {
        await execute(task,action,control.signal);
      } catch (e) {
        if (tasks.has(id)) update(task,task.saved ? 'saved' : 'review',
          e instanceof Refusal ? e.message : e?.code === 'EEXIST' ? '已有同名文件，请选择其他名称。' :
          e?.code === 'ENOENT' ? '未找到目标应用、文件或目录。请检查安装和保存位置。' :
          action === 'cloud' ? '未能联网整理，保留当前预览，可改用本机提取。' :
          '操作没有完成，请检查应用、文件和权限后重试。');
      } finally {
        pending = undefined;
        delete task.control;
        changed();
      }
    },
    close() {
      if (pending?.phase !== 'committing') pending?.control?.abort();
      tasks.clear();
    },
  };
}
