// Exact browser-only adaptive alternative, derived from pinned production vendor.
import {readFile,writeFile} from 'node:fs/promises'
import {createHash} from 'node:crypto'
import {mingRtcConnected,mingRtcReset,mingRtcObserve,mingRtcFloor,mingRtcProbe} from './adaptive-window.mjs'
const [src,dst,variant]=process.argv.slice(2)
if(process.env.GITHUB_ACTIONS!=='true'||process.env.GITHUB_REF!=='refs/heads/dot/hybrid-performance-20270101'||
   !['base','adaptive'].includes(variant))throw Error('isolated adaptive candidate only')
const bytes=await readFile(src),sha=createHash('sha256').update(bytes).digest('hex')
if(sha!=='83e64ec0d8428ec6e0d6429b8f685121c6a877d3c441a36d1ca30413583642c7')throw Error('wrong production input')
const stitched=[mingRtcConnected,mingRtcReset,mingRtcObserve,mingRtcFloor,mingRtcProbe].map(f=>f.toString()).join('\n')
const changes=[
 ['_updateWire(e){if(e.destroyed)return!1;',
  '_updateWire(e){if(e.destroyed)return!1;mingRtcProbe(e,this._peers);'],
 ['function Tn(e,t){let n=2+Math.ceil(t*e.downloadSpeed()/Wt.BLOCK_LENGTH);',
  stitched+'\nfunction Tn(e,t){let n=2+Math.ceil(t*e.downloadSpeed()/Wt.BLOCK_LENGTH);if(mingRtcFloor(e)&&n<8){e._mingRtcWindow.floorUses=(e._mingRtcWindow.floorUses||0)+1;n=8}']
]
let out=bytes
if(variant==='adaptive'){
 let candidate=bytes.toString('utf8')
 for(const [a,b] of changes){
   if(candidate.split(a).length!==2)throw Error('unexpected declaration')
   candidate=candidate.replace(a,b)
 }
 out=Buffer.from(candidate)
}
if(variant==='base'&&!out.equals(bytes))throw Error('baseline not exact')
if(!out.toString().includes('const t=e.peerExtendedHandshake.reqq;"number"==typeof t&&t>0&&(n=Math.min(n,t))'))throw Error('peer reqq lost')
await writeFile(dst,out)
console.log(JSON.stringify({sourceSHA256:sha,variantSHA256:createHash('sha256').update(out).digest('hex'),variant,requestSizeKiB:128}))
