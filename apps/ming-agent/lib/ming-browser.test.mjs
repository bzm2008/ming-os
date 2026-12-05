import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import { EventEmitter, once } from 'node:events';
import { mkdtemp, rm, stat } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { setTimeout as delay } from 'node:timers/promises';
import { PassThrough } from 'node:stream';
import test from 'node:test';
import { browserToolNames, callBrowser, canUseBrowser } from './ming-browser.mjs';
import { registerBrowserTools } from './browser-tools.mjs';

const schema = 'os.ming.browser.v1';
function childWithReply(reply, code, check) {
  return (file, args, options) => {
    const child = new EventEmitter();
    child.stdin = new PassThrough();
    child.stdout = new PassThrough();
    child.kill = () => {};
    let input = '';
    child.stdin.on('data', bytes => { input += bytes; });
    child.stdin.on('finish', () => {
      check(file, args, options, input);
      child.stdout.write(JSON.stringify(reply));
      child.emit('close', code);
    });
    return child;
  };
}

test('launch is a typed request to a fixed executable with no model credentials', async () => {
  const url = 'https://www.debian.org/';
  const reply = {schema, ok:true, result:{launch_requested:true, url}};
  assert.deepEqual(await callBrowser('open-link', url, undefined, childWithReply(reply,0,
    (file, args, options, input) => {
      assert.equal(file, '/usr/bin/ming-browserctl');
      assert.deepEqual(args, ['open-link']);
      assert.deepEqual(JSON.parse(input), {schema,url});
      assert.equal(options.env.MING_SCA_SESSION_KEY, undefined);
      assert.equal(options.env.SILICONFLOW_API_KEY, undefined);
    })),reply);
});

test('refuses arbitrary actions, keeps user refusal, and fails closed on schema mismatch', async () => {
  const nope = () => assert.fail('must not spawn');
  assert.equal((await callBrowser('eval', 'script', undefined, nope)).error,'invalid_request');
  assert.equal((await callBrowser('open-link', 'x'.repeat(1201), undefined, nope)).error,'invalid_request');
  const decline = {schema,ok:false,error:'user_declined'};
  assert.deepEqual(await callBrowser('open-link','https://www.debian.org/',undefined,childWithReply(decline,2,()=>{})),decline);
  assert.equal((await callBrowser('capabilities',undefined,undefined,childWithReply(
    {schema:'v2',ok:true,result:{}},0,()=>{}))).error,'invalid_response');
});

test('desktop-only availability and native tool registrations are explicit', async () => {
  const access = file => assert.equal(file,'/usr/bin/ming-browserctl');
  assert.equal(canUseBrowser({}, access), false);
  assert.equal(canUseBrowser({DISPLAY:':1',MING_AGENT_DESKTOP_SOURCE:'external'}, access), false);
  if (process.platform === 'linux') assert.equal(canUseBrowser({DISPLAY:':1'}, access), true);
  const seen = [];
  registerBrowserTools({registerTool: tool => seen.push(tool)}, async (command, input) => ({command,input}));
  assert.deepEqual(seen.map(tool=>tool.name),browserToolNames);
  assert.deepEqual((await seen[1].execute('1',{url:'https://www.debian.org/'})).details,
    {command:'open-link',input:'https://www.debian.org/'});
});

test('cancelling an in-flight approval stops the local child', async () => {
  let stopped = false;
  const child = new EventEmitter();
  child.stdin = new PassThrough();
  child.stdout = new PassThrough();
  child.kill = () => { stopped = true; };
  const controller = new AbortController();
  const result = callBrowser('open-link','https://www.debian.org/',controller.signal,()=>child);
  controller.abort();
  assert.equal((await result).error,'cancelled');
  assert.equal(stopped,true);
});

test('briefing is discoverable, launches exactly one fixed command and binds the response to the proposed URLs', async () => {
  const input = ['https://Example.com', 'https://www.debian.org/releases/'];
  const result = {launch_requested:true, urls:['https://example.com/', input[1]]};
  const reply = {schema, ok:true, result};
  const run = childWithReply(reply,0,(file, args, options, body) => {
    assert.equal(file,'/usr/bin/ming-browserctl');
    assert.deepEqual(args,['open-briefing']);
    assert.deepEqual(JSON.parse(body),{schema,urls:input});
    assert.equal(options.detached,true);
  });
  assert.deepEqual(await callBrowser('open-briefing',input,undefined,run),reply);
  const unexpected = {schema,ok:true,result:{...result,urls:[...result.urls].reverse()}};
  assert.equal((await callBrowser('open-briefing',input,undefined,
    childWithReply(unexpected,0,()=>{}))).error,'invalid_response');
  const decline = {schema,ok:false,error:'user_declined'};
  assert.deepEqual(await callBrowser('open-briefing',input,undefined,childWithReply(decline,2,()=>{})),decline);

  const seen = [];
  registerBrowserTools({registerTool: tool => seen.push(tool)}, async (command, input) => ({command,input}));
  const tool = seen.find(tool => tool.name === 'browser_open_briefing');
  assert.equal(tool.executionMode,'sequential');
  assert.deepEqual((await tool.execute('3',{urls:input})).details,{command:'open-briefing',input});
});

