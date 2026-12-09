#!/usr/bin/env node
// Drive the real local Ming Tea page in isolated Chromium (no public requests).
import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import { createServer } from 'node:http';
import { mkdtemp, readFile, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { extname, join, resolve, sep } from 'node:path';

const root = resolve(process.argv[2] || '/candidate');
const directory=join(root,'apps/ming-agent/app-chat');
const types={'.html':'text/html','.css':'text/css','.js':'text/javascript','.mjs':'text/javascript','.png':'image/png','.svg':'image/svg+xml'};
const server=createServer(async(req,res)=>{
  try {
    if (req.method !== 'GET') throw Error();
    const pathname=decodeURIComponent(new URL(req.url,'http://127.0.0.1').pathname);
    const local=resolve(directory,'.'+pathname);
    if(!local.startsWith(directory+sep) || !types[extname(local)]) throw Error();
    const payload=await readFile(local);
    res.writeHead(200,{'Content-Type':types[extname(local)],'Cache-Control':'no-store'});
    res.end(payload);
  } catch {
    if(!res.headersSent)res.writeHead(404);
    res.end();
  }
});
await new Promise(resolve=>server.listen(0,'127.0.0.1',resolve));
const url='http://127.0.0.1:'+server.address().port+'/index.html';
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
  await call('Browser.getVersion');
  for(const [width,height,mobile] of [[1366,768,false],[390,844,true],[320,640,true]]){
    const {targetId}=await call('Target.createTarget',{url:'about:blank'});
    const {sessionId}=await call('Target.attachToTarget',{targetId,flatten:true});
    const api=(name,args)=>call(name,args,sessionId);
    await api('Page.enable');
    await api('Emulation.setDeviceMetricsOverride',{width,height,deviceScaleFactor:1,mobile});
    await api('Page.navigate',{url});
    async function js(expression){
      const out=await api('Runtime.evaluate',{expression,returnByValue:true});
      if(out.exceptionDetails)throw Error('Page evaluation failed');
      return out.result.value;
    }
    let measured;
    for(let i=0;i<25;i++){
      measured=await js(`(() => {
        const control=document.querySelector('.send-button'), panel=document.querySelector('.sidebar');
        if(!control || !panel || document.readyState!=='complete') return null;
        const style=getComputedStyle(control);
        return {width:innerWidth, overflow:document.documentElement.scrollWidth>innerWidth, accent:style.backgroundColor,
                canvas:getComputedStyle(panel).backgroundColor, text:getComputedStyle(document.body).color,
                radius:style.borderRadius, minHeight:style.minHeight};
      })()`);
      if(measured)break;
      await sleep(100);
    }
    assert.ok(measured);
    assert.equal(measured.width,width);
    assert.equal(measured.overflow,false);
    assert.equal(measured.radius,'10px');
    assert.equal(measured.minHeight,mobile?'48px':'40px');
    assert.equal(measured.canvas,'rgb(244, 247, 243)');
    assert.equal(measured.text,'rgb(27, 35, 32)');
    if(mobile){
      const opener='#sidebar-open', closer='#sidebar-close';
      const click=async selector=>{
        const box=await js(`(() => {const r=document.querySelector('${selector}').getBoundingClientRect();
          return {x:r.left+r.width/2,y:r.top+r.height/2,w:r.width,h:r.height};})()`);
        assert.ok(box.w>=40 && box.h>=40);
        const event={x:box.x,y:box.y,button:'left',clickCount:1};
        await api('Input.dispatchMouseEvent',{type:'mousePressed',...event});
        await api('Input.dispatchMouseEvent',{type:'mouseReleased',...event});
      };
      await click(opener);
      await sleep(250);
      assert.equal(await js("document.querySelector('#sidebar-open').getAttribute('aria-expanded')"),'true');
      await click(closer);
      await sleep(250);
      assert.equal(await js("document.querySelector('#sidebar-open').getAttribute('aria-expanded')"),'false');
    }
    console.log('MING_QA_REAL_WEB '+JSON.stringify({width,height,mobile,measured,drawer:mobile?'opened_and_closed':'not_applicable'}));
    await call('Target.closeTarget',{targetId});
  }
  await call('Browser.close');
} finally {
  if(child.exitCode===null)child.kill();
  server.closeAllConnections();
  server.close();
  await rm(profile,{recursive:true,force:true,maxRetries:4});
}
