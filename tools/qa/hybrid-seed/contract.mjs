import { createHash } from 'node:crypto'
import { isIP } from 'node:net'
import { constants } from 'node:fs'
import { open, lstat, realpath } from 'node:fs/promises'
import { isAbsolute, join, resolve } from 'node:path'

export const SERVICE_UPLOAD_LIMIT = 12 * 1024 ** 2
const HEX64=/^[a-f0-9]{64}$/
const HEX40=/^[a-f0-9]{40}$/
const FILENAME=/^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}\.(iso|bin)$/
const SIZE_LIMIT=16 * 1024 ** 3
function must(ok,message='invalid or unsafe hybrid seed contract'){if(!ok)throw new Error(message)}

export function bencode(v){
  if(Buffer.isBuffer(v)||v instanceof Uint8Array) return Buffer.concat([Buffer.from(v.byteLength+':'),Buffer.from(v)])
  if(typeof v==='string')return bencode(Buffer.from(v))
  if(Number.isSafeInteger(v))return Buffer.from('i'+v+'e')
  if(Array.isArray(v))return Buffer.concat([Buffer.from('l'),...v.map(bencode),Buffer.from('e')])
  if(v&&typeof v==='object'){
    const rows=Object.entries(v).sort((a,b)=>Buffer.compare(Buffer.from(a[0]),Buffer.from(b[0])))
    return Buffer.concat([Buffer.from('d'),...rows.flatMap(([k,val])=>[bencode(k),bencode(val)]),Buffer.from('e')])
  }
  throw new Error('unsupported bencode')
}

function parse(raw){
  must(Buffer.isBuffer(raw)&&raw.length>3&&raw.length<=1024*1024)
  let i=0, items=0
  const ascii= (a,b)=>raw.toString('ascii',a,b)
  function value(depth){
    must(depth<24&&++items<100000&&i<raw.length)
    const start=i, kind=raw[i]
    let out
    if(kind===105){
      i++
      const end=raw.indexOf(101,i)
      must(end>=i&&end-i<=17)
      const digits=ascii(i,end)
      must(/^(0|-?[1-9][0-9]*)$/.test(digits))
      out=Number(digits); must(Number.isSafeInteger(out)); i=end+1
    }else if(kind===108){
      i++;out=[]
      while(i<raw.length&&raw[i]!==101)out.push(value(depth+1).v)
      must(raw[i++]===101)
    }else if(kind===100){
      i++;out=new Map();let prev=null
      while(i<raw.length&&raw[i]!==101){
        const key=value(depth+1).v
        must(Buffer.isBuffer(key)&&key.length>0&&key.length<256&&(!prev||Buffer.compare(prev,key)<0))
        must(key.every(c=>c>=32&&c<=126))
        prev=key
        out.set(key.toString('ascii'),value(depth+1))
      }
      must(raw[i++]===101)
    }else{
      must(kind>=48&&kind<=57)
      const colon=raw.indexOf(58,i)
      must(colon>=i&&colon-i<=8)
      const digits=ascii(i,colon)
      must(/^(0|[1-9][0-9]*)$/.test(digits))
      const n=Number(digits); i=colon+1
      must(i+n<=raw.length)
      out=raw.subarray(i,i+n);i+=n
    }
    return {v:out,start,end:i}
  }
  const top=value(0)
  must(i===raw.length&&top.v instanceof Map)
  return top.v
}
const string=(v)=>{must(Buffer.isBuffer(v)); return new TextDecoder('utf-8',{fatal:true}).decode(v)}
const at=(v,k)=>v.get(k)?.v

export function inspectTorrent(raw){
  const top=parse(raw), entry=top.get('info'), info=entry?.v
  must(info instanceof Map, 'missing info dictionary')
  must(!info.has('files')&&!info.has('file tree')&&!info.has('meta version'),'only a single-file v1 torrent is supported')
  must(!top.has('nodes'),'external DHT nodes are not supported')
  const filename=string(at(info,'name')), size=at(info,'length'), pieceLength=at(info,'piece length'), pieces=at(info,'pieces')
  must(FILENAME.test(filename)&&Number.isSafeInteger(size)&&size>0&&size<=SIZE_LIMIT)
  if(info.has('name.utf-8'))must(string(at(info,'name.utf-8'))===filename)
  must(Number.isSafeInteger(pieceLength)&&pieceLength>=16384&&pieceLength<=16*1024**2&&((pieceLength&(pieceLength-1))===0))
  must(Buffer.isBuffer(pieces)&&pieces.length===20*Math.ceil(size/pieceLength))
  must(!info.has('private')||[0,1].includes(at(info,'private')))
  const rawInfo=raw.subarray(entry.start,entry.end)
  const trackers=[]
  if(top.has('announce'))trackers.push(string(at(top,'announce')))
  if(top.has('announce-list')){
    const tiers=at(top,'announce-list')
    must(Array.isArray(tiers)&&tiers.length<=16)
    for(const tier of tiers){
      must(Array.isArray(tier)&&tier.length>0&&tier.length<=8)
      for(const url of tier){const s=string(url);if(!trackers.includes(s))trackers.push(s)}
    }
  }
  let webseeds=[]
  if(top.has('url-list')){
    const u=at(top,'url-list')
    webseeds=Array.isArray(u)?u.map(string):[string(u)]
  }
  return {filename,size,pieceLength,pieces,rawInfo,infoHash:createHash('sha1').update(rawInfo).digest('hex'),
    torrentSha256:createHash('sha256').update(raw).digest('hex'),trackers,webseeds}
}

