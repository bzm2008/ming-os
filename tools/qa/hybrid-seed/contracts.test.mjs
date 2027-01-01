import test from 'node:test'
import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import { mkdtemp, writeFile, symlink, rm, realpath } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { bencode, inspectTorrent, replaceDiscovery, verifySeedFile, validateConfig, validateTrackerConfig, PRODUCTION_TRACKERS, PRODUCTION_STUN, PRODUCTION_ORIGINS, trackerOriginAllowed, trustedTrackerClient, wsAnnounceShape } from './contract.mjs'

const sha = (v, alg='sha256') => createHash(alg).update(v).digest('hex')
const payload = Buffer.alloc(65537, 17)
const chunks = [payload.subarray(0,65536),payload.subarray(65536)]
const info = {"length":payload.length,"name":"sample.bin","piece length":65536,
  "pieces":Buffer.concat(chunks.map(c=>createHash('sha1').update(c).digest()))}
const original = bencode({info,announce:"udp://127.0.0.1:1234/announce","url-list":"https://old.invalid/object.bin"})
const endpoints = {nativeTracker:"https://downloads.sca-hub.cn/ota/tracker/announce",webTracker:"wss://downloads.sca-hub.cn/ota/tracker/ws",
  webseed:"https://downloads.sca-hub.cn/objects/sample.bin"}
