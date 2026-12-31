import { createHash } from 'node:crypto'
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
export function validateConfig(c){
  must(c&&c.enabled===true,'hybrid service disabled')
  must(typeof c.fixture==='boolean'&&privateIP(c.trackerBind)&&privateIP(c.rtcBind))
  must(port(c.trackerPort)&&port(c.peerPort)&&c.trackerPort!==c.peerPort&&port(c.rtcPortBegin)&&port(c.rtcPortEnd)&&
    c.rtcPortEnd>=c.rtcPortBegin&&c.rtcPortEnd-c.rtcPortBegin<=127&&
    ![c.trackerPort,c.peerPort].some(p=>p>=c.rtcPortBegin&&p<=c.rtcPortEnd))
  must(Number.isInteger(c.uploadLimit)&&c.uploadLimit>0&&c.uploadLimit<=SERVICE_UPLOAD_LIMIT)
  must(c.fixture||c.uploadLimit===SERVICE_UPLOAD_LIMIT)
  must(Number.isInteger(c.maxConnections)&&c.maxConnections>=4&&c.maxConnections<=64)
  must(abs(c.dataDir)&&Array.isArray(c.allowedOrigins)&&c.allowedOrigins.length>=1&&c.allowedOrigins.length<=4)
  for(const origin of c.allowedOrigins)must(validURL(origin,'https:').origin===origin)
  must(typeof c.trustProxy==='boolean'&&(!c.trustProxy||privateIP(c.proxyAddress)))
  const e=endpointsChecked(c.endpoints)
  if(!c.fixture)must(e.nativeTracker==='https://downloads.sca-hub.cn/ota/tracker/announce'&&
    e.webTracker==='wss://downloads.sca-hub.cn/ota/tracker/ws')
  must(Array.isArray(c.torrents)&&c.torrents.length===1,'exactly one approved release torrent')
  const t=c.torrents[0]
  must(abs(t.path)&&HEX64.test(t.sha256)&&HEX64.test(t.torrentSha256)&&HEX40.test(t.infohash)&&
    Number.isSafeInteger(t.size)&&t.size>0&&t.size<=SIZE_LIMIT&&FILENAME.test(t.filename))
  return c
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
    return params.numwant<=30&&(params.offers===undefined||Array.isArray(params.offers)&&params.offers.length<=30)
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