test('briefing is bounded and pre-cancelled requests never spawn an approval dialog', async () => {
  const noStart = () => assert.fail('must not execute');
  const urls = ['https://example.com/', 'https://example.org/'];
  for (const invalid of [urls.slice(0,1), [...urls, ...urls, ...urls], [undefined, urls[0]], ['x'.repeat(257), urls[0]]]) {
    assert.equal((await callBrowser('open-briefing',invalid,undefined,noStart)).error,'invalid_request');
  }
  const controller = new AbortController();
  controller.abort();
  assert.equal((await callBrowser('open-briefing',urls,controller.signal,noStart)).error,'cancelled');
});

test('cancelling a running briefing interrupts its descendant approval process', {
  skip:process.platform !== 'linux', timeout:7_000,
}, async () => {
  const scratch = await mkdtemp(join(tmpdir(),'ming-browser-cancel-'));
  const ready = join(scratch,'dialog-showing');
  const action = join(scratch,'would-launch');
  const closed = join(scratch,'dialog-stopped');
  const dialog = `
    const fs = require('node:fs');
    const [ready, action, closed] = process.argv.slice(1);
    process.on('SIGTERM', () => { fs.writeFileSync(closed, 'stopped'); process.exit(0); });
    fs.writeFileSync(ready,'shown');
    setTimeout(() => fs.writeFileSync(action,'not allowed'),5000);
  `;
  const approvalHost = `
    require('node:child_process').spawn(process.execPath,['-e',${JSON.stringify(dialog)},...process.argv.slice(1)],{stdio:'ignore'});
    process.stdin.resume();
  `;
  const controller = new AbortController();
  let child;
  const result = callBrowser('open-briefing',['https://example.com','https://example.org'],controller.signal,
    (_file,_args,options) => (child=spawn(process.execPath,['-e',approvalHost,ready,action,closed],options)));
  async function waitFor(path) {
    for (let tries = 0; tries < 100; tries++) {
      try { if ((await stat(path)).isFile()) return true; } catch {}
      await delay(20);
    }
    return false;
  }
  try {
    const finished = once(child,'close');
    assert.equal(await waitFor(ready),true,'synthetic approval must be visible before cancellation');
    controller.abort();
    assert.equal((await result).error,'cancelled');
    await finished;
    assert.equal(await waitFor(closed),true,'descendant approval process received the cancellation');
    await assert.rejects(stat(action),{code:'ENOENT'});
  } finally {
    controller.abort();
    await rm(scratch,{recursive:true,force:true});
  }
});

test('visible search uses a fixed local tool, validates its reply, and does not return provider results', async () => {
  const query = 'Ming OS 轻量桌面 + Debian & Firefox';
  const result = {search_requested:true, destination:'firefox_default_search_engine'};
  const reply = {schema, ok:true, result};
  assert.deepEqual(await callBrowser('search-web',query,undefined,childWithReply(reply,0,(file,args,opts,body)=>{
    assert.equal(file,'/usr/bin/ming-browserctl');
    assert.deepEqual(args,['search-web']);
    assert.deepEqual(JSON.parse(body),{schema,query});
    assert.equal(opts.env.MING_SCA_SESSION_KEY,undefined);
  })),reply);
  for (const unexpected of [{...result, destination:'unknown'}, {...result, results:['extra data']}]) {
    assert.equal((await callBrowser('search-web',query,undefined,
      childWithReply({schema,ok:true,result:unexpected},0,()=>{}))).error,'invalid_response');
  }
  const decline = {schema,ok:false,error:'user_declined'};
  assert.deepEqual(await callBrowser('search-web',query,undefined,childWithReply(decline,2,()=>{})),decline);
  const seen = [];
  registerBrowserTools({registerTool: tool => seen.push(tool)}, async (command, input) => ({command,input}));
  const tool = seen.find(tool => tool.name === 'browser_search_web');
  assert.equal(tool.executionMode,'sequential');
  assert.deepEqual((await tool.execute('3',{query})).details,{command:'search-web',input:query});
});

test('invalid or pre-cancelled searches never spawn the approval host', async () => {
  const noRun = () => assert.fail('must not start');
  for (const query of [undefined, ' ', ' --new-tab', '显\u202e示', '搜索\n内容', 'a'.repeat(257)]) {
    assert.equal((await callBrowser('search-web',query,undefined,noRun)).error,'invalid_search_query');
  }
  const controller = new AbortController();
  controller.abort();
  assert.equal((await callBrowser('search-web','检索 Firefox',controller.signal,noRun)).error,'cancelled');
});
