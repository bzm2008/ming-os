// Run with Electron. A private partition serves the fixture in-process, without network access.
import {app, BrowserWindow, session} from 'electron';
import assert from 'node:assert/strict';
import {mkdtempSync, rmSync} from 'node:fs';
import {join} from 'node:path';
import {tmpdir} from 'node:os';
import {createComputer} from '../apps/ming-agent/app-chat/computer.mjs';

const root = mkdtempSync(join(tmpdir(),'ming-electron-cua-'));
app.setPath('userData', root);
const fixture = `<!DOCTYPE html><title>操作验证</title><h1>示例任务</h1>
<input aria-label="昵称"><input aria-label="密码" type="password" value="fixture-only">
<button onclick="document.querySelector('h1').textContent=document.querySelector('input').value">显示</button>
<a href="/done">完成</a><a href="https://other.example.org">其他站点</a>
<div style="height:950px"></div><button>末尾</button>`;

async function verify() {
  await app.whenReady();
  const owner = new BrowserWindow({show:false});
  const abort = new AbortController();
  const events = [];
  const runtime = {BrowserWindow, dialog:{showMessageBox:async () => ({response:1})},
    session:{fromPartition(...args) {
      const profile = session.fromPartition(...args);
      profile.protocol.handle('https', request => new Response(request.url.endsWith('/done') ? '<h1>已完成</h1>' : fixture,
        {headers:{'Content-Type':'text/html;charset=utf-8'}}));
      return profile;
    }}};
  const computer = createComputer(runtime, owner, abort.signal);
  const run = input => computer.execute(input, status => events.push(status));
  const open = {action:'open_web',url:'https://example.org/'};
  let page = await run(open);
  assert.deepEqual(page.controls.map(item => item.label), ['昵称','显示','完成']);
  assert.ok(!JSON.stringify(page).includes('fixture-only'));
  page = await run({action:'fill',ref:page.controls[0].ref,text:'你好铭荼'});
  page = await run({action:'click',ref:page.controls[1].ref});
  assert.match(page.text,/你好铭荼/);
  page = await run({action:'scroll',direction:'down'});
  assert.equal(page.controls[0].label,'末尾');
  page = await run({action:'scroll',direction:'up'});
  page = await run({action:'click',ref:page.controls[2].ref});
  assert.match(page.text,/已完成/);
  assert.equal(events.filter(status => status === 'allowed').length,4);
  page = await run(open);
  const web = BrowserWindow.getAllWindows().find(win => win !== owner);
  await web.webContents.executeJavaScript(`document.querySelector('button').textContent = '替换'`);
  await assert.rejects(run({action:'click',ref:page.controls[1].ref}), /控件已变化/);
  await run(open);
  abort.abort();
  assert.equal(BrowserWindow.getAllWindows().length,1);
  owner.destroy();
  console.log('PASS: web controls, navigation, stale target, cancellation');
}
verify().then(() => app.exit(0), error => {console.error(error); app.exit(1);});
process.once('exit', () => rmSync(root, {recursive:true,force:true}));
