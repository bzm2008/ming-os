import {createCipheriv,createHash} from 'node:crypto'
import {mkdir,writeFile} from 'node:fs/promises'
import {join} from 'node:path'
import {bencode,inspectTorrent,replaceDiscovery} from '../contract.mjs'
const dir=process.argv[2];if(!dir.startsWith('/tmp/ming-hybrid-speed-'))throw Error('fixture only')
const file='sample.bin',size=16*1024**2,pieceLength=4*1024**2
const cipher=createCipheriv('aes-256-ctr',Buffer.alloc(32,19),Buffer.alloc(16,23))
const bytes=Buffer.concat([cipher.update(Buffer.alloc(size)),cipher.final()])
const sha=(b,a='sha256')=>createHash(a).update(b).digest('hex')
const pieces=[];for(let i=0;i<size;i+=pieceLength)pieces.push(createHash('sha1').update(bytes.subarray(i,i+pieceLength)).digest())
const dataDir=join(dir,'seed');await mkdir(dataDir)
await writeFile(join(dataDir,file),bytes,{mode:0o440,flag:'wx'})
const original=bencode({info:{length:size,name:file,'piece length':pieceLength,pieces:Buffer.concat(pieces),private:1}})
const endpoints={nativeTracker:'https://10.206.23.3:18081/announce',webTracker:'wss://10.206.23.3:18081/ws',webseed:'https://10.206.23.1:18082/sample.bin'}
const raw=replaceDiscovery(original,endpoints);const meta=inspectTorrent(raw),path=join(dir,'probe.torrent');await writeFile(path,raw,{mode:0o440,flag:'wx'})
const spec={path,sha256:sha(bytes),torrentSha256:sha(raw),infohash:meta.infoHash,size,filename:file,pieceLength}
const {pieceLength:unused,...t}=spec
await writeFile(join(dir,'identity.json'),JSON.stringify({...spec,dynamic:process.env.MING_HYBRID_DYNAMIC==='1'}),{mode:0o440})
await writeFile(join(dir,'config.json'),JSON.stringify({enabled:true,fixture:true,role:'seed',peerPort:51440,rtcBind:'10.206.23.1',rtcPortBegin:42000,rtcPortEnd:42127,uploadLimit:12582912,maxConnections:16,dataDir,torrents:[t],endpoints}),{mode:0o600})
await writeFile(join(dir,'tracker-config.json'),JSON.stringify({enabled:true,fixture:true,role:'tracker',trackerBind:'10.206.23.3',trackerPort:18081,trustProxy:false,allowedOrigins:['https://10.206.23.3:18083'],allowedInfohashes:[spec.infohash],testCertificate:join(dir,'fixture.crt'),testKey:join(dir,'fixture.key')}),{mode:0o600})
console.log(JSON.stringify({sha256:spec.sha256,infohash:spec.infohash,size,pieceLength}))