test('change only top-level discovery without changing raw info or v1 SHA1',()=>{
  const a=inspectTorrent(original)
  const updated=replaceDiscovery(original,endpoints)
  const b=inspectTorrent(updated)
  assert.equal(a.infoHash,b.infoHash)
  assert.deepEqual(a.rawInfo,b.rawInfo)
  assert.deepEqual(b.trackers,[endpoints.nativeTracker,endpoints.webTracker])
  assert.deepEqual(b.webseeds,[endpoints.webseed])
  assert.equal(b.infoHash,sha(a.rawInfo,'sha1'))
})
test('reject malformed, multi-file, noncanonical, v2 and path-like metadata',()=>{
  for (const bad of [
    bencode({info:{...info,files:[{length:1,path:['x']}]}}),
    bencode({info:{...info,name:'../../x'}}),
    bencode({info:{...info,name:'x/y'}}),
    bencode({info:{...info,'meta version':2}}),
    bencode({info:{...info,pieces:Buffer.alloc(20)}}),
    Buffer.concat([original,Buffer.from('e')]),
    Buffer.from('d4:infod1:xi1e1:xi2eee')
  ]) assert.throws(()=>inspectTorrent(bad))
})
test('verify actual file checksum and every piece; refuse symlink or mismatched data',async()=>{
  const dir=await mkdtemp(join(await realpath(tmpdir()),'ming-hybrid-contract-'))
  try {
    const meta=inspectTorrent(original), file=join(dir,meta.filename)
    await writeFile(file,payload)
    assert.equal((await verifySeedFile(dir,meta,sha(payload))).sha256,sha(payload))
    await assert.rejects(verifySeedFile(dir,meta,'0'.repeat(64)))
    await writeFile(file,payload.map(x=>x===17?18:x))
    await assert.rejects(verifySeedFile(dir,meta,'c'.repeat(64)),/piece/)
    await rm(file)
    await writeFile(join(dir,'target'),payload)
    await symlink(join(dir,'target'),file)
    await assert.rejects(verifySeedFile(dir,meta,sha(payload)))
  } finally {await rm(dir,{recursive:true,force:true})}
})
test('production seed and overseas tracker roles are separate and fail closed',()=>{
  const shaValue='a'.repeat(64)
  const cfg={enabled:true,fixture:false,role:'seed',peerPort:51440,
    rtcBind:'10.0.0.2',rtcPortBegin:42000,rtcPortEnd:42127,uploadLimit:12582912,maxConnections:16,
    rtcIceServers:[PRODUCTION_STUN],dataDir:'/srv/ming-hybrid/data',
    torrents:[{path:'/srv/ming-hybrid/release.torrent',sha256:shaValue,torrentSha256:'b'.repeat(64),infohash:'c'.repeat(40),size:payload.length,filename:'sample.iso'}],
    endpoints:{...PRODUCTION_TRACKERS,webseed:'https://downloads.sca-hub.cn/ota/'+shaValue+'.iso'}}
  assert.throws(()=>validateConfig({...cfg,enabled:false}),/disabled/)
  assert.throws(()=>validateConfig({...cfg,uploadLimit:12582913}))
  assert.throws(()=>validateConfig({...cfg,role:'combined'}))
  assert.throws(()=>validateConfig({...cfg,trackerBind:'127.0.0.1'}))
  assert.throws(()=>validateConfig({...cfg,maxConnections:64}))
  assert.throws(()=>validateConfig({...cfg,rtcIceServers:['turn:unknown.example:3478']}))
  assert.throws(()=>validateConfig({...cfg,endpoints}))
  assert.throws(()=>validateConfig({...cfg,torrents:[cfg.torrents[0],cfg.torrents[0]]}))
  assert.equal(validateConfig(cfg).uploadLimit,12582912)
  const tr={enabled:true,fixture:false,role:'tracker',trackerBind:'127.0.0.1',trackerPort:18081,
    allowedOrigins:[...PRODUCTION_ORIGINS],allowedInfohashes:['c'.repeat(40)],trustProxy:true,proxyAddress:'127.0.0.1',endpoints:PRODUCTION_TRACKERS}
  assert.equal(validateTrackerConfig(tr).role,'tracker')
  assert.equal(trackerOriginAllowed(tr,'https://sca-hub.cn'),true)
  assert.equal(trackerOriginAllowed(tr,'https://ming.sca-hub.cn'),true)
  assert.equal(trackerOriginAllowed(tr,undefined),true) // native Node seed; never a fuzzy origin match
  for(const origin of ['','null','http://sca-hub.cn','https://www.sca-hub.cn','https://downloads.sca-hub.cn','https://sca-hub.cn.evil.example','https://sca-hub.cn:443'])assert.equal(trackerOriginAllowed(tr,origin),false)
  for(const bad of [{enabled:false},{trustProxy:false},{trackerBind:'0.0.0.0'},{dataDir:'/tmp'},
    {allowedInfohashes:[]},{allowedInfohashes:['c'.repeat(40),'d'.repeat(40)]},{endpoints},
    {allowedOrigins:['*']},{allowedOrigins:['https://sca-hub.cn']},{allowedOrigins:[...PRODUCTION_ORIGINS,'https://other.example']},{proxyAddress:'10.0.0.2'}])assert.throws(()=>validateTrackerConfig({...tr,...bad}))
  const request=(socket,forwarded)=>({socket:{remoteAddress:socket},headers:{'x-forwarded-for':forwarded}})
  assert.equal(trustedTrackerClient(request('127.0.0.1','8.8.8.8'),tr),'8.8.8.8')
  for(const [ip,xff] of [['9.9.9.9','8.8.8.8'],['127.0.0.1','1.1.1.1,8.8.8.8'],['127.0.0.1','169.254.169.254'],['127.0.0.1','10.0.0.2'],['127.0.0.1',undefined]])assert.equal(trustedTrackerClient(request(ip,xff),tr),null)
})

