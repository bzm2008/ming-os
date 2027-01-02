'use strict'
// Runs only inside the client container. The real adapter and CoCo code come
// from the checked export. The only additional TLS peer is a local reverse
// proxy for this same isolated Jellyfin instance, not an authentication stub.
const fs=require('node:fs')
const os=require('node:os')
const http=require('node:http')
const https=require('node:https')
const {randomBytes,randomUUID}=require('node:crypto')
const {execFileSync}=require('node:child_process')
const sleep=ms=>new Promise(resolve=>setTimeout(resolve,ms))
const checks=[]
let status=0,boot='pending'
function requireTrue(ok) {
  if (!ok) throw Error('check failed')
}
function pass(name,ok) {
  requireTrue(ok===true)
  checks.push(name)
}
function account() {
  const id=randomUUID()
  return {username:'lab'+randomBytes(6).toString('hex'),password:randomBytes(24).toString('hex'),
    auth:'MediaBrowser Client="LibraryLab", Device="PrivateLab", DeviceId="'+id+'", Version="1.0"'}
}
const root='http://127.0.0.1:8096'
async function api(route,user,body,method=body?'POST':'GET',timeout=9000) {
  const headers={'Content-Type':'application/json'}
  if (user) headers.Authorization=user.auth
  const response=await fetch(root+route,{method,headers,redirect:'error',signal:AbortSignal.timeout(timeout),
    body:body?JSON.stringify(body):undefined})
  status=response.status
  requireTrue(response.ok)
  return status===204?null:response.json()
}
async function login(user,admin) {
  const result=await api('/Users/AuthenticateByName',user,{Username:user.username,Pw:user.password})
  requireTrue(result.User.Name===user.username && result.User.Policy.IsAdministrator===admin &&
    /^[a-f0-9]{32}$/i.test(result.User.Id) && /^[a-z0-9_-]{24,256}$/i.test(result.AccessToken))
  user.auth+=', Token="'+result.AccessToken+'"'
  user.id=result.User.Id
}
async function waitFor(read) {
  const end=Date.now()+60000
  while (Date.now()<end) {
    if (await read()) return true
    await sleep(1000)
  }
  return false
}
async function setup(admin,owner) {
  let info
  const started=await waitFor(async()=>{
    try {
      info=await api('/System/Info/Public',null,null,'GET',2200)
      if (info.Version!=='10.11.5') {boot='wrong-version';return false}
      // The temporary SetupServer returns the same version before migration.
      // Wait for a real wizard GET before sending any mutation to the service.
      if (info.StartupWizardCompleted!==false) {boot='not-empty';return false}
      boot='setup-pending'
      const config=await api('/Startup/Configuration',null,null,'GET',2200)
      if (typeof config?.ServerName!=='string') return false
      boot='ready'
      return true
    } catch(e) {
      if (e.cause?.code==='ECONNREFUSED') boot='connection-refused'
      else if (e.name==='TimeoutError') boot='startup-timeout'
      else if (status===503) boot='setup-pending'
      else boot='startup-response'
      return false
    }
  })
  pass('server-10.11.5',started && info.Version==='10.11.5')
  pass('empty-setup',info.StartupWizardCompleted===false)
  await api('/Startup/Configuration',null,{ServerName:'TinglanLab',UICulture:'en-US',
    MetadataCountryCode:'US',PreferredMetadataLanguage:'en'})
  await api('/Startup/User')
  await api('/Startup/User',null,{Name:admin.username,Password:admin.password})
  await api('/Startup/RemoteAccess',null,{EnableRemoteAccess:false,EnableAutomaticPortMapping:false})
  await api('/Startup/Complete',null,{})
  pass('wizard',(await api('/System/Info/Public')).StartupWizardCompleted===true)
  await login(admin,true)
  pass('admin-login',(await api('/QuickConnect/Enabled',admin))===true)
  // No existing libraries. No internet providers, artwork or metadata fetching.
  requireTrue((await api('/Library/VirtualFolders',admin)).length===0)
  const options={EnableRealtimeMonitor:false,EnableInternetProviders:false,AutomaticRefreshIntervalDays:0,
    SaveLocalMetadata:false,EnableEmbeddedTitles:false,EnableChapterImageExtraction:false,
    TypeOptions:['Audio','MusicArtist','MusicAlbum','MusicVideo'].map(Type=>({Type,
      MetadataFetchers:[],MetadataFetcherOrder:[],ImageFetchers:[],ImageFetcherOrder:[]}))}
  await api('/Library/VirtualFolders?name=Calibrations&collectionType=music&paths=%2Ftones&refreshLibrary=true',
    admin,{LibraryOptions:options})
  const folders=await api('/Library/VirtualFolders',admin)
  pass('local-library',folders.length===1 && folders[0].Locations.length===1 && folders[0].Locations[0]==='/tones')
  const created=await api('/Users/New',admin,{Name:owner.username,Password:owner.password})
  requireTrue(created.Policy.IsAdministrator===false && /^[a-f0-9]{32}$/i.test(created.Id))
  await api('/Users/'+created.Id+'/Policy',admin,{...created.Policy,
    IsAdministrator:false,EnableRemoteAccess:false,EnableContentDeletion:false,EnableContentDeletionFromFolders:[],
    EnableContentDownloading:false,EnableSyncTranscoding:false,EnableMediaPlayback:true,
    EnableAudioPlaybackTranscoding:false,EnableVideoPlaybackTranscoding:false,
    EnablePlaybackRemuxing:false,EnableRemoteControlOfOtherUsers:false})
  await login(owner,false)
  const me=await api('/Users/Me',owner)
  pass('ordinary-user',me.Id===created.Id && !me.Policy.IsAdministrator && me.Policy.EnableMediaPlayback===true &&
      !me.Policy.EnableContentDeletion && !me.Policy.EnableContentDownloading)
  let entry
  const seen=await waitFor(async()=>{
    const page=await api('/Items?userId='+owner.id+'&recursive=true&includeItemTypes=Audio&fields=Path&enableImages=false',owner)
    if (!page.TotalRecordCount) return false
    requireTrue(page.TotalRecordCount===1 && page.Items.length===1)
    entry=page.Items[0]
    return true
  })
  pass('single-wav',seen && entry.Type==='Audio' && entry.Path==='/tones/Calibration-Remote.wav' &&
    /^[a-f0-9]{32}$/i.test(entry.Id))
  return entry.Id
}
async function proxy(item) {
  const dir=fs.mkdtempSync('/tmp/ca-')
  const key=dir+'/tls.key', cert=dir+'/tls.crt'
  // Only this process trusts the ephemeral self-signed certificate.
  execFileSync('/usr/bin/openssl',['req','-x509','-newkey','rsa:2048','-nodes','-days','1',
    '-subj','/CN=127.0.0.1','-addext','subjectAltName=IP:127.0.0.1',
    '-keyout',key,'-out',cert],{stdio:'ignore',timeout:10000})
  const ca=fs.readFileSync(cert)
  const state={fault:'',redirects:0,blocked:0,requests:0,device:'',authorized:false}
  const server=https.createServer({cert:ca,key:fs.readFileSync(key)},(req,res)=>{
    state.requests++
    const route=req.method+' '+req.url.split('?')[0]
    if (route==='GET /forbidden') state.redirects++
    if (!['POST /QuickConnect/Initiate','POST /Users/AuthenticateWithQuickConnect','GET /Items',
      'GET /Audio/'+item+'/stream','POST /Sessions/Logout'].includes(route)) {
      state.blocked++
      res.destroy()
      return
    }
    const device=req.headers.authorization?.match(/DeviceId="([0-9a-f-]{36})"/i)?.[1]
    if (!device) {state.blocked++;res.destroy();return}
    if (route==='POST /QuickConnect/Initiate') state.device=device
    if (device!==state.device) {state.blocked++;res.destroy();return}
    // Only transport failures are injected. All successes and revoke-401
    // come from the pinned server, without rewriting authentication or bytes.
    if (state.fault==='redirect' && route==='GET /Items') {
      res.writeHead(302,{Location:'/forbidden'});res.end();return
    }
    if (state.fault==='disconnect' && route==='GET /Items') {req.socket.destroy();return}
    const upstream=http.request({host:'127.0.0.1',port:8096,method:req.method,path:req.url,
      headers:{...req.headers,host:'127.0.0.1:8096',connection:'close'},signal:AbortSignal.timeout(12000)},reply=>{
      status=reply.statusCode
      if (route==='POST /Users/AuthenticateWithQuickConnect' && status===200) state.authorized=true
      if (route==='GET /Items') state.itemsStatus=status
      if (route==='POST /Sessions/Logout') state.logoutStatus=status
      res.writeHead(status,reply.headers)
      reply.on('error',()=>res.destroy())
      reply.pipe(res)
    })
    upstream.on('error',()=>res.destroy())
    req.on('error',()=>upstream.destroy())
    req.pipe(upstream)
  })
  fs.unlinkSync(key)
  fs.unlinkSync(cert)
  fs.rmdirSync(dir)
  await new Promise((resolve,reject)=>server.once('error',reject).listen(0,'127.0.0.1',resolve))
  return {state,ca,server,origin:'https://127.0.0.1:'+server.address().port}
}
async function denied(action) {
  try {await action();return false} catch {return true}
}
async function exercise(admin,owner,relay) {
  const {jellyfin}=require('./source/ming/jellyfin.cjs')
  const {openLibrary,snapshot,dispatch}=require('./source/ming/library.cjs')
  const {indexAudio}=require('./source/ming/audio.cjs')
  const {search}=require('./source/ming/intent.mjs')
  const sources=require('./source/ming/sources.cjs')
  const signal=require('./source/ming/test/signal.cjs')
  const {state,origin,ca}=relay
  const directory=fs.mkdtempSync('/tmp/tinglan-')
  const db=openLibrary(directory)
  const provider=jellyfin(()=>reconcile())
  const reconcile=sources.bind(db,provider)
  const file=directory+'/Calibration-Local.wav'
  fs.writeFileSync(file,signal(1))
  const local=(await indexAudio(db,[file])).ids[0]
  const connect=()=>provider.connect(origin,base=>base===origin?'index':false,async(base,code)=>{
    requireTrue(base===origin && /^\d{6}$/.test(code))
    const approved=await api('/QuickConnect/Authorize?code='+code,owner,{},'POST')
    requireTrue(approved===true)
    return approved
  })
  pass('untrusted-rejected',await denied(connect) && state.requests===0)
  https.globalAgent=new https.Agent({ca,keepAlive:false})
  await connect()
  pass('quick-connect',state.device.length===36 && state.authorized)
  pass('user-authorized',provider.status().account===owner.username && provider.status().playback===false)
  const library=snapshot(db)
  pass('account-index',state.itemsStatus===200 && library.online.length===1 && library.online[0].source==='jellyfin')
  const id=library.online[0].id
  const n=state.requests
  const mixed=search([...library.library,...library.online],'Calibration')
  pass('mixed-search',mixed.length===2 && mixed[0].id===local && mixed[1].id===id && n===state.requests)
  pass('index-only',(await provider.stream(id,'bytes=0-43')).status===403 && state.requests===n)
  dispatch(db,'queue',{ids:mixed.map(song=>song.id),id})
  pass('mixed-queue',snapshot(db).queue.join(',')===local+','+id)
  await provider.permit(base=>base===origin)
  const expected=signal(2)
  for(const [start,end] of [[0,43],[44,expected.length-1]]) {
    const response=await provider.stream(id,'bytes='+start+'-'+end)
    requireTrue(response.status===206 && status===206 &&
      response.headers.get('Content-Range')==='bytes '+start+'-'+end+'/'+expected.length &&
      Buffer.from(await response.arrayBuffer()).equals(expected.subarray(start,end+1)))
  }
  pass('range-206',expected.length===88244)
  provider.allow(false)
  const before=state.requests
  pass('revoke-playback',(await provider.stream(id)).status===403 && before===state.requests)
  state.fault='redirect'
  pass('redirect-denied',await denied(provider.refresh) && state.requests===before+1 && state.redirects===0)
  state.fault='disconnect'
  pass('transport-failure',await denied(provider.refresh) && provider.status().phase==='offline' && state.requests===before+2)
  state.fault=''
  await provider.refresh()
  pass('manual-refresh',provider.status().phase==='connected' && provider.tracks()[0].id===id)
  await api('/Devices?id='+state.device,admin,null,'DELETE')
  pass('remove-device',status===204)
  const oldDevice=state.device
  state.itemsStatus=0
  pass('server-401',await denied(provider.refresh) && state.itemsStatus===401)
  pass('disconnected',provider.status().phase==='disconnected' && !snapshot(db).online.length &&
    (await provider.stream(id)).status===403 && snapshot(db).library[0].id===local)
  await connect()
  pass('reconnect',oldDevice!==state.device && provider.tracks()[0].id===id)
  state.logoutStatus=0
  pass('logout',await provider.disconnect() && state.logoutStatus===204 && !state.blocked &&
    provider.status().phase==='disconnected')
  db.close()
}
async function run() {
  const devices=Object.keys(os.networkInterfaces())
  pass('loopback-only',devices.length===1 && devices[0]==='lo' &&
    fs.readFileSync('/proc/net/dev','utf8').trim().split('\n').length===3 &&
    process.getuid()===10001 && process.platform==='linux' && process.versions.node.startsWith('24.'))
  const admin=account(),owner=account()
  const item=await setup(admin,owner)
  const relay=await proxy(item)
  pass('tls',relay.server.address().address==='127.0.0.1')
  try {await exercise(admin,owner,relay)} finally {
    relay.server.closeAllConnections()
    relay.server.close()
  }
}
function finish(passed) {
  // Nothing from HTTP, the process environment, auth or exceptions is printed.
  process.stdout.write(JSON.stringify({passed,checks,status,boot}),()=>process.exit(passed?0:1))
}
run().then(()=>finish(true),()=>finish(false))
