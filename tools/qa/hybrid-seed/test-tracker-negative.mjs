import WebSocket from 'ws'
import {readFile} from 'node:fs/promises'
import {join} from 'node:path'
import assert from 'node:assert/strict'
const dir=process.argv[2]
assert(process.env.MING_HYBRID_SPLIT==='1'&&dir?.startsWith('/tmp/ming-hybrid-'))
const ident=JSON.parse(await readFile(join(dir,'identity.json')))
const hash=Buffer.from(ident.infohash,'hex').toString('latin1')
for(const [label,p] of [['wrong-hash',{action:'announce',info_hash:'a'.repeat(20),peer_id:'b'.repeat(20)}],
                        ['scrape',{action:'scrape',info_hash:hash}],['wrong-peer',{action:'announce',info_hash:hash,peer_id:'x'}]]){
  await new Promise((resolve,reject)=>{
    const t=setTimeout(()=>{ws.terminate();reject(Error('negative WS deadline'))},5000)
    const ws=new WebSocket('wss://10.206.23.3:18081/ws')
    ws.on('open',()=>ws.send(JSON.stringify(p)))
    ws.on('message',()=>{clearTimeout(t);reject(Error('unsafe WS request got response'));ws.terminate()})
    ws.on('error',e=>{clearTimeout(t);reject(e)})
    ws.on('close',()=>{clearTimeout(t);resolve()})
  })
  console.log(JSON.stringify({event:'rejected',label}))
}
