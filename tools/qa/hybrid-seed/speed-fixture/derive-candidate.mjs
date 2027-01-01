// One-constant alternative, for documented CI only. Neither production file
// nor signed bencoded info changes. Read expected exact production bytes.
import {readFile,writeFile} from 'node:fs/promises'
import {createHash} from 'node:crypto'
const [src,dst,requestSize]=process.argv.slice(2)
if(process.env.GITHUB_ACTIONS!=='true'||process.env.GITHUB_REF!=='refs/heads/dot/hybrid-performance-20270101'||
   !['128','32'].includes(requestSize))throw Error('isolated speed candidate only')
const bytes=await readFile(src),sha=createHash('sha256').update(bytes).digest('hex')
if(sha!=='83e64ec0d8428ec6e0d6429b8f685121c6a877d3c441a36d1ca30413583642c7')throw Error('wrong production input')
const from='const qt=131072;class Wt',to='const qt='+Number(requestSize)*1024+';class Wt'
const orig=bytes.toString('utf8')
if(orig.split(from).length!==2)throw Error('unexpected block declaration')
const out=Buffer.from(orig.replace(from,to))
if(requestSize==='128'&&!out.equals(bytes))throw Error('baseline not exact')
await writeFile(dst,out)
console.log(JSON.stringify({sourceSHA256:sha,variantSHA256:createHash('sha256').update(out).digest('hex'),requestSizeKiB:Number(requestSize)}))
