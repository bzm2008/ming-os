/** Real DOM and coordinator, isolated browser with stubbed Electron IPC. Synthetic data only. */
import assert from 'node:assert/strict';
import { mkdir, readFile, writeFile } from 'node:fs/promises';
import { resolve, join } from 'node:path';
import { chromium } from 'playwright-core';
import { workflowDesk } from '../../../apps/ming-agent/lib/workflow.mjs';

const output = resolve(process.argv[2]);
await mkdir(output, {mode:0o700});
const base = new URL('../../../apps/ming-agent/app-chat/',import.meta.url);
const browser = await chromium.launch({executablePath:process.env.QA_CHROMIUM, headless:true, chromiumSandbox:true,
  args:['--no-first-run','--disable-background-networking','--disable-extensions']});
const report = {mode:'Synthetic browser renderer, Electron preload simulated',displays:[]};
try {
  const context = await browser.newContext({serviceWorkers:'block', locale:'zh-CN'});
  await context.setOffline(true);
  const page = await context.newPage();
  page.setDefaultTimeout(4000);
  const faults=[];
  const launched=[];
  const desk = workflowDesk({changed(){},start:async plan=>launched.push(plan)});
  desk.incoming({schema:'os.ming.browser.citation.v1',source:{title:'青岚步道开放时间',url:'https://example.com/trail'},
    quote:{text:'青岚步道本周六开放。山脚至观景台沿途设有三处休息点。请在下午四点之前返回。',truncated:false}});
  await page.exposeFunction('workflowTest',async(action, payload)=>{
    if(action==='prepare')desk.prepare(payload);
    if(action==='run')await desk.run(payload.id,payload.action);
    return {tasks:desk.snapshot()};
  });
  await page.route('**/*',async route=>{
    const url = new URL(route.request().url());
    if(url.origin!=='https://local.example.com')return route.abort();
    const name = url.pathname.slice(1);
    if (name==='app.js')return route.fulfill({contentType:'text/javascript',body:
      "import {mountWorkflow} from './workflow-view.mjs';mountWorkflow({localWorkflow:window.workflowTest,onLocalWorkflow(){}})"});
    if(['assets/ming-tea-icon.png','assets/tea-hills.svg'].includes(name)) {
      return route.fulfill({body:await readFile(new URL(name,base)),
        contentType:name.endsWith('.png')?'image/png':'image/svg+xml'});
    }
    if (!['workflow-view.mjs','dom.mjs','index.html','styles.css','settings.css','pet.css','reactions.css'].includes(name)) return route.abort();
    const data = await readFile(new URL(name,base));
    return route.fulfill({body:data, contentType:name.endsWith('.mjs') ? 'text/javascript' :
      name.endsWith('.css') ? 'text/css' : 'text/html; charset=utf-8'});
  });
  page.on('pageerror',e=>faults.push(e.message));
  await page.goto('https://local.example.com/index.html');
  await page.waitForSelector('#workflow-dialog[open]');
  for(const [width,height,scale] of [[1280,800,100],[390,844,100],[720,640,200],[360,500,200]]) {
    await page.setViewportSize({width,height});
    await page.evaluate(size=>{document.documentElement.style.fontSize=size+'%';},scale);
    await page.waitForTimeout(320);
    const metrics=await page.locator('#workflow-dialog').evaluate(el=>({
      width:el.clientWidth,scrollWidth:el.scrollWidth,height:el.clientHeight,scrollHeight:el.scrollHeight,
      orphan:[...el.querySelectorAll('button,input,select')].filter(x=>!x.closest('[hidden]') &&
        (x.getBoundingClientRect().right>el.getBoundingClientRect().right+1 || !x.getBoundingClientRect().width)).length
    }));
    report.displays.push({width,height,scale,...metrics});
    await page.screenshot({animations:'disabled',path:join(output,'view-'+width+'-'+scale+'.png')});
  }
  await page.setViewportSize({width:1120,height:820});
  await page.evaluate(()=>{document.documentElement.style.fontSize='100%';});
  await page.selectOption('[name=action]','playlist');
  await page.fill('#workflow-form [name=query]','最近播放');
  await page.fill('#workflow-name input','午后');
  await page.locator('#workflow-form button').click();
  await page.getByText('交给听岚预览').waitFor();
  assert.equal(launched.length,0);
  await page.getByText('交给听岚预览').click();
  await page.getByText('已交接').waitFor();
  assert.deepEqual(launched,[{version:1,action:'playlist',name:'午后',query:'最近播放'}]);
  await page.keyboard.press('Escape');
  await page.locator('#workflow-trigger').click();
  await page.waitForSelector('#workflow-dialog[open]');
  await page.screenshot({animations:'disabled',path:join(output,'playlist.png')});
  await page.getByText('取消任务').click();
  await page.getByText('Papyrus · 网页整理').waitFor({state:'detached'});
  assert.equal(desk.snapshot().length,1);
  assert.deepEqual(faults,[]);
  await writeFile(join(output,'report.json'),JSON.stringify(report,null,2));
  assert.ok(report.displays.every(item=>item.width+1>=item.scrollWidth&&!item.orphan), JSON.stringify(report.displays));
  console.log(JSON.stringify(report));
}finally {await browser.close();}
