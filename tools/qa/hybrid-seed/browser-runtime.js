// In real Chromium, not a Node WebRTC fake.
const NativeRTC=globalThis.RTCPeerConnection
const connections=[]
globalThis.RTCPeerConnection=class WatchedRTC extends NativeRTC{
  constructor(...args){super(...args);connections.push(this)}
}
globalThis.WEBTORRENT_ANNOUNCE=[]
const imported=await import('/webtorrent.min.js')
const WT=imported.default||globalThis.WebTorrent
if(typeof WT!=='function')throw new Error('WebTorrent browser bundle export missing')
globalThis.runWitness=async phase=>{
  const expected=await (await fetch('/identity.json')).json()
  const descriptor=await (await fetch('/probe.torrent')).arrayBuffer()
  const descriptorDigest=Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256',descriptor)),x=>x.toString(16).padStart(2,'0')).join('')
  if(descriptorDigest!==expected.torrentSha256)throw new Error('wrong metainfo')
  const client=new WT({dht:false,lsd:false,utPex:false,natUpnp:false,natPmp:false,maxConns:4,
    tracker:phase==='rtc'?{rtcConfig:{iceServers:[]}}:false,webSeeds:phase==='webseed'})
  const byWire={}
  try{
    const result=await new Promise((ok,fail)=>{
      client.on('error',fail)
      const torrent=client.add(new Uint8Array(descriptor),{storeCacheSlots:1})
      torrent.on('wire',wire=>{
        byWire[wire.type]??=0
        wire.on('download',n=>{byWire[wire.type]+=n})
      })
      torrent.on('error',fail)
      const timer=setTimeout(()=>fail(new Error('browser transfer deadline')),120000)
      torrent.on('done',async()=>{
        try{
          clearTimeout(timer)
          const infoHash=torrent.infoHash
          if(torrent.files.length!==1||torrent.files[0].name!==expected.filename||infoHash!==expected.infohash)
            throw new Error('browser torrent identity mismatch')
          const bytes=await torrent.files[0].arrayBuffer()
          const digest=Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256',bytes)),x=>x.toString(16).padStart(2,'0')).join('')
          if(digest!==expected.sha256||bytes.byteLength!==expected.size)throw new Error('browser SHA256/length mismatch')
          let rtcBytes=0,rtcChannels=0,udp=false
          for(const conn of connections){
            try {
              const stats=await conn.getStats()
              for(const s of stats.values()){
                if(s.type==='data-channel'&&s.bytesReceived>0){rtcBytes+=s.bytesReceived;rtcChannels++}
                if(s.type==='candidate-pair'&&s.state==='succeeded'&&s.nominated){
                  const local=stats.get(s.localCandidateId)
                  if(local?.protocol==='udp')udp=true
                }
              }
            }catch{}
          }
          if(phase==='rtc'&&(!(byWire.webrtc>=expected.size)||rtcBytes<expected.size||!rtcChannels||!udp||
            Object.keys(byWire).some(k=>k!=='webrtc'&&byWire[k]>0)))throw new Error('WebRTC-only payload not proven: '+JSON.stringify({byWire,rtcBytes,rtcChannels,udp}))
          if(phase==='webseed'&&(!(byWire.webSeed>=expected.size)||rtcBytes>0))throw new Error('HTTPS-only payload not proven: '+JSON.stringify({byWire,rtcBytes}))
          ok({phase,bytes:bytes.byteLength,sha256:digest,infoHash,byWire,rtcBytes,rtcChannels,udp})
        }catch(e){fail(e)}
      })
    })
    return result
  }finally{await new Promise(r=>client.destroy(r))}
}
