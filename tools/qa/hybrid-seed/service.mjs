// Deliberately independent of all existing system services. Start is opt-in.
import { readFile, lstat, realpath, readlink } from 'node:fs/promises'
import { performance } from 'node:perf_hooks'
import { readOnlyStore } from './readonly-store.mjs'
import WebTorrent from 'webtorrent'
import { startTracker } from './tracker-core.mjs'
import { inspectTorrent, validateConfig, verifySeedFile, bencode, SERVICE_UPLOAD_LIMIT } from './contract.mjs'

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
  const localTracker=(c.role||'combined')==='combined'?await startTracker(c,[meta.infoHash],say):null
  const counters=localTracker?.counters||{}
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
    tracker:{rtcConfig:{iceServers:(c.rtcIceServers||[]).map(urls=>({urls})),bindAddress:c.rtcBind,portRangeBegin:c.rtcPortBegin,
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
      tcp:true,utp:client.utp,webrtc:true,trackerRole:localTracker?'combined-fixture':'external',networkNamespace:ns})
  }
  torrent.on('ready',()=>{say('store-verified',{downloaded:torrent.downloaded,length:torrent.length});if(torrent.downloaded!==torrent.length){process.exitCode=9;stop()}})
  torrent.on('done',announceReady)
  if(torrent.done)announceReady()
  const timer=setInterval(metric,c.fixture?500:30000)
  let stopping=false
  function stop(){
    if(stopping)return
    stopping=true;clearInterval(timer);metric()
    localTracker?.close()
    client.destroy(()=>{say('stopped');process.exit(process.exitCode||0)})
    setTimeout(()=>process.exit(process.exitCode||8),8000).unref()
  }
  process.on('SIGTERM',stop);process.on('SIGINT',stop)
}
start().catch(e=>{say('fatal',{reason:String(e.message).replace(/\b(?:https?|wss?):\/\/\S+/g,'[url]')});process.exit(2)})
