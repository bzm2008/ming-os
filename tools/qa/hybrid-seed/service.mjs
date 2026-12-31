// Deliberately independent of all existing system services. Start is opt-in.
import { createServer as httpServer } from 'node:http'
import { createServer as httpsServer } from 'node:https'
import { readFile, lstat, realpath, readlink } from 'node:fs/promises'
import { performance } from 'node:perf_hooks'
import { readOnlyStore } from './readonly-store.mjs'
import WebTorrent from 'webtorrent'
import { Server as Tracker } from 'bittorrent-tracker'
import { inspectTorrent, validateConfig, verifySeedFile, bencode, SERVICE_UPLOAD_LIMIT, capAnnounceParams, nativeQueryShape } from './contract.mjs'

const assert=(v,m)=>{if(!v)throw new Error(m)}
const say=(event,body={})=>process.stdout.write(JSON.stringify({event,ms:Math.round(performance.now()),...body})+'\n')
const bounded=async(path,max)=>{
  assert(typeof path==='string'&&await realpath(path)===path,'unsafe local path')
  const st=await lstat(path)
  assert(st.isFile()&&!st.isSymbolicLink()&&st.size>0&&st.size<=max,'unsafe local file')
  return readFile(path)
}
const onlyOne=(arr,value)=>arr.length===1&&arr[0]===value

