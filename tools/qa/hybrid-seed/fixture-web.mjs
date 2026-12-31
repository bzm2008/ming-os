// Local-only HTTPS page and exact Range/CORS webseed. No other files served.
import { createServer } from 'node:https'
import { readFile, createReadStream } from 'node:fs'
import { readFile as read } from 'node:fs/promises'
import { resolve, join } from 'node:path'

const dir=process.argv[2]
if(!dir?.startsWith('/tmp/ming-hybrid-')||process.argv.length!==3||process.env.MING_HYBRID_ARM!=='reviewed')throw new Error('fixture guard')
const opts={key:await read(join(dir,'fixture.key')),cert:await read(join(dir,'fixture.crt'))}
const identity=JSON.parse(await read(join(dir,'identity.json'),'utf8'))
const source=join(dir,'seed','sample.bin')
const page='<!doctype html><meta charset=utf-8><title>Ming hybrid QA</title><script type="module" src="/browser-runtime.js"></script>'
const staticFiles={
  '/browser-runtime.js':resolve('browser-runtime.js'),
  '/webtorrent.min.js':resolve('node_modules/webtorrent/dist/webtorrent.min.js'),
  '/probe.torrent':join(dir,'probe.torrent'),
  '/identity.json':join(dir,'identity.json')
}
let allowed=false, rangeRequests=0, delivered=0
const show=()=>console.log(JSON.stringify({event:'webseed',rangeRequests,delivered,allowed}))
const site=createServer(opts,(req,res)=>{
  const path=req.url
  if(path==='/'&&req.method==='GET'){res.setHeader('Content-Type','text/html');res.end(page);return}
  if(req.method==='GET'&&Object.hasOwn(staticFiles,path)){
    res.setHeader('Content-Type',path.endsWith('.js')?'application/javascript':path.endsWith('.json')?'application/json':'application/x-bittorrent')
    createReadStream(staticFiles[path]).pipe(res);return
  }
  res.writeHead(404).end()
})
const seeds=createServer(opts,(req,res)=>{
  res.setHeader('Access-Control-Allow-Origin','https://10.206.23.1:18083')
  res.setHeader('Access-Control-Allow-Methods','GET, HEAD, OPTIONS')
  res.setHeader('Access-Control-Allow-Headers','Range')
  res.setHeader('Access-Control-Expose-Headers','Content-Length, Content-Range, Accept-Ranges')
  res.setHeader('Accept-Ranges','bytes')
  if(req.method==='OPTIONS'){res.writeHead(204).end();return}
  if(req.url!=='/sample.bin'){res.writeHead(404).end();return}
  if(!allowed){res.writeHead(503).end();show();return}
  if(req.method==='HEAD'){res.setHeader('Content-Length',identity.size);res.end();return}
  const found=/^bytes=(\d+)-(\d+)$/.exec(req.headers.range||'')
  if(req.method!=='GET'||!found){res.writeHead(416).end();return}
  const start=Number(found[1]),end=Number(found[2])
  if(!Number.isSafeInteger(start)||!Number.isSafeInteger(end)||start<0||end<start||end>=identity.size){res.writeHead(416).end();return}
  rangeRequests++;delivered+=end-start+1
  res.writeHead(206,{'Content-Range':`bytes ${start}-${end}/${identity.size}`,'Content-Length':end-start+1,
    'Content-Type':'application/octet-stream'})
  createReadStream(source,{start,end}).pipe(res)
})
process.on('SIGUSR1',()=>{allowed=true;show()})
process.on('SIGTERM',()=>{show();site.close();seeds.close();setTimeout(()=>process.exit(0),500).unref()})
await Promise.all([new Promise(r=>site.listen(18083,'10.206.23.1',r)),new Promise(r=>seeds.listen(18082,'10.206.23.1',r))])
console.log(JSON.stringify({event:'ready'}))