test('WSS accepts one hash, announce only, no identity switching or malformed offer',()=>{
  const allowed=new Set(['a'.repeat(40)]), binary=Buffer.from('a'.repeat(40),'hex').toString('latin1')
  const valid={action:'announce',info_hash:binary,peer_id:'p'.repeat(20)}
  const check=(p,f=null)=>wsAnnounceShape(Buffer.from(JSON.stringify(p)),allowed,f)
  assert.equal(check(valid),true)
  assert.equal(check({...valid,action:'scrape'}),false)
  assert.equal(check({...valid,info_hash:'x'.repeat(20)}),false)
  assert.equal(check(valid,'q'.repeat(20)),false)
  assert.equal(check({...valid,offers:[{offer_id:'o'.repeat(20),offer:{type:'offer',sdp:'v=0'}}]}),true)
  assert.equal(check({...valid,offers:Array(31).fill({})}),false)
  assert.equal(check({...valid,answer:{type:'offer',sdp:'v=0'}}),false)
})
test('piece store reads only the verified file and refuses writes/deletion',async()=>{
  const {readOnlyStore}=await import('./readonly-store.mjs')
  const fs=await import('node:fs/promises')
  const path=await import('node:path')
  const base=await fs.mkdtemp(path.join(await fs.realpath('/tmp'),'ming-ro-'))
  try {
    const file=path.join(base,'sample.bin'), data=Buffer.from('abcdef')
    await fs.writeFile(file,data)
    const st=await fs.stat(file)
    const meta={filename:'sample.bin',pieceLength:4,size:data.length}
    const Store=readOnlyStore(meta,{path:file,dev:st.dev,ino:st.ino,mtimeMs:st.mtimeMs,ctimeMs:st.ctimeMs})
    const store=new Store(4,{files:[{path:'sample.bin'}],path:base,length:data.length})
    const get=(i,o)=>new Promise((ok,fail)=>store.get(i,o,(e,b)=>e?fail(e):ok(b)))
    assert.deepEqual(await get(0,{offset:1,length:2}),Buffer.from('bc'))
    assert.deepEqual(await get(1,{}),Buffer.from('ef'))
    await assert.rejects(get(1,{offset:0,length:3}))
    await assert.rejects(new Promise((ok,fail)=>store.put(0,Buffer.from('zzzz'),e=>e?fail(e):ok())))
    await new Promise((ok,fail)=>store.destroy(e=>e?fail(e):ok()))
    assert.deepEqual(await fs.readFile(file),data)
  } finally { await fs.rm(base,{recursive:true,force:true}) }
})

test('libtorrent default numwant=200 -> tracker parse clamps to 82 -> service bounds response to 60',async()=>{
  const {capAnnounceParams,nativeQueryShape}=await import('./contract.mjs')
  const allowed=new Set(['fixture-hash'])
  const charge=()=>true
  // Exact arithmetic of bittorrent-tracker 11.2.3 parse-http.js.
  const p={type:'http',numwant:Math.min(Number('200')||50,82)}
  assert.equal(p.numwant,82); assert.ok(p.numwant>60) // old filter's rejection
  assert.equal(capAnnounceParams('fixture-hash',p,allowed,charge),true)
  assert.equal(p.numwant,60)
  for(const numwant of [-1,1.2,NaN,83])assert.equal(capAnnounceParams('fixture-hash',{type:'http',numwant},allowed,charge),false)
  assert.equal(capAnnounceParams('other',{type:'http',numwant:82},allowed,charge),false)
  assert.equal(capAnnounceParams('fixture-hash',{type:'http',numwant:82},allowed,()=>false),false)
  assert.equal(capAnnounceParams('fixture-hash',{type:'ws',numwant:31,offers:Array(31)},allowed,charge),false)
  assert.equal(capAnnounceParams('fixture-hash',{type:'ws',numwant:5,offers:{}},allowed,charge),false)
  assert.equal(capAnnounceParams('fixture-hash',{type:'ws',numwant:5,offers:Array(5)},allowed,charge),true)
  assert.equal(nativeQueryShape('/announce?info_hash=%AB%CD&numwant=200'),true)
  for(const q of ['numwant=200&numwant=600','numwant=200&num%77ant=600','numwant=-1','numwant=foo','info_hash=%GG','peer_id=a&peer_id=b'])
    assert.equal(nativeQueryShape('/announce?'+q),false)
})