function validURL(s,protocol){
  must(typeof s==='string'&&s.length<=512)
  const u=new URL(s)
  must(u.protocol===protocol&&!u.username&&!u.password&&!u.hash)
  return u
}
function endpointsChecked(e){
  must(e&&typeof e==='object')
  validURL(e.nativeTracker,'https:')
  validURL(e.webTracker,'wss:')
  validURL(e.webseed,'https:')
  return e
}
export function replaceDiscovery(raw,endpoints){
  const {rawInfo,infoHash}=inspectTorrent(raw), e=endpointsChecked(endpoints)
  const out=Buffer.concat([Buffer.from('d'),bencode('announce'),bencode(e.nativeTracker),
    bencode('announce-list'),bencode([[e.nativeTracker],[e.webTracker]]),bencode('info'),rawInfo,
    bencode('url-list'),bencode([e.webseed]),Buffer.from('e')])
  must(inspectTorrent(out).infoHash===infoHash)
  return out
}

export async function verifySeedFile(dir,meta,expected){
  must(HEX64.test(expected))
  const base=resolve(dir)
  must(isAbsolute(base)&&base!=='/'&&await realpath(base)===base,'unsafe seed directory')
  const path=join(base,meta.filename)
  const pathstat=await lstat(path)
  must(pathstat.isFile()&&!pathstat.isSymbolicLink()&&await realpath(path)===path,'unsafe or missing seed')
  const fh=await open(path,constants.O_RDONLY|constants.O_NOFOLLOW)
  try{
    const before=await fh.stat()
    must(before.ino===pathstat.ino&&before.dev===pathstat.dev&&before.size===meta.size,'seed changed or length mismatch')
    const sha=createHash('sha256')
    let pos=0,pieceBytes=0,pieceIndex=0,pieceHash=createHash('sha1')
    for await(const chunk of fh.createReadStream({autoClose:false,highWaterMark:256*1024})){
      sha.update(chunk)
      let at=0
      while(at<chunk.length){
        const n=Math.min(chunk.length-at,meta.pieceLength-pieceBytes)
        pieceHash.update(chunk.subarray(at,at+n));at+=n;pieceBytes+=n;pos+=n
        must(pos<=meta.size)
        if(pieceBytes===meta.pieceLength||pos===meta.size){
          must(pieceHash.digest().equals(meta.pieces.subarray(20*pieceIndex,20*(pieceIndex+1))),'seed piece hash mismatch')
          pieceIndex++;pieceBytes=0;pieceHash=createHash('sha1')
        }
      }
    }
    must(pos===meta.size&&pieceIndex===meta.pieces.length/20)
    const actual=sha.digest('hex')
    const after=await fh.stat(), current=await lstat(path)
    must(actual===expected&&after.ino===before.ino&&after.dev===before.dev&&after.size===before.size&&
      after.mtimeMs===before.mtimeMs&&after.ctimeMs===before.ctimeMs&&current.ino===before.ino&&current.dev===before.dev,'seed SHA256 mismatch or changed during verification')
    return {path,sha256:actual,size:meta.size,pieces:pieceIndex,ino:before.ino,dev:before.dev,mtimeMs:before.mtimeMs,ctimeMs:before.ctimeMs}
  }finally{await fh.close()}
}

