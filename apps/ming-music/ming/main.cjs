const { app, BrowserWindow, dialog, ipcMain, session, protocol } = require('electron')
const path = require('node:path')
const fs = require('node:fs')
const os = require('node:os')
const { audioFilesFromArgv } = require('./core/electron/main/open-files-argv.mjs')
const { AUDIO_EXTENSIONS } = require('./core/src/server/local/formats.mjs')
const { indexAudio, serveAudio } = require('./audio.cjs')
const { openLibrary, dispatch, previewRequest, importPreview } = require('./library.cjs')
const scheme = 'mingmusic'
const home = 'mingmusic://local/index.html'
const resources = new Set([
  'index.html','player.css','player.mjs','intent.mjs','ming-music.svg','landscape.svg','icons.svg',
  'core/src/components/player/play-mode.mjs','core/src/components/player/queue-ops.mjs','core/src/server/user-data/types.mjs'
])
const mime = { '.html':'text/html; charset=utf-8', '.mjs':'text/javascript', '.css':'text/css', '.svg':'image/svg+xml' }
const csp = "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; media-src 'self'; connect-src 'none'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'"
const identity = 'os.ming.Music'
app.setName('听岚音乐')
app.setAppUserModelId(identity)
app.setDesktopName?.('ming-music.desktop')
app.setPath('userData',path.join(app.getPath('appData'),identity))
app.enableSandbox()
protocol.registerSchemesAsPrivileged([{scheme, privileges:{standard:true,secure:true,stream:true}}])
const lowMemory = os.totalmem() < 3 * 1024**3
if (lowMemory) app.disableHardwareAcceleration()
let db, win, grants, scan, assistant, busy = false, ready = false
const actions = []
function send(topic, value) {
  if (win && !win.isDestroyed() && ready) win.webContents.send('music:event',{topic,value})
}
function launch(argv,cwd) {
  try {
    const preview = previewRequest(argv)
    if (preview) return {preview}
    return {paths:audioFilesFromArgv(argv,cwd)}
  } catch { return {error:true} }
}
async function importFiles(paths, folder) {
  if (scan) throw Error('busy')
  scan = new AbortController()
  try {
    send('progress','正在检查本地音频…')
    return await indexAudio(db,paths,{folder,signal:scan.signal,progress:(n,total)=>send('progress','正在检查 '+n+' / '+total)})
  } finally { scan = null; send('progress','') }
}
async function flush() {
  if (busy || !ready) return
  busy = true
  try {
    while (actions.length) {
      const item = actions.shift()
      if (item.preview) send('preview',item.preview)
      else if (item.error) send('notice','未识别的请求，未执行操作')
      else if (item.paths.length) {
        try { send('open',await importFiles(item.paths,false)) }
        catch { send('notice','导入已取消或未完成，请重新打开文件') }
      }
    }
  } finally { busy = false }
}
async function command(action, data) {
  switch (action) {
    case 'ready':
      ready = true
      setImmediate(flush)
      return {lowMemory}
    case 'cancelAI': assistant?.abort(); return
    case 'suggest': {
      if (assistant || !win.isFocused()) throw Error('请在当前窗口重试')
      assistant = new AbortController()
      try {
        return await require('./assistant.cjs').suggest(data,async(username,query)=>{
          const choice = await dialog.showMessageBox(win,{
            type:'question',buttons:['取消','仅发送这段文字'],cancelId:0,defaultId:0,
            message:'请铭荼解析找歌要求？',
            detail:'账户：'+username+'\n\n'+query+'\n\n使用云端 AI 额度。曲库、音频和播放记录留在本机。歌单仍需另行确认。'
          })
          return choice.response === 1
        },assistant.signal)
      } finally { assistant=null }
    }
    case 'cancel': scan?.abort(); return
    case 'pick': case 'migrate': {
      if (busy) throw Error('busy')
      busy = true
      const legacy = action === 'migrate'
      const folder = data === 'folder' && !legacy
      if (legacy) grants.cancel()
      try {
        const choice = await dialog.showOpenDialog(win,{
          title:legacy?'请选择已退出的 CoCo Music 资料文件':folder?'选择音乐文件夹':'选择本地音频',
          properties:folder?['openDirectory']:['openFile','multiSelections'],
          filters:folder?[]:legacy?[{name:'coco.db / preferences.json',extensions:['db','json']}]:[{name:'音频',extensions:AUDIO_EXTENSIONS}]
        })
        if (choice.canceled) return null
        if (!legacy) return await importFiles(choice.filePaths,folder)
        const pendingImport = importPreview(db,choice.filePaths)
        return {token:grants.migration(pendingImport),prefs:pendingImport.prefs, playlists:pendingImport.playlists.map(p=>({name:p.name,count:p.ids.length})),skipped:pendingImport.skipped}
      } finally { busy=false; setImmediate(flush) }
    }
    case 'stagePlaylist': return grants.playlist(data)
    case 'confirmPlaylist': return grants.resolve('playlist',data)
    case 'applyMigration': return grants.resolve('migration',data)
    case 'create': throw Error('playlist preview required')
    default: return dispatch(db,action,data)
  }
}
async function serve(req) {
  const url = new URL(req.url)
  const name = url.pathname.slice(1)
  if (url.host !== 'local' || req.method !== 'GET') return new Response(null,{status:403})
  if (name.startsWith('audio/')) return serveAudio(db,name.slice(6),req.headers.get('Range'))
  if (!resources.has(name)) return new Response(null,{status:404})
  const bytes = await fs.promises.readFile(path.join(__dirname,name))
  return new Response(bytes,{headers:{'Content-Type':mime[path.extname(name)],'Content-Security-Policy':csp,'X-Content-Type-Options':'nosniff'}})
}
function start() {
  if (!app.requestSingleInstanceLock()) { app.quit(); return }
  actions.push(launch(process.argv,process.cwd()))
  app.on('second-instance',(_e,argv,cwd)=>{
    if (win?.isMinimized()) win.restore()
    win?.focus()
    actions.push(launch(argv,cwd))
    flush()
  })
  app.on('window-all-closed',()=>app.quit())
  app.on('will-quit',()=>{ scan?.abort(); assistant?.abort(); db?.close() })
  app.whenReady().then(async()=>{
    db = openLibrary(app.getPath('userData'))
    grants = require('./approval.cjs')(db)
    const local = session.fromPartition('ming-music')
    local.setPermissionRequestHandler((_wc,_permission,callback)=>callback(false))
    local.setPermissionCheckHandler(()=>false)
    local.webRequest.onBeforeRequest((details,callback)=>callback({cancel:!details.url.startsWith('mingmusic://local/')}))
    local.protocol.handle(scheme,serve)
    win = new BrowserWindow({
      title:'听岚音乐', width:1030,height:700,minWidth:340,minHeight:360,show:false,autoHideMenuBar:true,backgroundColor:'#edf6f3',
      webPreferences:{session:local,sandbox:true,contextIsolation:true,nodeIntegration:false,webSecurity:true,
        webviewTag:false,devTools:false,preload:path.join(__dirname,'preload.cjs')}
    })
    win.removeMenu()
    win.on('closed',()=>assistant?.abort())
    win.webContents.setWindowOpenHandler(()=>({action:'deny'}))
    for (const ev of ['will-navigate','will-redirect','will-attach-webview']) win.webContents.on(ev,e=>e.preventDefault())
    ipcMain.handle('music:invoke',async(event,action,data)=>{
      if (event.sender !== win.webContents || event.senderFrame !== win.webContents.mainFrame || event.senderFrame.url !== home) return {ok:false}
      try { return {ok:true,value:await command(action,data)} }
      catch (e) {
        const message = action === 'suggest' ? e.message : e.name === 'AbortError' ? '已取消，曲库没有更改' :
          ['applyMigration','confirmPlaylist'].includes(action) ? '预览已过期或曲目已变化，请重新预览。' :
          action === 'migrate' ? '请先退出 CoCo Music，再选择原版 coco.db 或 preferences.json。仅支持 0.1.8 格式。' :
          action === 'undo' ? '歌单已被编辑，无法自动撤销' : '操作未完成，请检查文件、可用空间或稍后重试'
        return {ok:false,message}
      }
    })
    win.once('ready-to-show',()=>win.show())
    await win.loadURL(home)
  }).catch(()=> {
    dialog.showErrorBox('听岚音乐','无法打开曲库或界面。请检查版本、存储空间和资料目录权限。现有资料未被重置。')
    app.exit(1)
  })
}
start()
