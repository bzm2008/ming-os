// Shared signaling implementation. There is no payload transport here.
import { createServer as httpServer } from 'node:http'
import { createServer as httpsServer } from 'node:https'
import { Server as Tracker } from 'bittorrent-tracker'
import { readFile, lstat, realpath } from 'node:fs/promises'
import { capAnnounceParams,nativeQueryShape,trustedTrackerClient,wsAnnounceShape,trackerOriginAllowed } from './contract.mjs'
const bounded=async(path,max)=>{
  if(typeof path!=='string'||await realpath(path)!==path)throw Error('unsafe local path')
  const st=await lstat(path)
  if(!st.isFile()||st.isSymbolicLink()||st.size<1||st.size>max)throw Error('unsafe local file')
  return readFile(path)
}
export async function startTracker(c,hashes,say){
  const permitted=new Set(hashes)
  const counters={rejected:0,accepted:0,cappedNativeAnnounces:0,httpAccepted:0,wsAccepted:0,completeOffersSuppressed:0}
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
      const requested=params.numwant,offers=Array.isArray(params.offers)?params.offers.length:0
      if(!capAnnounceParams(hash,params,permitted,limit)){
        counters.rejected++; return cb(new Error('announce rejected'))
      }
      if(params.type==='http'&&requested!==params.numwant)counters.cappedNativeAnnounces++
      if(params.type==='ws'&&params.left===0&&offers>0&&params.numwant===0)counters.completeOffersSuppressed+=offers
      counters.accepted++; counters[params.type==='http'?'httpAccepted':'wsAccepted']++; cb(null)
    }})
  tracker.on('warning',()=>{})
  tracker.on('error',()=>say('tracker-error'))
  const proxyOK=req=>trustedTrackerClient(req,c)!==null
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
    if(!proxyOK(req)||req.url!=='/ws'||!trackerOriginAllowed(c,origin)||
      socketSet.size>=128||!limit(trustedTrackerClient(req,c))){counters.rejected++;socket.destroy();return}
    tracker.ws.handleUpgrade(req,socket,head,ws=>{
      socketSet.add(ws); ws.once('close',()=>socketSet.delete(ws))
      tracker.ws.emit('connection',ws,req)
      // Pinned tracker supports scrape and arbitrary announces by default.
      // Replace its message listener with an allowlisted announce-only guard;
      // keep onMessageBound correct for the library's own close cleanup.
      const original=ws.onMessageBound
      if(typeof original!=='function'){ws.terminate();return}
      ws.removeListener('message',original)
      let fixedPeerId=null
      ws.onMessageBound=raw=>{
        if(!wsAnnounceShape(raw,permitted,fixedPeerId)){counters.rejected++;ws.terminate();return}
        if(!fixedPeerId)fixedPeerId=JSON.parse(raw.toString()).peer_id
        original(raw)
      }
      ws.on('message',ws.onMessageBound)
    })
  })
  await new Promise((ok,fail)=>{server.once('error',fail);server.listen(c.trackerPort,c.trackerBind,ok)})
  return {counters, hash:hashes[0], close(){
    for(const socket of socketSet)socket.terminate()
    server.close()
    tracker.close(()=>{})
  }}
}
