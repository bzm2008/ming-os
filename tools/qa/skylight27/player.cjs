// Disposable Electron probe. Only the OS-native confirmation dialog is answered by a test double.
const {app, dialog}=require('electron')
const fs=require('node:fs')
const path=require('node:path')
const assert=require('node:assert/strict')
const source=path.resolve(__dirname,'../../../apps/ming-music/ming')
const signal=require(path.join(source,'test/signal.cjs'))
const root=process.env.XDG_RUNTIME_DIR
const out=process.argv[2]
assert(root && root===process.env.HOME && fs.lstatSync(path.join(root,'ming-ai/sca.sock')).isSocket())
assert(path.isAbsolute(out) && fs.readdirSync(out).length===0)
const dir=fs.mkdtempSync(path.join(root,'player-'))
app.setPath('appData',dir)
app.commandLine.appendSwitch('mute-audio')
app.commandLine.appendSwitch('autoplay-policy','no-user-gesture-required')
const tracks=['合成 - 松间','白噪声 - 风声']
for (const name of tracks) {
  const file=path.join(dir,name+'.wav')
  fs.writeFileSync(file,signal(12))
  process.argv.push(file)
}
const report={synthetic:true,native_confirmation_double:true,electron:process.versions.electron,checks:[]}
const query='把合成曲目整理成歌单'
let confirmations=0, approved=false
dialog.showMessageBox=async (_win,params)=>{
  assert.equal(params.defaultId,0)
  assert.equal(params.cancelId,0)
  assert(params.detail.includes(query))
  assert(!tracks.some(name=>params.detail.includes(name)))
  confirmations++
  return {response:approved?1:0}
}
const wait=ms=>new Promise(resolve=>setTimeout(resolve,ms))
const finish=err=>{
  if(err) console.error(err.message)
  else fs.writeFileSync(path.join(out,'player.json'),JSON.stringify({...report,ok:true},null,2)+'\n')
  app.exit(err?1:0)
}
async function run(win){
  const wc=win.webContents
  const js=expr=>wc.executeJavaScript(expr,true)
  const click=id=>js("document.getElementById('"+id+"').click()")
  async function until(expr,name){
    for(let i=0;i<80;i++){
      if(await js(expr)){report.checks.push(name);return}
      await wait(60)
    }
    throw Error('timeout: '+name)
  }
  async function shot(name){
    await wait(180)
    const overflow=await js("['body','main','#hero','#body'].some(s=>{const el=document.querySelector(s);return el.scrollWidth>el.clientWidth+3})")
    assert(!overflow,'overflow: '+name)
    fs.writeFileSync(path.join(out,name+'.png'),(await wc.capturePage()).toPNG(),{flag:'wx'})
  }
  await until("document.documentElement.dataset.ready==='true' && document.querySelectorAll('.track').length===2",'local-library')
  assert(wc.getLastWebPreferences().sandbox)
  app.focus({steal:true})
  win.focus()
  wc.focus()
  await until("document.hasFocus()",'focused')
  await js("(()=>{const input=document.querySelector('#search');input.value="+JSON.stringify(query)+";input.dispatchEvent(new Event('input'))})()")
  await until("!document.querySelector('#suggest').hidden",'explicit-action')
  assert(!confirmations)
  await click('suggest')
  await wait(180)
  await until("document.querySelector('#suggest').textContent==='AI 找歌' && !document.querySelector('dialog').open",'declined')
  assert.equal(confirmations,1)
  approved=true
  await click('suggest')
  await until("document.querySelector('#dialog-title').textContent==='核对 AI 建议' && document.querySelector('dialog').open",'review-before-search')
  await shot('review')
  await click('confirm')
  await until("document.querySelectorAll('dialog li').length===1 && document.querySelector('dialog').open",'preview-before-commit')
  assert.equal(await js("document.querySelectorAll('#lists button').length"),0)
  await shot('playlist')
  await click('confirm')
  await until("document.querySelectorAll('#lists button').length===1",'explicit-commit')
  await js("document.querySelector('#search').value='合成';document.querySelector('#search').dispatchEvent(new Event('input'))")
  await until("document.querySelectorAll('.track').length===1",'local-search')
  await shot('result')
  assert.equal(confirmations,2)
  finish()
}
app.on('browser-window-created',(_e,win)=>{
  win.webContents.once('did-finish-load',()=>run(win).catch(finish))
})
setTimeout(()=>finish(Error('player deadline')),28000)
require(path.join(source,'main.cjs'))
