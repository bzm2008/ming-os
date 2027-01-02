// GPL-3.0-only. Jellyfin 10.11 public API. No renderer network, credentials,
// arbitrary request proxy, server-side library writes, polling or fallback.
const https = require('node:https')
const {Readable} = require('node:stream')
const {randomUUID,createHash} = require('node:crypto')
const {version} = require('./package.json')
const {remoteId} = require('./sources.cjs')
const PAGE=200, LIMIT=10000
const guid=/^[a-f0-9]{32}$/i
const clean = (s,n=180)=>typeof s==='string'?s.replace(/[\p{Cc}\p{Cf}]/gu,' ').trim().slice(0,n):''
class SourceError extends Error {}
function endpoint(input) {
  // No credentials, query, fragments, escape sequences or path traversal.
  if (typeof input==='string' && input.length<=300 &&
      /^https:\/\/[a-zA-Z0-9.\[\]:-]+(?:\/[A-Za-z0-9_-]+)*\/?$/.test(input)) {
    try {
      const url=new URL(input)
      if (url.hostname && url.port!=='0') return url.href.replace(/\/$/,'')
    } catch {}
  }
  throw new SourceError('请填写完整的 HTTPS 服务地址，可含端口或子目录。不要填写口令、令牌或链接参数。')
}
function request(session,route,{body,range,signal,stream=false}={}) {
  const {base,device,token}=session
  const headers={
    Authorization:'MediaBrowser Client="Tinglan", Device="Ming OS", DeviceId="'+device+'", Version="'+version+'"'+(token?', Token="'+token+'"':''),
    Accept:stream?'audio/*':'application/json', 'Accept-Encoding':'identity'
  }
  if (body) headers['Content-Type']='application/json'
  if (range) headers.Range=range
  return new Promise((resolve,reject)=>{
    const req=https.request(base+route,{headers,method:body?'POST':'GET',signal,rejectUnauthorized:true},res=>{
      clearTimeout(deadline)
      const status=res.statusCode
      // Never follow redirects, even to the same origin. No cookies accepted.
      if (![200,204,206].includes(status) || res.headers['content-encoding']) {
        res.destroy()
        reject(Object.assign(Error('HTTP error'),{status}))
      } else resolve(res)
    })
    req.setTimeout(15000,()=>req.destroy(Error('timeout')))
    const deadline=setTimeout(()=>req.destroy(Error('connect timeout')),15000)
    req.on('error',err=>{clearTimeout(deadline);reject(err)})
    req.end(body?JSON.stringify(body):undefined)
  })
}
async function json(s,route,body) {
  const signal=AbortSignal.any([s.abort.signal,AbortSignal.timeout(12000)])
  const res=await request(s,route,{signal,body})
  if (res.statusCode!==200 || !/^application\/json(?:\s*;|$)/i.test(res.headers['content-type']||'')) {
    res.destroy()
    throw Error('invalid response')
  }
  const chunks=[]
  let length=0
  for await(const chunk of res) {
    if ((length+=chunk.length)>2*1024**2) throw Error('response limit')
    chunks.push(chunk)
  }
  signal.throwIfAborted()
  return JSON.parse(Buffer.concat(chunks).toString('utf8'))
}
async function logout(s) {
  if (!s?.token) return true
  try {
    const res=await request(s,'/Sessions/Logout',{body:{},signal:AbortSignal.timeout(2500)})
    res.destroy()
    return res.statusCode===204
  } catch {return false}
  finally {s.token=undefined}
}
function label(s,value,n) {
  // Metadata, including the account display name, is untrusted. Do not
  // forward reflected credentials through the display fields.
  if (typeof value!=='string' || value.includes(s.token) || /[a-f0-9]{64}/i.test(value)) return ''
  return clean(value,n)
}
function song(s,item) {
  if (item?.Type!=='Audio' || !guid.test(item.Id) || typeof item.Id!=='string' ||
      item.IsFolder || item.LocationType==='Virtual' || item.LocationType==='Remote' || !label(s,item.Name)) return
  const key=createHash('sha256').update(JSON.stringify([s.base,s.server,s.user,item.Id.toLowerCase()])).digest('hex')
  const duration=Number.isSafeInteger(item.RunTimeTicks) && item.RunTimeTicks>0 ? item.RunTimeTicks/1e7 : undefined
  return {id:'jellyfin:'+key,source:'jellyfin',songId:key,coverSeed:key,title:label(s,item.Name),
    artist:(Array.isArray(item.Artists)?item.Artists.slice(0,4).map(v=>label(s,v,40)).filter(Boolean).join('、'):'')||'未知歌手',
    album:label(s,item.Album),format:label(s,item.Container,12)||'audio',duration}
}
async function catalog(s) {
  const items=new Map()
  let start=0,total=0,pages=0
  do {
    const page=await json(s,'/Items?userId='+s.user+'&recursive=true&includeItemTypes=Audio&enableImages=false&enableUserData=false&sortBy=SortName&limit='+PAGE+'&startIndex='+start)
    if (!Array.isArray(page.Items) || page.Items.length>PAGE || !Number.isSafeInteger(page.TotalRecordCount) ||
        page.TotalRecordCount<0 || (page.Items.length===0 && start<page.TotalRecordCount)) throw Error('bad page')
    for (const item of page.Items) {
      const track=song(s,item)
      if (track) items.set(track.id,{track,ref:item.Id})
    }
    total=page.TotalRecordCount
    start+=page.Items.length
    pages++
  } while(start<Math.min(total,LIMIT) && pages<50)
  return {items,limited:total>start,skipped:start-items.size}
}
function checkedAudio(res,range) {
  const h=res.headers
  const mime=h['content-type']?.split(';')[0].trim().toLowerCase()
  const n=Number(h['content-length'])
  const partial=res.statusCode===206
  const r=h['content-range']?.match(/^bytes (\d+)-(\d+)\/(\d+)$/)
  const wanted=range?.match(/^bytes=(\d*)-(\d*)$/)
  if (!/^audio\/(mpeg|mp3|x-m4a|mp4|ogg|opus|aac|x-wav|wav|wave|flac|x-flac|webm)$/.test(mime) ||
      !Number.isSafeInteger(n) || n<=0 || n>2**32 || (partial ?
        !r || !wanted || !(+r[3]<=2**32 && +r[2]<+r[3] && +r[2]-r[1]+1===n) ||
        +r[1] !== (wanted[1]?+wanted[1]:Math.max(0,+r[3]-Number(wanted[2]))) ||
        +r[2] !== (wanted[2]&&wanted[1]?Math.min(+wanted[2],r[3]-1):r[3]-1) :
        res.statusCode!==200 || range || r)) {
    res.destroy()
    throw Error('bad audio response')
  }
  const headers={'Content-Type':mime,'Content-Length':String(n),'Accept-Ranges':'bytes','Cache-Control':'no-store',
    'Content-Security-Policy':"default-src 'none'",'X-Content-Type-Options':'nosniff'}
  if (partial) headers['Content-Range']=r[0]
  return new Response(Readable.toWeb(res),{status:res.statusCode,headers})
}
function jellyfin(emit=()=>{}) {
  let active
  function status() {
    const s=active
    return s?{phase:s.phase,server:s.base,account:s.name,playback:s.playback,count:s.items.size,limited:s.limited,skipped:s.skipped}:
      {phase:'disconnected',count:0}
  }
  function update(s,phase) {
    if (active!==s) throw new SourceError('连接已取消')
    s.phase=phase
    emit(status())
  }
  function stop(s,reason) {
    if (active!==s || !s) return
    active=undefined
    s.abort.abort()
    s.streams.abort()
    s.items.clear()
    emit({...status(),reason})
  }
  async function disconnect() {
    const s=active
    stop(s,'已断开，播放授权已撤销')
    return logout(s)
  }
  async function sync(s) {
    if (!s?.token || active!==s || s.phase==='loading') throw new SourceError('请先连接曲库或等待刷新完成')
    update(s,'loading')
    const timeout=setTimeout(()=>{if (active===s) disconnect()},60000)
    try {
      const result=await catalog(s)
      s.abort.signal.throwIfAborted()
      Object.assign(s,result)
      update(s,'connected')
    } catch (e) {
      if (active!==s) throw new SourceError('连接已取消或已超时')
      if ([401,403].includes(e.status)) {
        stop(s,'服务器拒绝访问，请重新配对')
        await logout(s)
        throw new SourceError('服务器拒绝访问，请检查账户权限并重新配对')
      }
      update(s,'offline')
      throw new SourceError('读取曲库失败，请检查网络、证书及服务器版本，再手动刷新。')
    } finally {clearTimeout(timeout)}
  }
  async function connect(base,confirm,pair) {
    base=endpoint(base)
    if (active) throw new SourceError('请先断开当前连接')
    const s=active={base,device:randomUUID(),abort:new AbortController(),streams:new AbortController(),
      items:new Map(),phase:'confirming',playback:false}
    try {
      const choice=await confirm(base)
      if (choice!=='index' && choice!=='play') return stop(s)
      s.playback=choice==='play'
      update(s,'pairing')
      const challenge=await json(s,'/QuickConnect/Initiate',{})
      if (!/^\d{6}$/.test(challenge.Code) || typeof challenge.Code!=='string' ||
          typeof challenge.Secret!=='string' || !/^[a-f0-9]{64}$/i.test(challenge.Secret)) throw Error('invalid challenge')
      const expires=Date.now()+5*60000
      if (!await pair(base,challenge.Code)) return stop(s)
      s.abort.signal.throwIfAborted()
      if (Date.now()>expires) throw new SourceError('配对已超时，请重新连接')
      // POST after manual approval. Never put a secret into a URL or logs.
      const response=await json(s,'/Users/AuthenticateWithQuickConnect',{Secret:challenge.Secret})
      if (typeof response.AccessToken!=='string' || !/^[A-Za-z0-9_-]{24,256}$/.test(response.AccessToken)) throw Error('bad token')
      s.token=response.AccessToken
      if (active!==s || !guid.test(response.User?.Id) || !guid.test(response.ServerId) ||
        typeof response.User.Id!=='string' || typeof response.ServerId!=='string' ||
        response.User.Policy?.IsAdministrator!==false || response.User.Policy?.IsDisabled===true) {
        throw new SourceError('请使用启用中的非管理员 Jellyfin 账户，仅授予个人音频库权限。')
      }
      s.user=response.User.Id.toLowerCase()
      s.server=response.ServerId.toLowerCase()
      s.name=label(s,response.User.Name,48)||'个人账户'
    } catch(e) {
      stop(s)
      await logout(s)
      if (e instanceof SourceError) throw e
      throw new SourceError('配对未完成。请核对 HTTPS 地址、证书及快速连接设置，再试一次。')
    }
    await sync(s)
  }
  async function permit(confirm) {
    const s=active
    if (!s?.token) throw new SourceError('尚未连接曲库')
    if (!await confirm(s.base)) return
    if (s!==active) throw new SourceError('连接已更改，请重新授权')
    allow(true)
  }
  function allow(playback) {
    const s=active
    if (!s?.token || typeof playback!=='boolean') throw new SourceError('尚未连接曲库')
    s.playback=playback
    if (!playback) {s.streams.abort();s.streams=new AbortController()}
    emit(status())
  }
  async function stream(id,range,signal) {
    const s=active
    const item=s?.items.get(id)
    if (!s?.playback || !item || !remoteId(id)) return new Response(null,{status:403})
    if (range && !/^bytes=(?:\d{1,12}-\d{0,12}|-\d{1,12})$/.test(range)) return new Response(null,{status:416})
    const requestSignal=AbortSignal.any([s.streams.signal,...(signal?[signal]:[])])
    try {
      const res=await request(s,'/Audio/'+item.ref+'/stream?static=true',{range,stream:true,signal:requestSignal})
      if (active!==s || requestSignal.aborted || !s.playback || !s.items.has(id)) {
        res.destroy()
        return new Response(null,{status:403})
      }
      const response=checkedAudio(res,range)
      if (s.phase==='offline') update(s,'connected')
      return response
    } catch(e) {
      if (active===s && !requestSignal.aborted) {
        if ([401,403].includes(e.status)) {
          stop(s,'服务器已拒绝播放，请重新配对')
          await logout(s)
        }
        else if (s.phase!=='loading') update(s,'offline')
      }
      return new Response(null,{status:502})
    }
  }
  return {status,connect,disconnect,allow,permit,stream,refresh:()=>sync(active),
    tracks:()=>active?Array.from(active.items.values(),v=>v.track):[]}
}
module.exports={endpoint,jellyfin,SourceError}
