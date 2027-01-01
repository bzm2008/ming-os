// Independent, rootless signaling only. No ISO, media peers, or relay.
import { readFile,lstat,realpath,readlink } from 'node:fs/promises'
import { performance } from 'node:perf_hooks'
import { validateTrackerConfig } from './contract.mjs'
import { startTracker } from './tracker-core.mjs'
const assert=(v,m)=>{if(!v)throw Error(m)}
const say=(event,body={})=>process.stdout.write(JSON.stringify({event,ms:Math.round(performance.now()),...body})+'\n')
async function main(){
  assert(process.platform==='linux'&&process.getuid()!==0&&process.argv[2]==='--serve'&&process.argv.length===4&&
    process.env.MING_HYBRID_TRACKER_ARM==='reviewed','tracker not explicitly armed')
  const p=process.argv[3],st=await lstat(p)
  assert(st.isFile()&&!st.isSymbolicLink()&&await realpath(p)===p&&st.size<=16384,'unsafe tracker config')
  const c=validateTrackerConfig(JSON.parse(await readFile(p)))
  if(!c.fixture)assert(st.uid===0&&(st.mode&0o022)===0&&p==='/etc/ming-hybrid-tracker/config.json','unreviewed tracker config')
  const ns=await readlink('/proc/self/ns/net')
  const tracker=await startTracker(c,c.allowedInfohashes,say)
  const metric=()=>say('tracker-metrics',{...tracker.counters,rss:process.memoryUsage().rss,infohash:tracker.hash})
  say('ready',{role:'tracker-only',infohash:tracker.hash,networkNamespace:ns,noMedia:true})
  let timer=setInterval(metric,c.fixture?500:30000)
  const stop=()=>{if(!timer)return;clearInterval(timer);timer=null;metric();tracker.close();say('stopped');setTimeout(()=>process.exit(0),250).unref()}
  process.on('SIGTERM',stop);process.on('SIGINT',stop)
}
main().catch(e=>{say('fatal',{reason:String(e.message).slice(0,160)});process.exit(2)})