const port=v=>Number.isInteger(v)&&v>=1024&&v<=65535
const privateIP=s=>typeof s==='string'&&(/^(127\.|10\.|192\.168\.|172\.(1[6-9]|2[0-9]|3[01])\.)/.test(s))&&s.split('.').length===4&&s.split('.').every(o=>/^\d{1,3}$/.test(o)&&+o<=255)
const abs=s=>typeof s==='string'&&isAbsolute(s)&&s!=='/'&&resolve(s)===s
export const PRODUCTION_TRACKERS=Object.freeze({
  nativeTracker:'https://ming.sca-hub.cn/ota/tracker/announce',
  webTracker:'wss://ming.sca-hub.cn/ota/tracker/ws'
})
export const PRODUCTION_STUN='stun:stun.cloudflare.com:3478'
export const PRODUCTION_ORIGINS=Object.freeze(['https://sca-hub.cn','https://ming.sca-hub.cn'])
export const trackerOriginAllowed=(c,origin)=>origin===undefined||(typeof origin==='string'&&c.allowedOrigins.includes(origin))
const exactTrackerPaths=e=>e.nativeTracker===PRODUCTION_TRACKERS.nativeTracker&&e.webTracker===PRODUCTION_TRACKERS.webTracker
const trackerOrigins=c=>{
  must(Array.isArray(c.allowedOrigins)&&c.allowedOrigins.length>=1&&c.allowedOrigins.length<=4)
  for(const origin of c.allowedOrigins)must(validURL(origin,'https:').origin===origin)
  if(!c.fixture)must(c.allowedOrigins.length===PRODUCTION_ORIGINS.length&&PRODUCTION_ORIGINS.every(x=>c.allowedOrigins.includes(x)))
}
export function validateTrackerConfig(c){
  must(c&&c.enabled===true&&c.role==='tracker','tracker disabled or wrong role')
  must(typeof c.fixture==='boolean'&&privateIP(c.trackerBind)&&port(c.trackerPort))
  must(Array.isArray(c.allowedInfohashes)&&c.allowedInfohashes.length===1&&HEX40.test(c.allowedInfohashes[0]))
  must(typeof c.trustProxy==='boolean'&&(!c.trustProxy||privateIP(c.proxyAddress)))
  // Tracker can never access data or operate as a media seeder.
  must(!('dataDir' in c)&&!('torrents' in c)&&!('peerPort' in c)&&!('rtcIceServers' in c))
  trackerOrigins(c)
  if(!c.fixture){
    must(c.trackerBind==='127.0.0.1'&&c.trackerPort===18081&&c.trustProxy===true&&c.proxyAddress==='127.0.0.1'&&!('fixtureProxy' in c))
    must(c.endpoints&&exactTrackerPaths(c.endpoints))
    must(!('webseed' in c.endpoints))
  }else{
    must(abs(c.testCertificate)&&abs(c.testKey))
    // Explicit, fixed three-namespace lab only; production can never use it.
    if(c.trustProxy)must(c.fixtureProxy===true&&c.proxyAddress==='10.206.23.3'&&c.trackerBind==='10.206.23.3'&&c.trackerPort===18081)
    else must(!('fixtureProxy' in c))
  }
  return c
}
export function validateConfig(c){
  must(c&&c.enabled===true,'hybrid service disabled')
  must(typeof c.fixture==='boolean'&&privateIP(c.rtcBind))
  // In production only role=seed: tracker runs independently abroad.
  const role=c.role||'combined'
  must(role==='seed'||c.fixture&&role==='combined','tracker/seed roles must be separated in production')
  must(port(c.peerPort)&&port(c.rtcPortBegin)&&port(c.rtcPortEnd)&&
    c.rtcPortEnd>=c.rtcPortBegin&&c.rtcPortEnd-c.rtcPortBegin<=127&&
    !(c.peerPort>=c.rtcPortBegin&&c.peerPort<=c.rtcPortEnd))
  if(role==='combined'){
    must(privateIP(c.trackerBind)&&port(c.trackerPort)&&c.trackerPort!==c.peerPort)
    trackerOrigins(c)
    must(typeof c.trustProxy==='boolean'&&(!c.trustProxy||privateIP(c.proxyAddress)))
  }else{
    must(!('trackerBind' in c)&&!('trackerPort' in c)&&!('trustProxy' in c)&&!('proxyAddress' in c)&&!('allowedOrigins' in c))
  }
  must(Number.isInteger(c.uploadLimit)&&c.uploadLimit>0&&c.uploadLimit<=SERVICE_UPLOAD_LIMIT)
  must(c.fixture||c.uploadLimit===SERVICE_UPLOAD_LIMIT)
  must(Number.isInteger(c.maxConnections)&&c.maxConnections>=4&&c.maxConnections<=(c.fixture?64:32))
  must(abs(c.dataDir))
  const e=endpointsChecked(c.endpoints)
  if(!c.fixture)must(exactTrackerPaths(e))
  const ice=c.rtcIceServers||[]
  must(Array.isArray(ice)&&((c.fixture&&ice.length===0)||(!c.fixture&&ice.length===1&&ice[0]===PRODUCTION_STUN)))
  must(Array.isArray(c.torrents)&&c.torrents.length===1,'exactly one approved release torrent')
  const t=c.torrents[0]
  must(abs(t.path)&&HEX64.test(t.sha256)&&HEX64.test(t.torrentSha256)&&HEX40.test(t.infohash)&&
    Number.isSafeInteger(t.size)&&t.size>0&&t.size<=SIZE_LIMIT&&FILENAME.test(t.filename))
  // Production data URL remains the signed checksum-addressed R2 ISO.
  if(!c.fixture)must(t.filename.endsWith('.iso')&&e.webseed==='https://downloads.sca-hub.cn/ota/'+t.sha256+'.iso')
  return c
}

