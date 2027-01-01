import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import { createRequire } from 'node:module'
import WebTorrent from 'webtorrent'
import Peer from '@thaunknown/simple-peer'
const require=createRequire(import.meta.url)
const utp=require('utp-native')
const sample=Buffer.alloc(16384,0x7a)
const sha=b=>createHash('sha256').update(b).digest('hex')
assert(WebTorrent.WEBRTC_SUPPORT===true&&WebTorrent.UTP_SUPPORT===true)
let timer=setTimeout(()=>{console.error('native transport deadline');process.exit(8)},30000)
const rtc=new Promise((resolve,reject)=>{
  const options={trickle:false,config:{iceServers:[]}}
  const a=new Peer({...options,initiator:true}),b=new Peer(options)
  a.on('signal',sig=>b.signal(sig));b.on('signal',sig=>a.signal(sig))
  a.on('error',reject);b.on('error',reject)
  a.once('connect',()=>a.send(sample))
  b.once('data',data=>{assert.equal(sha(data),sha(sample));a.destroy();b.destroy();resolve({bytes:data.length,sha256:sha(data),actualChannel:true})})
})
const native=new Promise((resolve,reject)=>{
  const s=utp.createServer(sock=>{sock.on('error',reject);sock.pipe(sock)})
  s.on('error',reject)
  s.listen(0,'127.0.0.1',()=>{
    const c=utp.connect(s.address().port,'127.0.0.1'), chunks=[]
    c.on('error',reject);c.on('data',d=>chunks.push(d))
    c.on('end',()=>{const data=Buffer.concat(chunks);assert.equal(sha(data),sha(sample));c.destroy();s.close();resolve({bytes:data.length,sha256:sha(data),actualUtp:true})})
    c.end(sample)
  })
})
const [rtcResult,utpResult]=await Promise.all([rtc,native])
clearTimeout(timer)
console.log(JSON.stringify({node:process.version,webtorrent:WebTorrent.VERSION,webrtc:rtcResult,utp:utpResult,passed:true}))
setTimeout(()=>process.exit(0),250).unref()
