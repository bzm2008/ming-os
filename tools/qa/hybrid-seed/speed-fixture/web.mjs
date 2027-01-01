import {createServer} from 'node:https'
import {readFile} from 'node:fs/promises'
import {createReadStream} from 'node:fs'
import {join,resolve} from 'node:path'
const w=process.argv[2];if(!w?.startsWith('/tmp/ming-hybrid-speed-')||process.env.MING_HYBRID_SPEED!=='1')throw Error('fixture only')
const routes={'/vendor.js':resolve('speed-fixture/vendor.js'),'/witness.js':resolve('speed-fixture/witness.js'),'/src/lib/mingTorrentTransfer.js':resolve('speed-fixture/transfer.js'),'/lib/mingTorrentContract.js':resolve('speed-fixture/contract.js'),'/probe.torrent':join(w,'probe.torrent'),'/identity.json':join(w,'identity.json')}
const server=createServer({cert:await readFile(join(w,'fixture.crt')),key:await readFile(join(w,'fixture.key'))},(req,res)=>{
 if(req.method!=='GET'){res.writeHead(405).end();return}
 if(req.url==='/'){res.writeHead(200,{'Content-Type':'text/html'}).end('<!doctype html><meta charset=utf-8><script type=module src="/witness.js"></script>');return}
 if(!Object.hasOwn(routes,req.url)){res.writeHead(404).end();return}
 res.setHeader('Content-Type',req.url.endsWith('.js')?'application/javascript':req.url.endsWith('.json')?'application/json':'application/x-bittorrent')
 createReadStream(routes[req.url]).pipe(res)
})
server.listen(18083,'10.206.23.3',()=>console.log(JSON.stringify({event:'ready'})))
process.on('SIGTERM',()=>{server.close(()=>process.exit(0));setTimeout(()=>process.exit(0),1000).unref()})