async function start(){
  assert(process.platform==='linux'&&process.getuid()!==0&&process.argv[2]==='--serve'&&process.argv.length===4,'service requires explicit Linux non-root start')
  assert(process.env.MING_HYBRID_ARM==='reviewed', 'service not armed')
  const ns=await readlink('/proc/self/ns/net')
  assert(/^net:\[\d+\]$/.test(ns)&&ns===process.env.MING_HYBRID_NETNS&&
    /^net:\[\d+\]$/.test(process.env.MING_HYBRID_HOST_NETNS||'')&&ns!==process.env.MING_HYBRID_HOST_NETNS,
    'dedicated network namespace required')
  const c=validateConfig(JSON.parse(await bounded(process.argv[3],16*1024)))
  const spec=c.torrents[0], raw=await bounded(spec.path,1024*1024)
  const meta=inspectTorrent(raw)
  assert(meta.torrentSha256===spec.torrentSha256&&meta.infoHash===spec.infohash&&
    meta.filename===spec.filename&&meta.size===spec.size,'descriptor does not bind torrent identity')
  assert(meta.trackers.length===2&&meta.trackers.includes(c.endpoints.nativeTracker)&&meta.trackers.includes(c.endpoints.webTracker)&&
    onlyOne(meta.webseeds,c.endpoints.webseed),'only the reviewed tracker paths and one exact HTTPS webseed are allowed')
  const verified=await verifySeedFile(c.dataDir,meta,spec.sha256)
  say('verified',{sha256:verified.sha256,infohash:meta.infoHash,size:meta.size,pieces:verified.pieces})
  const permitted=new Set([meta.infoHash])
  const counters={rejected:0,accepted:0,cappedNativeAnnounces:0}
  // Per-source and global signalling request caps. Never log peer identifiers,
  // IP addresses, query parameters, or SDP. Native peers use non-WS tracker.
  const buckets=new Map()
  let globalWindow=Date.now(), spent=0
  function limit(ip){
    const now=Date.now()
    if(now-globalWindow>=10000){spent=0;globalWindow=now}
    if(++spent>400)return false
    const k=String(ip||'').slice(0,80)
    let entry=buckets.get(k)
    if(!entry||now-entry.time>=10000){
      if(!entry&&buckets.size>=512)buckets.delete(buckets.keys().next().value)
      entry={time:now,count:0}; buckets.set(k,entry)
    }
    return ++entry.count<=48
  }
  const tracker=new Tracker({http:false,udp:false,ws:{noServer:true,maxPayload:64*1024},stats:false,
    trustProxy:c.trustProxy,peersCacheLength:128,peersCacheTtl:20*60*1000,interval:120000,
    filter:(hash,params,cb)=>{
      const requested=params.numwant
      if(!capAnnounceParams(hash,params,permitted,limit)){
        counters.rejected++; return cb(new Error('announce rejected'))
      }
      if(params.type==='http'&&requested!==params.numwant)counters.cappedNativeAnnounces++
      counters.accepted++; cb(null)
    }})
  tracker.on('warning',()=>{})
  tracker.on('error',()=>say('tracker-error'))
  const proxyOK=req=>!c.trustProxy||req.socket.remoteAddress===c.proxyAddress||req.socket.remoteAddress===`::ffff:${c.proxyAddress}`
  const request=(req,res)=>{
    if(!proxyOK(req)||req.method!=='GET'||typeof req.url!=='string'||req.url.length>4096||
      !nativeQueryShape(req.url)){res.writeHead(404);res.end();return}
    tracker.onHttpRequest(req,res)
  }
  const server=c.fixture?httpsServer({
    cert:await bounded(c.testCertificate,65536),key:await bounded(c.testKey,65536),
    requestTimeout:10000,headersTimeout:8000,maxHeaderSize:8192
  },request):httpServer({requestTimeout:10000,headersTimeout:8000,maxHeaderSize:8192},request)
  server.maxConnections=128
  const socketSet=new Set()
  server.on('upgrade',(req,socket,head)=>{
    const origin=req.headers.origin
    if(!proxyOK(req)||req.url!=='/ws'||(origin&&!c.allowedOrigins.includes(origin))||
      socketSet.size>=128||!limit(req.socket.remoteAddress)){counters.rejected++;socket.destroy();return}
    tracker.ws.handleUpgrade(req,socket,head,ws=>{
      socketSet.add(ws); ws.once('close',()=>socketSet.delete(ws))
      tracker.ws.emit('connection',ws,req)
    })
  })
  await new Promise((ok,fail)=>{server.once('error',fail);server.listen(c.trackerPort,c.trackerBind,ok)})
  // Seed from the already-verified local file. Suppress even a possible
  // automatic HTTPS webseed request by omitting url-list internally. Raw
  // info (and both trackers) is still byte-for-byte identical to the
  // signed distributable torrent the native/browser downloaders receive.
  const internal=Buffer.concat([Buffer.from('d'),bencode('announce'),bencode(c.endpoints.nativeTracker),
    bencode('announce-list'),bencode([[c.endpoints.nativeTracker],[c.endpoints.webTracker]]),
    bencode('info'),meta.rawInfo,Buffer.from('e')])
  assert(inspectTorrent(internal).infoHash===meta.infoHash,'internal discovery changed info hash')
  globalThis.WEBTORRENT_ANNOUNCE=[] // no default public trackers
  const client=new WebTorrent({dht:false,lsd:false,utPex:false,natUpnp:false,natPmp:false,
    utp:true,seedOutgoingConnections:true,maxConns:c.maxConnections,torrentPort:c.peerPort,
    uploadLimit:c.uploadLimit,downloadLimit:-1,
    tracker:{rtcConfig:{iceServers:[],bindAddress:c.rtcBind,portRangeBegin:c.rtcPortBegin,
      portRangeEnd:c.rtcPortEnd,enableIceTcp:false}}
  })
  assert(WebTorrent.WEBRTC_SUPPORT===true,'native WebRTC unavailable')
  assert(WebTorrent.UTP_SUPPORT===true&&client.utp,'native uTP unavailable')
  client.on('error',()=>{say('client-error');process.exitCode=6;stop()})
  const transport={}
  const torrent=client.add(internal,{path:c.dataDir,store:readOnlyStore(meta,verified),skipVerify:false,storeCacheSlots:1,destroyStoreOnDestroy:false})
  torrent.on('wire',wire=>{
    const type=wire.type
    if(!['webrtc','tcpIncoming','tcpOutgoing','utpIncoming','utpOutgoing'].includes(type)){wire.destroy();return}
    transport[type]??=0
    say('wire',{type})
    wire.on('upload',n=>{if(Number.isSafeInteger(n)&&n>0)transport[type]+=n})
  })
  torrent.on('error',()=>{say('torrent-error');process.exitCode=7;stop()})
  function metric(){say('metrics',{transport:{...transport},total:torrent.uploaded||0,
    connections:torrent.numPeers||0,rss:process.memoryUsage().rss,...counters})}
  let ready=false
  function announceReady(){
    if(ready)return
    assert(torrent.infoHash===meta.infoHash&&torrent.done,'file not completely verified')
    ready=true;say('ready',{seedPort:client.torrentPort,infohash:meta.infoHash,
      maxConnections:c.maxConnections,uploadLimit:c.uploadLimit,configuredCeiling:SERVICE_UPLOAD_LIMIT,
      tcp:true,utp:client.utp,webrtc:true,networkNamespace:ns})
  }
  torrent.on('ready',()=>{say('store-verified',{downloaded:torrent.downloaded,length:torrent.length});if(torrent.downloaded!==torrent.length){process.exitCode=9;stop()}})
  torrent.on('done',announceReady)
  if(torrent.done)announceReady()
  const timer=setInterval(metric,c.fixture?500:30000)
  let stopping=false
  function stop(){
    if(stopping)return
    stopping=true;clearInterval(timer);metric()
    for(const socket of socketSet)socket.terminate()
    server.close()
    client.destroy(()=>{say('stopped');process.exit(process.exitCode||0)})
    setTimeout(()=>process.exit(process.exitCode||8),8000).unref()
  }
  process.on('SIGTERM',stop);process.on('SIGINT',stop)
}
start().catch(e=>{say('fatal',{reason:String(e.message).replace(/\b(?:https?|wss?):\/\/\S+/g,'[url]')});process.exit(2)})