test('complete WS seed registers and answers; only unsolicited offers suppressed after limits',async()=>{
  const {capAnnounceParams}=await import('./contract.mjs'), permitted=new Set(['fixture-hash'])
  const offers=Array.from({length:5},()=>({offer:{type:'offer',sdp:'v=0'}}))
  const seed={type:'ws',left:0,numwant:5,event:'started',peer_id:'seed',offers,answer:{type:'answer',sdp:'v=0'},offer_id:'offer',to_peer_id:'downloader'}
  const accept=p=>capAnnounceParams('fixture-hash',p,permitted,()=>true)
  assert.equal(accept(seed),true)
  assert.deepEqual(seed.offers,[]);assert.equal(seed.numwant,0);assert.equal(seed.event,'started')
  assert.equal(seed.peer_id,'seed');assert.deepEqual(seed.answer,{type:'answer',sdp:'v=0'})
  assert.equal(seed.offer_id,'offer');assert.equal(seed.to_peer_id,'downloader')
  const browser={type:'ws',left:42,numwant:5,offers}
  assert.equal(accept(browser),true);assert.equal(browser.numwant,5);assert.equal(browser.offers,offers)
  const native={type:'http',left:0,numwant:50}
  assert.equal(accept(native),true);assert.equal(native.numwant,50)
  for(const bad of [{type:'ws',left:0,numwant:31,offers:Array(31)},{type:'ws',left:0,numwant:1,offers:{}},{type:'ws',left:0,numwant:-1}])assert.equal(accept(bad),false)
  assert.equal(capAnnounceParams('unknown',{type:'ws',left:0,numwant:5,offers},permitted,()=>true),false)
  assert.equal(capAnnounceParams('fixture-hash',{type:'ws',left:0,numwant:5,offers},permitted,()=>false),false)
})

test('two-domain fixture proxy accepts only two exact lab peers, production rejects the seam',()=>{
  const cfg={enabled:true,fixture:true,fixtureProxy:true,role:'tracker',
    trackerBind:'10.206.23.3',trackerPort:18081,trustProxy:true,proxyAddress:'10.206.23.3',
    allowedOrigins:['https://sca-hub.cn'],allowedInfohashes:['c'.repeat(40)],testCertificate:'/tmp/lab.crt',testKey:'/tmp/lab.key'}
  assert.equal(validateTrackerConfig(cfg).fixtureProxy,true)
  const req=(remote,xff)=>({socket:{remoteAddress:remote},headers:{'x-forwarded-for':xff}})
  for(const ip of ['10.206.23.1','10.206.23.2'])assert.equal(trustedTrackerClient(req('10.206.23.3',ip),cfg),ip)
  for(const ip of ['10.206.23.4','169.254.169.254','127.0.0.1','8.8.8.8','10.206.23.1,10.206.23.2'])assert.equal(trustedTrackerClient(req('10.206.23.3',ip),cfg),null)
  assert.equal(trustedTrackerClient(req('10.206.23.1','10.206.23.2'),cfg),null)
  assert.throws(()=>validateTrackerConfig({...cfg,proxyAddress:'10.206.23.2'}))
  const prod={...cfg,fixture:false,trackerBind:'127.0.0.1',proxyAddress:'127.0.0.1',endpoints:PRODUCTION_TRACKERS}
  assert.throws(()=>validateTrackerConfig(prod))
  assert.equal(trustedTrackerClient(req('127.0.0.1','10.206.23.1'),prod),null)
})

test('private replacement ip compatibility module contains only bounded IPv4 formatting',async()=>{
 const {default:ip}=await import('./vendor/ip-compat/index.cjs')
 assert.deepEqual(Object.keys(ip),['toString'])
 assert.equal(ip.toString(0),'0.0.0.0')
 assert.equal(ip.toString(0xffffffff),'255.255.255.255')
 assert.equal(ip.toString(0x7f000001),'127.0.0.1')
 assert.equal(ip.toString(Uint8Array.of(10,206,23,3)),'10.206.23.3')
 assert.equal(ip.toString(Uint8Array.of(9,1,2,3,4),1,4),'1.2.3.4')
 for(const v of [-1,0x100000000,1.5,Infinity,NaN,'123',{},null,undefined,new Uint8Array(3),new Uint8Array(5),new Uint8Array(16)])assert.throws(()=>ip.toString(v))
 assert.throws(()=>ip.toString(Uint8Array.of(1,2,3,4),1,4))
 assert.throws(()=>ip.toString(Uint8Array.of(1,2,3,4),0,3))
 assert.throws(()=>ip.toString(new Uint8Array(16),0,16))
 assert.throws(()=>ip.toString(Uint8Array.of(1,2,3,4),-1,4))
 assert.equal(ip.isPublic,undefined);assert.equal(ip.isPrivate,undefined)
})
