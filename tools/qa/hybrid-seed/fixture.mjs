import { createCipheriv, createHash } from 'node:crypto'
import { mkdir, writeFile, readFile } from 'node:fs/promises'
import { join } from 'node:path'
import { bencode, inspectTorrent, replaceDiscovery } from './contract.mjs'

const dir=process.argv[2]
if(!dir||!dir.startsWith('/tmp/ming-hybrid-')||process.argv.length!==3)throw new Error('fixture guard')
const token=(await readFile('request','utf8')).trim(),split=/^split-lab-0[1234]$/.test(token)
const pairOnly=token==='hybrid-lab-04'||split
const file='sample.bin', size=(pairOnly?64:32)*1024**2, pieceLength=256*1024
const cipher=createCipheriv('aes-256-ctr',Buffer.alloc(32,19),Buffer.alloc(16,23))
const bytes=Buffer.concat([cipher.update(Buffer.alloc(size)),cipher.final()])
const pieces=[]
const sha=(v,alg='sha256')=>createHash(alg).update(v).digest('hex')
for(let i=0;i<bytes.length;i+=pieceLength)pieces.push(createHash('sha1').update(bytes.subarray(i,i+pieceLength)).digest())
const dataDir=join(dir,'seed')
await mkdir(dataDir)
await writeFile(join(dataDir,file),bytes,{mode:0o440,flag:'wx'})
const original=bencode({info:{length:size,name:file,'piece length':pieceLength,pieces:Buffer.concat(pieces),private:1}})
const trackerHost=split?'10.206.23.3':'10.206.23.1'
const endpoints={nativeTracker:'https://'+trackerHost+':18081/announce',
  webTracker:'wss://'+trackerHost+':18081/ws',webseed:'https://10.206.23.1:18082/sample.bin'}
const torrent=replaceDiscovery(original,endpoints)
const torrentPath=join(dir,'probe.torrent')
await writeFile(torrentPath,torrent,{mode:0o440,flag:'wx'})
const meta=inspectTorrent(torrent)
const spec={path:torrentPath,sha256:sha(bytes),torrentSha256:sha(torrent),infohash:meta.infoHash,size,filename:file}
const config={enabled:true,fixture:true,trackerBind:'10.206.23.1',trackerPort:18081,
  peerPort:51440,rtcBind:'10.206.23.1',rtcPortBegin:42000,rtcPortEnd:42127,uploadLimit:12582912,
  maxConnections:16,trustProxy:false,dataDir,torrents:[spec],endpoints,allowedOrigins:['https://10.206.23.1:18083'],
  testCertificate:join(dir,'fixture.crt'),testKey:join(dir,'fixture.key')}
if(split){
  config.role='seed'
  for(const k of ['trackerBind','trackerPort','trustProxy','allowedOrigins','testCertificate','testKey'])delete config[k]
  await writeFile(join(dir,'tracker-config.json'),JSON.stringify({
    enabled:true,fixture:true,role:'tracker',trackerBind:trackerHost,trackerPort:18081,
    trustProxy:false,allowedOrigins:['https://10.206.23.1:18083'],allowedInfohashes:[spec.infohash],
    testCertificate:join(dir,'fixture.crt'),testKey:join(dir,'fixture.key')
  }),{mode:0o600,flag:'wx'})
}
await writeFile(join(dir,'config.json'),JSON.stringify(config),{mode:0o600,flag:'wx'})
const {path,...publicSpec}=spec
await writeFile(join(dir,'identity.json'),JSON.stringify(publicSpec),{flag:'wx'})
console.log(JSON.stringify(publicSpec))
