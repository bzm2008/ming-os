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
  const dialog = page.locator('#workflow-dialog');
  const viewport = page.locator('#workflow-scroll');
  const more = page.locator('#workflow-more');
  const close = page.locator('#workflow-close');
  const submit = page.locator('#workflow-form button');
  const capture = async name => page.screenshot({animations:'disabled',path:join(output,name+'.png')});

  // Only scroll through wheel/keyboard/button events. Locator auto-scrolling
  // must never be used as evidence that the focused control was reachable.
  async function visible(control, checkFocus = false) {
    const state = await control.evaluate((node, focused) => {
      const box=node.getBoundingClientRect();
      const dialog=node.closest('dialog');
      const parent=node.closest('#workflow-scroll') ?? dialog;
      const bounds=parent.getBoundingClientRect();
      const css=getComputedStyle(node);
      const outline = focused ? Math.max(0,parseFloat(css.outlineOffset)+parseFloat(css.outlineWidth)) : 0;
      const left=Math.max(0,bounds.left), right=Math.min(innerWidth,bounds.right);
      const top=Math.max(0,bounds.top), bottom=Math.min(innerHeight,bounds.bottom);
      const hit=[.2,.5,.8].every(x=>[.2,.5,.8].every(y=>
        node.contains(document.elementFromPoint(box.left+box.width*x,box.top+box.height*y))));
      return {id:node.id || node.name || node.textContent.slice(0,20),
        visible:box.width>0 && box.height>0 && box.left-outline>=left-.5 && box.right+outline<=right+.5 &&
          box.top-outline>=top-.5 && box.bottom+outline<=bottom+.5 && hit,
        focus:document.activeElement===node && node.matches(':focus-visible') &&
          css.outlineStyle!=='none' && parseFloat(css.outlineWidth)>=2,
        top:Math.round(box.top),bottom:Math.round(box.bottom),outline};
    },checkFocus);
    assert.ok(state.visible && (!checkFocus || state.focus),JSON.stringify(state));
    return state;
  }

  async function top() {
    await close.focus();
    await page.keyboard.press('Tab');
    await page.keyboard.press('Home');
    await page.waitForFunction(()=>document.querySelector('#workflow-scroll').scrollTop===0);
    assert.ok(await viewport.evaluate(el=>document.activeElement===el));
  }

  async function traverse(suffix) {
    await top();
    const controls=await dialog.locator('select:visible,input:visible,button:visible:not(#workflow-close)').all();
    const forward=[];
    for(const control of controls) {
      await page.keyboard.press('Tab');
      const state=await visible(control,true);
      forward.push(state);
      if(suffix && state.id==='选择位置并另存…') {
        const group=control.locator('..');
        if((await group.boundingBox()).height <= (await viewport.boundingBox()).height-24) {
          for (const member of await group.locator('button').all()) await visible(member);
        }
        await capture('focus-'+suffix);
      }
    }
    for(const control of [...controls].reverse().slice(1)) {
      await page.keyboard.press('Shift+Tab');
      await visible(control,true);
    }
    await page.keyboard.press('Shift+Tab');
    await page.keyboard.press('Shift+Tab');
    await visible(close,true);
    return forward.map(s=>s.id);
  }

  for(const [width,height,scale] of [[1280,800,100],[390,844,100],[720,640,200],[360,500,200]]) {
    await page.setViewportSize({width,height});
    await page.evaluate(size=>{document.documentElement.style.fontSize=size+'%';},scale);
    await page.waitForTimeout(320);
    const suffix=width+'-'+scale;
    await top();
    await page.keyboard.press('Shift+Tab');
    const preview=await visible(submit);
    await visible(close,true);
    const metrics=await viewport.evaluate(el=>{
      const bounds=el.getBoundingClientRect();
      const header=el.closest('dialog').querySelector('header').getBoundingClientRect();
      const footer=document.querySelector('#workflow-paging');
      return {paneWidth:el.clientWidth,scrollWidth:el.scrollWidth,paneHeight:el.clientHeight,scrollHeight:el.scrollHeight,
        pager:!footer.hidden, headerClear:header.bottom<=bounds.top+.5,
        footerClear:footer.hidden || footer.getBoundingClientRect().top>=bounds.bottom-.5};
    });
    assert.ok(metrics.paneWidth+1>=metrics.scrollWidth && metrics.headerClear && metrics.footerClear);
    assert.equal(metrics.pager,metrics.scrollHeight>metrics.paneHeight+1);
    if(scale===200) assert.ok(metrics.pager);
    await capture('view-'+suffix);
    const record={width,height,scale,preview,...metrics};
    if(metrics.pager) {
      await visible(more);
      const location=await viewport.boundingBox();
      await page.mouse.move(location.x+location.width*.5,location.y+location.height*.5);
      await page.mouse.wheel(0,metrics.paneHeight);
      await page.waitForFunction(()=>document.querySelector('#workflow-scroll').scrollTop>0);
      record.wheelTop=await viewport.evaluate(el=>el.scrollTop);
      await top();
      await page.keyboard.press('PageDown');
      await page.waitForFunction(()=>document.querySelector('#workflow-scroll').scrollTop>0);
      record.pages=0;
      await page.waitForTimeout(300);
      while(await more.innerText()==='继续向下 ↓') {
        assert.ok(++record.pages<25);
        const previous=await viewport.evaluate(el=>el.scrollTop);
        await more.click();
        assert.ok(await viewport.evaluate(el=>el.scrollTop)>previous);
      }
      assert.equal(await more.innerText(),'返回顶部 ↑');
      await more.click();
      await page.waitForFunction(()=>document.querySelector('#workflow-scroll').scrollTop===0);
      assert.equal(await more.innerText(),'继续向下 ↓');
    }
    record.tabOrder=await traverse(suffix);
    await page.selectOption('[name=action]','playlist');
    record.playlistTabOrder=await traverse();
    assert.ok(record.playlistTabOrder.includes('name'));
    await page.selectOption('[name=action]','files');
    report.displays.push(record);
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
  await page.getByText('移除记录').click();
  await page.waitForFunction(()=>document.querySelectorAll('.workflow-card').length===0);
  await page.selectOption('[name=action]','files');
  for (const [width,height] of [[360,500],[720,640]]) {
    await page.setViewportSize({width,height});
    await page.evaluate(()=>{document.documentElement.style.fontSize='200%';});
    await page.waitForTimeout(320);
    await top();
    await page.keyboard.press('Shift+Tab');
    await visible(submit);
    await traverse();
    await capture('empty-'+width+'-200');
  }
  assert.deepEqual(faults,[]);
  await writeFile(join(output,'report.json'),JSON.stringify(report,null,2));

  console.log(JSON.stringify(report));
}finally {await browser.close();}
