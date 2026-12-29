// Standalone exercise of the real Electron entry point. Native consent answers
// and the HTTPS peer are synthetic. No network beyond the loopback fixture.
const {app,dialog,shell}=require('electron')
const fs=require('node:fs')
const path=require('node:path')
const assert=require('node:assert/strict')
const synthetic=require('./synthetic.cjs')
const signal=require('./signal.cjs')
const dir=process.argv[2]
if (!dir || !path.isAbsolute(dir)||!fs.lstatSync(dir).isDirectory()||fs.readdirSync(dir).length) throw Error('Supply an empty evidence directory')
app.setPath('appData',dir)
app.commandLine.appendSwitch('mute-audio')
app.commandLine.appendSwitch('autoplay-policy','no-user-gesture-required')
const file=path.join(dir,'合成信号台 - 合成本地校准.wav')
const playlist=path.join(dir,'本地校准.m3u8')
const folder=path.join(dir,'测试目录')
fs.mkdirSync(folder)
fs.writeFileSync(path.join(folder,'文件夹 - 短校准.wav'),signal(1))
fs.writeFileSync(file,signal(10))
fs.writeFileSync(playlist,'#EXTM3U\n'+path.basename(file)+'\nhttps://example.invalid/never\n')
process.argv.push(file)
const report={ok:false,electron:process.versions.electron,node:process.versions.node,synthetic:true,muted:true,nativeDialogs:'simulated',checks:[]}
let server,done=false,grant=1
const wait=ms=>new Promise(ok=>setTimeout(ok,ms))
function finish(err) {
  if (done) return
  done=true
  server?.close()
  report.ok=!err
  if (err) report.error=err.message
  fs.writeFileSync(path.join(dir,'report.json'),JSON.stringify(report,null,2)+'\n')
  console.log(JSON.stringify(report))
  app.exit(err?1:0)
}
dialog.showOpenDialog=async(_win,options)=>{
  if (options.title==='选择音乐文件夹') return {canceled:false,filePaths:[folder]}
  assert.equal(options.title,'匹配已导入的本地歌曲')
  return {canceled:false,filePaths:[playlist]}
}
dialog.showMessageBox=async(_win,options)=>{
  assert.equal(options.defaultId,0)
  assert.equal(options.cancelId,0)
  if (options.message==='连接个人 Jellyfin 曲库？' && options.detail.includes(server.base)) return {response:grant}
  if (options.message==='快速连接码  123456' && options.detail.includes(server.base)) return {response:1}
  if (options.message==='允许播放此曲库的音频？' && options.detail.includes(server.base)) return {response:1}
  if (options.message==='移除此文件夹的索引？' && options.detail.includes(folder)) return {response:1}
  finish(Error('Unexpected native dialog'))
  return {response:0}
}
shell.openExternal=async()=>finish(Error('Unexpected external browser'))
async function run(win) {
  server=await synthetic()
  server.trust()
  win.focus()
  const wc=win.webContents
  wc.focus()
  const js=code=>wc.executeJavaScript(code,true)
  const until=async(expr,name)=>{
    const end=Date.now()+6000
    do {
      if (await js(expr)) {report.checks.push(name);return}
      await wait(50)
    } while (Date.now()<end)
    await shot('failure')
    throw Error('Timeout: '+name)
  }
  const click=selector=>js('document.querySelector('+JSON.stringify(selector)+').click()')
  const choose=label=>js('Array.from(document.querySelectorAll("#body button")).find(e=>e.innerText.includes('+JSON.stringify(label)+')).click()')
  const set=(selector,value,type='change')=>js('(()=>{const el=document.querySelector('+JSON.stringify(selector)+');el.value='+JSON.stringify(value)+';el.dispatchEvent(new Event("'+type+'"))})()')
  const shot=async label=>{
    await wait(220)
    const overflow=await js("['body','main','header','footer','#content','#hero','#filters','dialog[open]','#body'].filter(s=>{const el=document.querySelector(s);return el&&el.scrollWidth>el.clientWidth+2})")
    fs.writeFileSync(path.join(dir,label+'.png'),(await wc.capturePage()).toPNG())
    assert.deepEqual(overflow,[],'horizontal overflow: '+overflow)
    report.checks.push(label)
  }
  const connect=async()=>{
    await click('#sources')
    await click('#connect')
    await until('!!document.querySelector("#body input[type=url]")','address')
    await set('#body input',server.base)
    await click('#confirm')
    await until('document.querySelectorAll(".track").length===3 && document.querySelector("#heading").textContent==="全部音乐"','aggregate')
  }
  await until("document.documentElement.dataset.ready==='true' && !document.querySelector('audio').paused",'local-play')
  await click('#play')
  assert.equal(server.requests.length,0)
  assert.equal(await js('window.music.invoke("official","https://example.invalid").then(x=>x.ok)'),false)
  await connect()
  const calls=server.requests.length
  await set('#search','合成','input')
  await until('document.querySelectorAll(".track").length===3','combined-search')
  await set('#filter','jellyfin')
  await until('document.querySelectorAll(".track").length===2','filtered')
  await click('.track .name')
  await until('document.querySelector("#notice").textContent.includes("允许播放") && document.querySelector("audio").paused','denied')
  assert.equal(server.requests.length,calls)
  report.checks.push('no-search-or-denied-traffic')
  await click('#sources')
  await shot('index-only')
  await click('#permission')
  await until('window.music.invoke("snapshot").then(x=>x.value.sources.playback)','grant')
  await set('#filter','all')
  await click('#organize')
  await until('document.querySelectorAll("dialog li").length===3','mixed-preview')
  await click('#confirm')
  await until('!!document.querySelector("#lists button[aria-current]")','mixed-playlist')
  await click('[data-source=local] .name')
  await until('!document.querySelector("audio").paused && document.querySelector("audio").currentTime>.15','mixed-local')
  await click('#next')
  await until('!document.querySelector("audio").paused && document.querySelector("audio").src.includes("/source/") && document.querySelector("audio").currentTime>.2','mixed-next-stream')
  report.decodedBytes=await js('document.querySelector("audio").webkitAudioDecodedByteCount')
  assert(report.decodedBytes>0)
  await set('#seek','4','input')
  await until('document.querySelector("audio").currentTime>3.8','remote-seek')
  await js('document.querySelector("#notice").hidden=true')
  await shot('mixed')
  await click('[data-source=jellyfin] button:last-child')
  await choose('加入收藏')
  await until('document.querySelector("[data-source=jellyfin] strong").textContent.includes("♥")','favorite')
  await click('#sources')
  await click('#permission')
  await until('document.querySelector("audio").paused && !document.querySelector("audio").getAttribute("src")','revoked-stop')
  await click('#sources')
  await click('#disconnect')
  await until('document.querySelector("#sources").textContent==="音乐来源" && document.querySelectorAll(".track").length===3','retained-slots')
  assert.equal(server.logout,1)
  server.user='b'.repeat(32)
  grant=2
  await connect()
  await click('[data-view=favorites]')
  await until('document.querySelector(".track strong")?.textContent.includes("未连接")','account-isolation')
  await click('#sources')
  await click('#disconnect')
  await until('document.querySelector("#sources").textContent==="音乐来源"','logout')
  server.user='3'.repeat(32)
  await connect()
  server.denied=503
  await click('#sources')
  await click('#sync')
  await until('document.querySelector("#sources").textContent.includes("上次请求失败")','offline')
  await click('[data-view=library]')
  await click('.track .name')
  await until('!document.querySelector("audio").paused && document.querySelector("audio").currentTime>.15','offline-local')
  server.denied=0
  await click('#sources')
  await click('#sync')
  await until('document.querySelector("#sources").textContent.includes("已连接")','manual-retry')
  await click('[data-view=favorites]')
  await until('document.querySelector(".track strong")?.textContent.includes("合成")','account-recovery')
  await click('.track .name')
  await until('!document.querySelector("audio").paused && document.querySelector("audio").currentTime>.15','replay')
  await click('#sources')
  await click('#disconnect')
  await until('document.querySelector("audio").paused && !document.querySelector("audio").getAttribute("src")','disconnect-stop')
  await click('#sources')
  await click('#import-list')
  await until('document.querySelector("dialog input")?.value==="本地校准" && document.querySelectorAll("dialog li").length===1','m3u-local-preview')
  await click('#confirm')
  await until('document.querySelectorAll("#lists button").length===2','m3u-commit')
  await click('#sources')
  await click('#add-folder')
  await until('document.querySelectorAll(".track").length===2 && document.querySelector("#heading").textContent==="本地音乐"','import-folder')
  await click('#sources')
  await choose('浏览 · 测试目录')
  await until('document.querySelector("#heading").textContent==="测试目录" && document.querySelectorAll(".track").length===1','folder-only')
  await click('#options')
  await choose('移除此文件夹的索引')
  await until('document.querySelector("#heading").textContent==="本地音乐" && document.querySelectorAll(".track").length===1','unindex')
  assert(fs.existsSync(path.join(folder,'文件夹 - 短校准.wav')))
  await click('[data-view=allSources]')
  await click('#settings')
  await set('#setting-theme','dark')
  await set('#setting-scale','200')
  await click('#close')
  win.setContentSize(390,585)
  await js('document.querySelector("#notice").hidden=true')
  await until('document.querySelector("#play").getAttribute("aria-label")==="播放"','reset-play-button')
  await shot('narrow-dark-200')
  await click('#menu')
  await choose('音乐来源')
  await until('!!document.querySelector("#connect")','compact-navigation')
  await js('document.querySelector("#connect").focus()')
  await shot('sources-dark-200')
  assert.equal(server.leaked,false)
  assert.equal(server.logout,3)
  assert(server.check(await js('window.music.invoke("snapshot")')))
  report.logout=server.logout
  finish()
}
app.on('browser-window-created',(_e,win)=>{
  win.webContents.once('did-finish-load',()=>run(win).catch(finish))
})
setTimeout(()=>finish(Error('probe timeout')),60000)
require('../main.cjs')
