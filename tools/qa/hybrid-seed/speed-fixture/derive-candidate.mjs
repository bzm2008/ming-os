// Exact single-variable alternatives on production vendor, QA branch only.
import {readFile,writeFile} from 'node:fs/promises'
import {createHash} from 'node:crypto'
const [src,dst,variant]=process.argv.slice(2)
if(process.env.GITHUB_ACTIONS!=='true'||process.env.GITHUB_REF!=='refs/heads/dot/hybrid-performance-20270101'||
   !['base','tick','window8'].includes(variant))throw Error('isolated scheduling candidate only')
const bytes=await readFile(src),sha=createHash('sha256').update(bytes).digest('hex')
if(sha!=='83e64ec0d8428ec6e0d6429b8f685121c6a877d3c441a36d1ca30413583642c7')throw Error('wrong production input')
const orig=bytes.toString('utf8')
const changes={
 tick:['_update(){Cn?Cn(()=>this._updateWireWrapper(),{timeout:250}):this._updateWireWrapper()}',
       '_update(){if(this.destroyed||this._mingRequestTickPending)return;this._mingRequestTickPending=true;queueMicrotask(()=>{this._mingRequestTickPending=false;this._updateWireWrapper()})}'],
 window8:['function Tn(e,t){let n=2+Math.ceil(t*e.downloadSpeed()/Wt.BLOCK_LENGTH);',
          'function Tn(e,t){let n=Math.max(8,2+Math.ceil(t*e.downloadSpeed()/Wt.BLOCK_LENGTH));']
}
let out=bytes
if(variant!=='base'){
 const [a,b]=changes[variant]
 if(orig.split(a).length!==2)throw Error('unexpected declaration')
 out=Buffer.from(orig.replace(a,b))
}
if(variant==='base'&&!out.equals(bytes))throw Error('baseline not exact')
if(!out.toString().includes('const t=e.peerExtendedHandshake.reqq;"number"==typeof t&&t>0&&(n=Math.min(n,t))'))throw Error('peer reqq lost')
await writeFile(dst,out)
console.log(JSON.stringify({sourceSHA256:sha,variantSHA256:createHash('sha256').update(out).digest('hex'),variant,requestSizeKiB:128}))
