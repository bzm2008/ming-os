import test from 'node:test'
import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import { mkdtemp, writeFile, symlink, rm, realpath } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { bencode, inspectTorrent, replaceDiscovery, verifySeedFile, validateConfig } from './contract.mjs'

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
test('disabled by default and deployment limits are global/fail closed',()=>{
  const cfg={enabled:true,fixture:false,trackerBind:'127.0.0.1',trackerPort:18081,peerPort:51440,
    rtcBind:'10.0.0.2',rtcPortBegin:42000,rtcPortEnd:42127,uploadLimit:12582912,maxConnections:48,
    dataDir:'/srv/ming-hybrid/data',torrents:[{path:'/srv/ming-hybrid/release.torrent',sha256:'a'.repeat(64),torrentSha256:'b'.repeat(64),infohash:'c'.repeat(40),size:payload.length,filename:'sample.bin'}],
    endpoints,allowedOrigins:['https://sca-hub.cn'],trustProxy:false}
  assert.throws(()=>validateConfig({...cfg,enabled:false}),/disabled/)
  assert.throws(()=>validateConfig({...cfg,uploadLimit:12582913}))
  assert.throws(()=>validateConfig({...cfg,trustProxy:true}))
  assert.throws(()=>validateConfig({...cfg,allowedOrigins:['*']}))
  assert.throws(()=>validateConfig({...cfg,torrents:[cfg.torrents[0],cfg.torrents[0]]}))
  assert.equal(validateConfig(cfg).uploadLimit,12582912)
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
