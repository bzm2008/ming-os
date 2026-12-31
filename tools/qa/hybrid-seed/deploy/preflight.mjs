// Read-only checks. Invoked inside a pre-provisioned dedicated namespace.
import { readFile, lstat, realpath, readlink, statfs } from 'node:fs/promises'
import { execFileSync } from 'node:child_process'
import { inspectTorrent, validateConfig, verifySeedFile, SERVICE_UPLOAD_LIMIT } from '../contract.mjs'
const assert=(v,m)=>{if(!v)throw Error(m)}
async function safe(path,dir=false) {
  const st=await lstat(path)
  assert(await realpath(path)===path && (dir?st.isDirectory():st.isFile()) &&
    st.uid===0 && (st.mode&0o022)===0, 'path not immutable/root-owned')
  return st
}
async function main() {
  assert(process.platform==='linux'&&process.getuid()!==0&&
    process.execPath==='/opt/ming-hybrid/runtime/node22/bin/node'&&process.version==='v22.19.0',
    'separate pinned Node 22.19.0 required; never replace existing Node/PM2')
  assert(process.env.MING_HYBRID_ARM==='reviewed'&&process.argv.length===3,'not explicitly armed')
  const ns=await readlink('/proc/self/ns/net')
  assert(ns===process.env.MING_HYBRID_NETNS&&/^net:\[\d+\]$/.test(process.env.MING_HYBRID_HOST_NETNS||'')&&
    ns!==process.env.MING_HYBRID_HOST_NETNS,'not dedicated namespace')
  await safe(process.execPath)
  const path=process.argv[2]
  assert(path==='/etc/ming-hybrid/config.json','unreviewed config path')
  const st=await safe(path); assert(st.size>0&&st.size<=16384,'config size')
  const c=validateConfig(JSON.parse(await readFile(path)))
  assert(!c.fixture&&c.uploadLimit===SERVICE_UPLOAD_LIMIT,'not production limits')
  const info=await readFile('/proc/meminfo','utf8')
  const avail=Number(/MemAvailable:\s+(\d+) kB/.exec(info)?.[1])
  assert(Number.isFinite(avail)&&avail>=512*1024,'less than 512 MiB available memory')
  await safe(c.dataDir,true)
  for(const root of [c.dataDir,'/opt/ming-hybrid','/etc/ming-hybrid']) {
    await safe(root,true)
    const disk=await statfs(root,{bigint:true})
    assert(disk.bavail*disk.bsize>=1073741824n,'less than 1 GiB spare after staged seed and runtime')
  }
  const sh=(exe,args)=>JSON.parse(execFileSync(exe,args,{timeout:5000,encoding:'utf8',maxBuffer:65536}))
  const links=sh('/usr/sbin/ip',['-j','link','show']).map(link=>link.ifname)
  assert(links.length===2&&links.includes('lo')&&links.includes('mingseed0'),'dedicated veth required')
  const q=sh('/usr/sbin/tc',['-j','qdisc','show','dev','mingseed0'])
  assert(q.some(x=>x.kind==='tbf'&&x.root===true&&Number(x.options?.rate)===SERVICE_UPLOAD_LIMIT),
    'missing independent all-traffic 12 MiB/s TBF')
  const spec=c.torrents[0], metaFile=await safe(spec.path)
  assert(metaFile.size>0&&metaFile.size<=1024*1024,'invalid torrent length')
  const meta=inspectTorrent(await readFile(spec.path))
  assert(meta.infoHash===spec.infohash&&meta.filename===spec.filename&&meta.size===spec.size&&
    meta.torrentSha256===spec.torrentSha256,'approved release binding mismatch')
  await safe(c.dataDir+'/'+meta.filename)
  await verifySeedFile(c.dataDir,meta,spec.sha256)
  console.log('Ming hybrid preflight: verified immutable narrowly scoped seed, namespace and fixed resource limits')
}
main().catch(e=>{console.error('Ming hybrid preflight refused:',String(e.message));process.exit(1)})
