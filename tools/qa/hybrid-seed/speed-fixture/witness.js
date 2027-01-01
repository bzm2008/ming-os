// Actual Chrome with exact production vendor and OPFS disk store from 343505c.
import {openDiskPieceStore} from '/src/lib/mingTorrentTransfer.js'
const Native=RTCPeerConnection,pcs=[]
globalThis.RTCPeerConnection=class extends Native{
 constructor(...args){super(...args);pcs.push(this)}
 getStats(...args){return globalThis.__speedForceUnknown?Promise.resolve(new Map()):super.getStats(...args)}
}
globalThis.WEBTORRENT_ANNOUNCE=[]
const {default:WT}=await import('/vendor.js')
const digest=async(a)=>Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256',a)),x=>x.toString(16).padStart(2,'0')).join('')
globalThis.runSpeedWitness=async()=>{
 const spec=await (await fetch('/identity.json')).json()
 const raw=await(await fetch('/probe.torrent')).arrayBuffer()
 if(await digest(raw)!==spec.torrentSha256)throw Error('metadata mismatch')
 const store=await openDiskPieceStore({size:spec.size},{pieceLength:spec.pieceLength},new AbortController().signal)
 const writes=[],rtt=[],times=[],requests=[],heartbeat=[],wireCounters={},adapt=[]
 const base=store.write.bind(store)
 store.write=async(...args)=>{const a=performance.now();const r=await base(...args);writes.push(performance.now()-a);return r}
 const client=new WT({dht:false,lsd:false,utPex:false,natUpnp:false,natPmp:false,maxConns:12,tracker:{rtcConfig:{iceServers:[]}},webSeeds:false,seedOutgoingConnections:false})
 let sampler,torrent,uiTimer,lastAdapt=null,released=!spec.dynamic
 try {
  const answer=await new Promise((resolve,reject)=>{
   const timeout=setTimeout(()=>reject(Error('data timeout')),spec.dynamic?170000:120000)
   client.on('error',reject)
   torrent=client.add(new Uint8Array(raw),{preloadedStore:store,storeCacheSlots:0,destroyStoreOnDestroy:false,deselect:true,maxWebConns:2},item=>{
     if(item.infoHash!==spec.infohash||item.files.length!==1||item.length!==spec.size||item.pieceLength!==spec.pieceLength||item.files[0].name!==spec.filename)return reject(Error('wrong info'))
     if(spec.dynamic)globalThis.releaseSpeedWitness=()=>{released=true;item.files[0].select();return true}
     else item.files[0].select()
   })
   torrent.on('wire',wire=>{wireCounters[wire.type]??=0;wire.on('download',n=>{if(n>0){wireCounters[wire.type]+=n;times.push([performance.now(),n])}})})
   torrent.on('error',reject)
   let lastUi=performance.now()
   uiTimer=setInterval(()=>{const now=performance.now();if(times.length)heartbeat.push(Math.max(0,now-lastUi-100));lastUi=now},100)
   sampler=setInterval(async()=>{
     if(spec.dynamic&&!released)for(const wire of torrent.wires||[])torrent._updateWire(wire)
     const a=(torrent.wires||[]).find(w=>w._mingRtcWindow)?._mingRtcWindow
     if(a){
       const state={active:a.active,good:a.good,rttMs:a.rttMs,floorUses:a.floorUses||0}
       const key=JSON.stringify(state)
       if(key!==lastAdapt){adapt.push(state);lastAdapt=key;if(spec.dynamic)console.log('ADAPT:'+key)}
     }
     if(times.length){const num=(torrent.wires||[]).reduce((n,w)=>n+(w.requests?.length||0),0);requests.push(num)}
     for(const pc of pcs)try{for(const x of (await pc.getStats()).values())if(x.type==='candidate-pair'&&x.state==='succeeded'&&x.nominated&&Number.isFinite(x.currentRoundTripTime))rtt.push(x.currentRoundTripTime*1000)}catch{}
   },200)
   torrent.on('done',async()=>{
    try {
     clearTimeout(timeout);clearInterval(sampler);clearInterval(uiTimer);await store.idle()
     const bytes=new Uint8Array(spec.size) // 16MiB synthetic test only, not production saving path.
     let pos=0;for(let i=0;i<Math.ceil(spec.size/spec.pieceLength);i++){const p=await store.read(i);bytes.set(p,pos);pos+=p.length}
     const fullSHA=await digest(bytes)
     if(pos!==spec.size||fullSHA!==spec.sha256||wireCounters.webrtc!==spec.size||Object.keys(wireCounters).some(x=>x!=='webrtc'&&wireCounters[x]>0))throw Error('incomplete or wrong transport/SHA')
     let rtcBytes=0,channels=0,udp=false
     for(const pc of pcs)try{const stats=await pc.getStats();for(const x of stats.values()){
       if(x.type==='data-channel'&&x.bytesReceived>0){rtcBytes+=x.bytesReceived;channels++}
       if(x.type==='candidate-pair'&&x.state==='succeeded'&&x.nominated&&stats.get(x.localCandidateId)?.protocol==='udp')udp=true
      }}catch{}
     if(!udp||rtcBytes<spec.size||channels!==1||!times.length)throw Error('native WebRTC witness absent')
     const elapsed=(times.at(-1)[0]-times[0][0])/1000
     const bytesSinceFirst=times.slice(1).reduce((a,v)=>a+v[1],0)
     let sum=0,tailIndex=times.findIndex(([,n])=>(sum+=n)>=4*1024**2)
     const tailElapsed=(times.at(-1)[0]-times[tailIndex][0])/1000
     const tailBytes=times.slice(tailIndex+1).reduce((a,v)=>a+v[1],0)
     const sorted=rtt.slice().sort((a,b)=>a-b),h=heartbeat.slice().sort((a,b)=>a-b)
     resolve({event:'complete',sha256:fullSHA,infohash:spec.infohash,bytes:pos,pieceLength:spec.pieceLength,
       elapsed_seconds:elapsed,payload_Bps:Math.round(bytesSinceFirst/elapsed),tail12MiB_Bps:Math.round(tailBytes/tailElapsed),tail_seconds:tailElapsed,tailBytes,maxPayloadBlock:Math.max(...times.map(v=>v[1])),firstPayloadMs:times[0][0],rtcBytes,channels,udp,
       messages:times.length,opfsWriteMs:writes,requestQueuePeak:Math.max(0,...requests),heartbeatP95Ms:h[Math.floor(h.length*.95)]??null,heartbeatMaxMs:h.at(-1)??null,rttMsMedian:sorted[Math.floor(sorted.length/2)]??null,rttSamples:sorted.length,adaptiveSamples:adapt.length,enabledSamples:adapt.filter(x=>x.active).length,adaptiveFloorUses:Math.max(0,...adapt.map(x=>x.floorUses)),adaptiveStates:adapt})
    }catch(e){reject(e)}
   })
  })
  return answer
 }finally{clearInterval(sampler);clearInterval(uiTimer);await new Promise(r=>client.destroy(r));await store.dispose()}
}
