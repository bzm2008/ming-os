// Test-only separate Electron entrypoint. No automation hooks in the application.
const {app} = require('electron')
const fs=require('node:fs')
const path=require('node:path')
const {performance}=require('node:perf_hooks')
const assert=require('node:assert/strict')
const signal=require('./signal.cjs')
const dir=process.argv[2]
if (!dir || !path.isAbsolute(dir) || !fs.lstatSync(dir).isDirectory() || fs.readdirSync(dir).length) {
  console.error('Usage: electron ming/test/probe.cjs EMPTY_ABSOLUTE_DIRECTORY')
  app.exit(2)
} else {
  app.setPath('appData',dir)
  app.commandLine.appendSwitch('mute-audio')
  app.commandLine.appendSwitch('autoplay-policy','no-user-gesture-required')
  for (const title of ['信号源 - 松间 01','测试台 - 山雨 02','信号源 - 涌泉 03','离线验证 - 飞鸟与潮汐 04','信号源 - 长标题测试·沿着山谷走向辽阔的湖畔与树林 05']) {
    const file=path.join(dir,title+'.wav')
    fs.writeFileSync(file,signal(16))
    process.argv.push(file)
  }
  const report={ok:false,electron:process.versions.electron,node:process.versions.node,synthetic:true,muted:true,checks:[]}
  const began=performance.now()
  let finished=false
  function finish(err) {
    if (finished) return
    finished=true
    report.ok=!err
    if (err) {report.error=String(err.message);console.error(err)}
    fs.writeFileSync(path.join(dir,'report.json'),JSON.stringify(report,null,2)+'\n')
    console.log(JSON.stringify(report))
    app.exit(err?1:0)
  }
  const wait=ms=>new Promise(resolve=>setTimeout(resolve,ms))
  async function run(win) {
    const wc=win.webContents
    const js=expr=>wc.executeJavaScript(expr,true)
    const until=async(expr,name)=>{
      const end=Date.now()+6500
      do {
        if (await js(expr)) {report.checks.push(name);return}
        await wait(70)
      } while (Date.now()<end)
      console.error(await js("document.body?.innerText.slice(0,700)"))
      throw Error('Timeout: '+name)
    }
    const click=selector=>js("document.querySelector("+JSON.stringify(selector)+").click()")
    const shot=async(name)=>{
      await wait(280)
      const overflow=await js("['body','main','header','footer','#content','#hero'].filter(s=>{const el=document.querySelector(s);return el.scrollWidth>el.clientWidth+2})")
      fs.writeFileSync(path.join(dir,name+'.png'),(await wc.capturePage()).toPNG())
      assert.deepEqual(overflow,[],'horizontal overflow: '+overflow)
      report.checks.push(name)
    }
    const set=async(id,value)=>js("(()=>{const e=document.getElementById('"+id+"');e.value="+JSON.stringify(value)+";e.dispatchEvent(new Event('change'))})()")
    await until("document.documentElement.dataset.ready==='true'",'ready')
    report.readyMs=Math.round(performance.now()-began)
    await until("document.querySelectorAll('.track').length===5 && !document.querySelector('audio').paused && document.querySelector('audio').currentTime>.3",'local-playback')
    report.audio=await js("(()=>{const a=document.querySelector('audio');return {duration:a.duration,elapsed:a.currentTime,decoded:a.webkitAudioDecodedByteCount}})()")
    assert(report.audio.duration===16)
    assert.equal(await js("typeof require==='undefined' && typeof process==='undefined'"),true)
    assert.equal(wc.getLastWebPreferences().sandbox,true)
    report.checks.push('sandbox')
    const shortcut=(key,modifiers=[])=>{
      wc.sendInputEvent({type:'keyDown',keyCode:key,modifiers})
      wc.sendInputEvent({type:'keyUp',keyCode:key,modifiers})
    }
    win.focus()
    wc.focus()
    shortcut('Space')
    await until("document.querySelector('audio').paused",'pause')
    await js("document.querySelector('audio').currentTime=4")
    await until("Math.abs(document.querySelector('audio').currentTime-4)<.1",'seek')
    await click('#next')
    await until("document.getElementById('title').textContent.includes('山雨') && document.querySelector('audio').currentTime>.2",'next')
    await click('#play')
    await js("document.querySelector('#notice').hidden=true")
    await shot('library')
    assert.equal(await js('window.music.invoke("create",{name:"blocked",ids:[]}).then(r=>r.ok)'),false)
    report.checks.push('no-direct-create')
    shortcut('K',['control'])
    await until("document.activeElement.id==='search'",'keyboard-focus')
    await js("(()=>{const input=document.querySelector('#search');input.value='帮我找信号源的歌';input.dispatchEvent(new Event('input'))})()")
    await until("document.querySelectorAll('.track').length===3",'search')
    await click('#organize')
    await until("document.querySelectorAll('dialog li').length===3",'preview-before-cancel')
    await click('#close')
    await until("!document.querySelector('dialog').open && !document.querySelector('#lists button')",'cancel-no-write')
    await wait(120)
    await click('#organize')
    await until("document.querySelectorAll('dialog li').length===3",'preview')
    await click('#confirm')
    await until("document.querySelector('#lists button[aria-current]') && document.querySelectorAll('.track').length===3",'playlist')
    await click('#options')
    await js("Array.from(document.querySelectorAll('#body button')).find(el=>el.innerText.includes('撤销')).click()")
    await until("document.querySelector('#dialog-title').innerText.includes('撤销新建') && !document.querySelector('#confirm').hidden",'undo-preview')
    await click('#confirm')
    await until("document.querySelectorAll('#lists button').length===0",'undo')
    app.emit('second-instance',{},['electron','--preview-json',JSON.stringify({version:1,action:'playlist',name:'代理预览',query:'帮我找信号源的歌'})],dir)
    await until("document.querySelector('dialog input')?.value==='代理预览' && document.querySelectorAll('dialog li').length===3",'agent-local-preview')
    await click('#close')
    await until("!document.querySelector('dialog').open && !document.querySelector('#lists button')",'agent-cancel-no-write')
    await click('[data-view=library]')
    await click('#settings')
    await set('setting-theme','dark')
    await click('#close')
    await js("document.querySelector('#notice').hidden=true")
    await shot('dark')
    await click('#settings')
    await set('setting-scale','200')
    await click('#close')
    win.setContentSize(640,630)
    await shot('large-text')
    await click('#menu')
    await until("document.querySelector('dialog').open",'compact-navigation')
    await click('#close')
    win.setContentSize(390,585)
    await shot('narrow')
    const before=await js('window.music.invoke("snapshot").then(r=>({queue:r.value.queue.length,history:r.value.recent.length,theme:r.value.prefs.theme,scale:r.value.prefs.scale}))')
    assert.deepEqual(before,{queue:5,history:2,theme:'dark',scale:200})
    report.saved=before
    const missing=path.join(dir,'信号源 - 松间 01.wav')
    fs.renameSync(missing,missing+'.offline')
    await js("Array.from(document.querySelectorAll('.name')).find(el=>el.innerText.includes('松间')).click()")
    await until("document.querySelector('audio').error!==null && document.querySelector('#notice').innerText.includes('无法播放')",'missing-file')
    fs.renameSync(missing+'.offline',missing)
    await click('#play')
    await until("document.querySelector('audio').currentTime>.2 && !document.querySelector('audio').paused",'local-recovery')
    finish()
  }
  app.on('browser-window-created',(_e,win)=>{
    win.webContents.on('console-message',details=>{if (details.level==='error') console.error(details.message)})
    win.webContents.once('did-finish-load',()=>run(win).catch(finish))
  })
  setTimeout(()=>finish(Error('probe timeout')),45000)
  require('../main.cjs')
}
