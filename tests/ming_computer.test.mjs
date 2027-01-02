import assert from 'node:assert/strict';
import test from 'node:test';
import {EventEmitter, once} from 'node:events';
import {createServer} from 'node:http';
import {chmod, mkdir, mkdtemp, rm} from 'node:fs/promises';
import {join} from 'node:path';
import {createComputer} from '../apps/ming-agent/app-chat/computer.mjs';
import {DesktopController} from '../apps/ming-agent/lib/desktop-controller.mjs';

function fixture(allow = true) {
  const log = [];
  const owner = Object.assign(new EventEmitter(), {isDestroyed:() => false});
  const abort = new AbortController();
  const dialog = {async showMessageBox(_owner, options) {
    log.push(options.message);
    return {response:allow ? 1 : 0};
  }};
  const computer = createComputer({dialog}, owner, abort.signal, {web:() => ({
    async run(command) {
      log.push(command.action);
      return {title:'本地测试', text:command.action === 'click' ? '操作已完成' : '待操作',
        controls:[{label:'确定', role:'button', action:'click', key:'private-node'}]};
    }, close() {log.push('closed');},
  })});
  return {computer, log, abort, owner, run:input => computer.execute(input, status => log.push(status))};
}
const open = {action:'open_web', url:'https://example.org/'};

test('电脑操作按需创建，拒绝授权或非 HTTPS 地址时不启动窗口', async () => {
  const {run, log} = fixture(false);
  for (const url of ['file:///etc/passwd','http://example.com','https://127.0.0.1','https://x:y@example.com/']) {
    await assert.rejects(run({...open,url}), /HTTPS/);
  }
  assert.deepEqual(log, []);
  await assert.rejects(run(open), /拒绝/);
  assert.deepEqual(log, ['waiting','打开独立网页并读取内容？','denied']);
  await assert.rejects(run(open), /已结束/);
});

test('只有最近一次观察到的控件可用，关闭主窗口即撤销权限', async () => {
  const {run, owner, log} = fixture();
  const first = await run(open);
  assert.ok(!JSON.stringify(first).includes('private-node'));
  const next = await run({action:'inspect'});
  await assert.rejects(run({action:'click',ref:first.controls[0].ref}), /失效/);
  await assert.rejects(run({action:'fill',ref:next.controls[0].ref,text:'x'}), /不匹配/);
  assert.equal(log.includes('click'),false);
  const result = await run({action:'click',ref:next.controls[0].ref});
  assert.equal(result.text,'操作已完成');
  owner.emit('closed');
  assert.equal(log.at(-1),'closed');
  await assert.rejects(run({action:'inspect'}),/已结束/);
});

test('桌面 Pi 经模拟 SCA 连续观察和点击，审批和结果回到同一运行，远程请求不开放控制权', {timeout:30000}, async t => {
  const root = await mkdtemp('/tmp/ming-cua-test-');
  const previous = {...process.env};
  process.env.MING_AGENT_STATE_DIR = join(root,'state');
  process.env.XDG_RUNTIME_DIR = root;
  const path = join(root,'ming-ai','sca.sock');
  await mkdir(join(root,'ming-ai'),{mode:0o700});
  const {computer, log} = fixture();
  let step = 0;
  const server = createServer(async (request, response) => {
    const chunks = [];
    for await (const chunk of request) chunks.push(chunk);
    const payload = JSON.parse(Buffer.concat(chunks));
    const names = payload.tools.map(tool => tool.function.name);
    assert.equal(names.includes('computer_use'), step < 3);
    const frame = (delta,finish_reason=null) => 'data: ' + JSON.stringify({id:'computer',object:'chat.completion.chunk',
      model:payload.model,choices:[{index:0,delta,finish_reason}]}) + '\n\n';
    let result;
    if (step < 2) {
      const ref = step && JSON.parse(payload.messages.at(-1).content).controls[0].ref;
      result = frame({role:'assistant', tool_calls:[{index:0,id:`action-${step}`,type:'function',function:{name:'computer_use',
        arguments:JSON.stringify(step ? {action:'click',ref} : open)}}]}) + frame({}, 'tool_calls');
    } else {
      if (step === 2) assert.match(JSON.stringify(payload.messages.at(-1)),/操作已完成/);
      result = frame({role:'assistant',content:'完成'}) + frame({},'stop');
    }
    step++;
    response.writeHead(200,{'content-type':'text/event-stream'});
    response.end(result + 'data: [DONE]\n\n');
  });
  server.listen(path);
  await once(server,'listening');
  await chmod(path,0o600);
  const controller = new DesktopController({createComputer:() => computer});
  t.after(async () => {
    await controller.close();
    server.closeAllConnections();
    server.close();
    for (const key of ['MING_AGENT_STATE_DIR','XDG_RUNTIME_DIR']) {
      if (previous[key]) process.env[key] = previous[key];
      else delete process.env[key];
    }
    await rm(root,{recursive:true,force:true});
  });
  const session = controller.createSession().id;
  const events = [];
  controller.on('event', e => events.push(e));
  async function send(options) {
    const done = Promise.withResolvers();
    const finish = event => { if (event.kind === 'end') done.resolve(event); };
    controller.on('event', finish);
    controller.send(session,'操作示例网页',options);
    const end = await done.promise;
    controller.off('event', finish);
    assert.equal(end.status,'completed',JSON.stringify(events));
  }
  await send();
  assert.equal(step,3);
  assert.equal(log.at(-1),'closed');
  assert.deepEqual(events.filter(e=>e.kind==='approval').map(e=>e.status),['waiting','allowed','waiting','allowed']);
  assert.ok(events.every(e=>e.runId===events[0].runId && e.sessionId===session));
  await send({dispatchId:'im:fixture:remote'});
  assert.equal(step,4);
});