export function trustedTrackerClient(req,c){
  const raw=req?.socket?.remoteAddress
  if(!c.trustProxy)return isIP(raw||'')?raw:null
  if(raw!==c.proxyAddress&&raw!=='::ffff:'+c.proxyAddress)return null
  const forwarded=req?.headers?.['x-forwarded-for']
  if(typeof forwarded!=='string'||forwarded!==forwarded.trim()||!isIP(forwarded))return null
  // The website two-domain lab requires a local TLS reverse proxy and
  // exactly two synthetic private peers. This branch must never run in prod.
  if(c.fixture===true&&c.fixtureProxy===true&&c.proxyAddress==='10.206.23.3'&&c.trackerBind==='10.206.23.3'&&c.trackerPort===18081)
    return ['10.206.23.1','10.206.23.2'].includes(forwarded)?forwarded:null
  // Never derive identities from proxy chaining or private/metadata sources.
  if(isIP(forwarded)===4){
    const a=forwarded.split('.').map(Number),[x,y]=a
    if(x===0||x===10||x===127||x>=224||x===169&&y===254||x===172&&y>=16&&y<=31||
       x===192&&y===168||x===100&&y>=64&&y<=127||x===198&&[18,19].includes(y))return null
  }else if(!/^[23][0-9a-f]{3}:/i.test(forwarded))return null
  return forwarded
}

export function wsAnnounceShape(raw,allowed,fixedPeerId=null){
  let p
  try{p=JSON.parse(raw.toString())}catch{return false}
  const bin=v=>typeof v==='string'&&v.length===20&&Array.from(v).every(x=>x.charCodeAt(0)<256)
  if(!p||p.action!=='announce'||!bin(p.info_hash)||!bin(p.peer_id)||
    !allowed.has(Buffer.from(p.info_hash,'latin1').toString('hex'))||fixedPeerId&&p.peer_id!==fixedPeerId)return false
  const sdp=(v,type)=>v&&v.type===type&&typeof v.sdp==='string'&&v.sdp.length>0&&v.sdp.length<=16*1024
  if(p.offers!==undefined&&(!Array.isArray(p.offers)||p.offers.length>30||
      p.offers.some(x=>!x||!bin(x.offer_id)||!sdp(x.offer,'offer'))))return false
  if(p.answer!==undefined&&(!bin(p.to_peer_id)||!bin(p.offer_id)||!sdp(p.answer,'answer')))return false
  return true
}

// The pinned tracker parses HTTP numwant to min(raw||50,82) before the
// filter; libtorrent 2.0 defaults to 200. 82 is a legal request, not abuse.
// Mutate only response cardinality on the already parsed HTTP object.
export function capAnnounceParams(hash,params,allowed,charge){
  if(!allowed.has(hash)||!charge(params?.ip))return false
  if(!params||!Number.isSafeInteger(params.numwant)||params.numwant<0)return false
  if(params.type==='http'){
    if(params.offers!==undefined||params.numwant>82)return false
    params.numwant=Math.min(params.numwant,60)
    return true
  }
  if(params.type==='ws'){
    // Validate/account for all offered work first; a stopped/completed seed
    // with a malformed or excessive offer list must still be rejected.
    if(params.numwant>30||params.offers!==undefined&&(!Array.isArray(params.offers)||params.offers.length>30))return false
    // Complete RTC peers stay registered in the swarm and answer the
    // incomplete downloader's offers. Suppress only their unsolicited
    // offers to prevent simultaneous-direction duplicate peer-ID races.
    // Keep params.event, identity, answer, offer_id and to_peer_id intact.
    if(params.left===0){params.numwant=0;if(Array.isArray(params.offers))params.offers=[]}
    return true
  }
  return false
}
export function nativeQueryShape(url){
  if(typeof url!=='string'||url.length>4096||!url.startsWith('/announce?')||/%(?![a-f\d]{2})/i.test(url))return false
  const keys=new Set()
  for(const [k,v] of new URLSearchParams(url.slice(10))){
    if(keys.has(k))return false
    keys.add(k)
    if(k==='numwant'&&!/^\d{1,10}$/.test(v))return false
  }
  return true
}
