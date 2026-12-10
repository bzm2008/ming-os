#!/usr/bin/env node
// Render the real offline Papyrus server and Ruoheng's installed-file start
// page. No signed-in account, AI request, web search, or artifact upload.
import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import { createHash } from 'node:crypto';
import { once } from 'node:events';
import { mkdtemp, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';
import { createInterface } from 'node:readline';
import { pathToFileURL } from 'node:url';

const root=resolve(process.argv[2]||'/candidate');
const studioStore=await mkdtemp(join(tmpdir(),'papyrus-visual-'));
const studioScript=join(root,'apps/papyrus/design-studio/serve.py');
const studio=spawn('python3',['-B',studioScript,'--no-open','--root',studioStore],
  {stdio:['ignore','pipe','inherit']});
const reader=createInterface({input:studio.stdout});
const studioUrlPromise=new Promise((resolve,reject)=>{
  const timer=setTimeout(()=>reject(Error('Papyrus loopback did not start')),10000);
  reader.once('line',line=>{
    clearTimeout(timer);
    if(!/^http:\/\/127\.0\.0\.1:[1-9]\d{1,4}\/[A-Za-z0-9_-]{8,}\/$/.test(line)) {
      reject(Error('Not a loopback Papyrus service'));return;
    }
    resolve(line);
  });
  studio.once('error',err=>{clearTimeout(timer);reject(err);});
  studio.once('exit',()=>{clearTimeout(timer);reject(Error('Papyrus loopback exited'));});
});
const profile = await mkdtemp(join(tmpdir(),'ming-ui-chromium-'));
const child = spawn('/usr/bin/chromium', [
  '--headless', '--disable-gpu', '--disable-dev-shm-usage', '--no-sandbox', '--no-first-run',
  '--disable-background-networking', '--disable-extensions', '--no-default-browser-check',
  '--remote-debugging-pipe', '--user-data-dir=' + profile, 'about:blank'
], {stdio:['ignore','ignore','inherit','pipe','pipe']});
const pending = new Map();
let sequence = 0;
let buffered = '';
function call(method, params={}, sessionId) {
  return new Promise((res,rej) => {
    const id = ++sequence;
    const timer = setTimeout(() => { pending.delete(id); rej(Error('CDP timeout: '+method)); }, 15000);
    pending.set(id, { finish(q) { clearTimeout(timer); q.error ? rej(Error(q.error.message)) : res(q.result); } });
    child.stdio[3].write(JSON.stringify({id,method,params,...(sessionId?{sessionId}:{})})+'\0');
  });
}
child.stdio[4].setEncoding('utf8').on('data', chunk=>{
  buffered += chunk;
  for(let end;(end=buffered.indexOf('\0'))>=0;){
    const line=buffered.slice(0,end); buffered=buffered.slice(end+1);
    if(!line)continue;
    const result=JSON.parse(line);const entry=pending.get(result.id);
    if(entry){pending.delete(result.id);entry.finish(result);}
  }
});
const sleep=(n)=>new Promise(r=>setTimeout(r,n));

try {
  const papyrusUrl=await studioUrlPromise;
  const ruohengUrl=pathToFileURL(join(root,'apps/ming-browser/extension/start/index.html')).href;
  for(const spec of [{width:1366,height:768,mobile:false,forced:false},
                     {width:390,height:844,mobile:true,forced:false},
                     {width:320,height:480,mobile:true,forced:true}]){
    const {width,height,mobile,forced}=spec;
    const {targetId}=await call('Target.createTarget',{url:'about:blank'});
    const {sessionId}=await call('Target.attachToTarget',{targetId,flatten:true});
    const api=(method,params={})=>call(method,params,sessionId);
    const viewport=async(w,h,m)=>api('Emulation.setDeviceMetricsOverride',
      {width:w,height:h,deviceScaleFactor:1,mobile:m});
    await api('Page.enable');
    await api('Page.bringToFront');
    await api('Emulation.setFocusEmulationEnabled',{enabled:true});
    await viewport(width,height,mobile);
    if(forced)await api('Emulation.setEmulatedMedia',{features:[{name:'forced-colors',value:'active'}]});
    async function js(expression){
      const answer=await api('Runtime.evaluate',{expression,returnByValue:true,awaitPromise:true});
      if(answer.exceptionDetails)throw Error('Page evaluation failed');
      return answer.result.value;
    }
    async function until(expression, stage='page ready'){
      for(let i=0;i<40;i++){
        const answer=await js(expression).catch(()=>null);
        if(answer)return answer;
        await sleep(100);
      }
      throw Error('Expected page assertion never became true: '+stage);
    }
    const tab=async(key,modifiers=0)=>{
      const code=key==='Escape'?27:9;
      for(const type of ['rawKeyDown','keyUp']){
        await api('Input.dispatchKeyEvent',{type,key,code:key,windowsVirtualKeyCode:code,modifiers});
      }
    };
    const clickAssistant=async()=>{
      const pos=await js(`(() => {
        const button=document.querySelector('#toggle-agent'), rect=button.getBoundingClientRect();
        const x=rect.left+rect.width/2, y=rect.top+rect.height/2;
        return {x,y,hit:button.contains(document.elementFromPoint(x,y))};
      })()`);
      assert.equal(pos.hit,true,'Papyrus assistant launcher is not the hit target');
      const event={x:pos.x,y:pos.y,button:'left',clickCount:1};
      await api('Input.dispatchMouseEvent',{...event,type:'mousePressed'});
      await api('Input.dispatchMouseEvent',{...event,type:'mouseReleased'});
    };
    const shot=async()=>{
      const image=await api('Page.captureScreenshot',{format:'png',captureBeyondViewport:false});
      const bytes=Buffer.from(image.data,'base64');
      assert.equal(bytes.subarray(1,4).toString(),'PNG');
      assert.ok(bytes.length>4096);
      return createHash('sha256').update(bytes).digest('hex');
    };
    await api('Page.navigate',{url:papyrusUrl});
    await until("document.readyState==='complete' && document.querySelectorAll('#office-quick button').length===4 && !!document.querySelector('#projects .empty') && document.fonts.status==='loaded'");
    const home=await js(`({
      overflow: document.documentElement.scrollWidth>innerWidth,
      nav:[...document.querySelectorAll('.rail nav button')].map(x=>({text:x.textContent.trim(),visible:!!x.getClientRects().length,height:x.getBoundingClientRect().height})),
      radius:getComputedStyle(document.querySelector('#toggle-agent')).borderRadius,
      formats:[...document.querySelectorAll('#office-quick b')].map(x=>x.textContent),
    })`);
    assert.equal(home.overflow,false);
    assert.equal(home.radius,'10px');
    assert.deepEqual(home.formats,['文字（Word）','表格（Excel）','演示（PPT）','PDF']);
    assert.ok(home.nav.every(x=>x.visible&&x.height>=(mobile?48:40)));
    await js("document.querySelector('#toggle-agent').focus(); true");
    await clickAssistant();
    const panel=await until(`(() => {
      const a=document.querySelector('#assistant'), c=document.querySelector('#close-agent');
      if(a.hidden)return null;
      return {modal:a.getAttribute('aria-modal'),role:a.getAttribute('role'),label:a.getAttribute('aria-labelledby'),
        inert:document.querySelector('.stage').inert&&document.querySelector('.rail').inert,
        focus:document.activeElement.id, closeHeight:c.getBoundingClientRect().height,
        contained:a.getBoundingClientRect().width<=innerWidth};
    })()`, 'Papyrus assistant opened by actual pointer');
    assert.equal(panel.modal,mobile?'true':null);
    assert.equal(panel.role,mobile?'dialog':null);
    assert.equal(panel.inert,mobile);
    assert.equal(panel.focus,'prompt');
    assert.equal(panel.label,'assistant-title');
    assert.ok(panel.closeHeight>=(mobile?48:40)&&panel.contained);
    const papyrusFrame=await shot();
    if(mobile){
      await js("document.querySelector('#close-agent').focus(); true");
      await tab('Tab',8); // Shift+Tab wraps from Close to the last enabled control.
      assert.equal(await js("document.activeElement.closest('form')?.id"),'chat-form');
      await tab('Tab');
      assert.equal(await js('document.activeElement.id'),'close-agent');
      await viewport(1366,768,false);
      await until("!document.querySelector('.stage').inert && !document.querySelector('#assistant').hasAttribute('aria-modal')");
    }
    await tab('Escape');
    await until("document.activeElement.id==='toggle-agent' && document.querySelector('#assistant').hidden && !document.querySelector('.stage').inert", 'Papyrus Escape and cleared modal state');
    await viewport(width,height,mobile);
    await api('Page.navigate',{url:ruohengUrl});
    await until("document.readyState==='complete' && !!document.querySelector('.offline-ruoheng:not([hidden])') && document.fonts.status==='loaded'");
    await js("document.querySelector('#query').focus(); true");
    const browser=await js(`({
      w:innerWidth, overflow:document.documentElement.scrollWidth>innerWidth,
      label:document.querySelector('label[for=query]').textContent,
      title:document.querySelector('.brand span').textContent,
      logoLeft:document.querySelector('.offline-ruoheng').getBoundingClientRect().right<=document.querySelector('#query').getBoundingClientRect().left,
      categories:[...document.querySelectorAll('#site-heading,#favorites-title')].map(x=>x.textContent.trim()),
      outline:parseFloat(getComputedStyle(document.querySelector('#query')).outlineWidth),
      forced:matchMedia('(forced-colors: active)').matches,
    })`);
    assert.equal(browser.w,width);
    assert.equal(browser.overflow,false);
    assert.equal(browser.label,'搜索网页');
    assert.equal(browser.title,'若蘅浏览器');
    assert.equal(browser.logoLeft,true);
    assert.deepEqual(browser.categories,['常用网站','个人收藏']);
    assert.ok(browser.outline>=2);
    assert.equal(browser.forced,forced);
    const ruohengFrame=await shot();
    console.log('MING_QA_APP_VISUAL '+JSON.stringify({width,height,forced,
      papyrus:'real local design studio, no AI calls',papyrusFrame,
      ruoheng:'installed-file start page only, not Firefox native UI',ruohengFrame}));
    await call('Target.closeTarget',{targetId});
  }
  await call('Browser.close');
} finally {
  if(child.exitCode===null)child.kill();
  if(studio.exitCode===null){const exited=once(studio,'exit');studio.kill();await exited.catch(()=>{});}
  reader.close();
  await rm(profile,{recursive:true,force:true,maxRetries:4});
  await rm(studioStore,{recursive:true,force:true,maxRetries:4});
}
