import { bytesToHex, hexDigest } from '../../lib/mingTorrentContract.js'

export function abortCheck(signal) {
  if (signal.aborted) throw new DOMException('已停止下载', 'AbortError')
}

export async function readBoundedResponse(response, limit, signal) {
  abortCheck(signal)
  const length = response.headers.get('Content-Length')
  if (!response.body || (length !== null && (!/^\d+$/.test(length) || Number(length) > limit))) {
    await response.body?.cancel().catch(() => {})
    throw new Error('服务器返回的文件长度无效。')
  }
  const reader = response.body.getReader()
  const cancel = () => { void reader.cancel().catch(() => {}) }
  const chunks = []
  let size = 0
  signal.addEventListener('abort', cancel, { once:true })
  try {
    while (true) {
      abortCheck(signal)
      const result = await reader.read()
      abortCheck(signal)
      if (result.done) break
      size += result.value.byteLength
      if (size > limit) throw new Error('服务器返回的数据超出预期长度。')
      chunks.push(result.value)
    }
  } catch (error) {
    await reader.cancel().catch(() => {})
    throw error
  } finally {
    signal.removeEventListener('abort', cancel)
    reader.releaseLock()
  }
  const bytes = new Uint8Array(size)
  let position = 0
  for (const chunk of chunks) {
    bytes.set(chunk, position)
    position += chunk.byteLength
  }
  return bytes
}

export function pieceRange(index, pieceLength, size) {
  if (!Number.isSafeInteger(index) || index < 0 || index >= Math.ceil(size / pieceLength)) throw new Error('无效的分片。')
  const start = index * pieceLength, end = Math.min(size, start + pieceLength) - 1
  return { start, end, length:end-start+1 }
}

// A single HTTP range pass after the WebRTC client has been stopped. Only
// missing pieces are requested; a server that ignores Range is not allowed to
// send the whole ISO to the JavaScript process.
export async function resumeMissingPieces({store, method, meta, signal, fetchPiece=fetch, onProgress=()=>{}}) {
  for (let i=0; i<Math.ceil(method.size/meta.pieceLength); i++) {
    abortCheck(signal)
    if (store.has(i)) continue
    const {start,end,length}=pieceRange(i,meta.pieceLength,method.size)
    const bounded = AbortSignal.any([signal,AbortSignal.timeout(30000)])
    const response=await fetchPiece(method.download_url,{
      credentials:'omit', redirect:'error', cache:'no-store', signal:bounded,
      headers:{Range:`bytes=${start}-${end}`},
    })
    if(response.status!==206 || response.headers.get('Content-Range')!==`bytes ${start}-${end}/${method.size}`) {
      await response.body?.cancel().catch(()=>{})
      throw new Error('官方直链未返回要求的分段数据。')
    }
    const bytes=await readBoundedResponse(response,length,bounded)
    if(bytes.length!==length || await hexDigest('SHA-1',bytes)!==bytesToHex(meta.pieces.subarray(i*20,i*20+20))) {
      const error=new Error('官方分段校验失败。')
      error.name='IntegrityError'
      throw error
    }
    abortCheck(signal)
    await store.write(i,bytes)
    onProgress(length)
  }
}

export async function writeVerifiedFile({store,method,meta,handle,hashFactory,signal,onProgress=()=>{}}) {
  abortCheck(signal)
  const hash=hashFactory()
  let writer, committed=false, total=0
  try {
    writer=await handle.createWritable({keepExistingData:false})
    for(let i=0;i<Math.ceil(method.size/meta.pieceLength);i++) {
      abortCheck(signal)
      const bytes=await store.read(i)
      if(!(bytes instanceof Uint8Array) || bytes.length!==pieceRange(i,meta.pieceLength,method.size).length) {
        throw new Error('暂存文件的分片不完整。')
      }
      abortCheck(signal)
      hash.update(bytes)
      await writer.write(bytes)
      total+=bytes.length
      onProgress(total)
    }
    abortCheck(signal)
    if(total!==method.size || bytesToHex(hash.digest())!==method.iso_sha256) {
      throw new Error('最终 ISO SHA256 校验失败，不会保存此文件。')
    }
    await writer.close()
    committed=true
  } finally {
    if(writer && !committed) await writer.abort().catch(()=>{})
  }
}

// Explicit OPFS store with one random session directory. Never call
// WebTorrent's default memory store or allocate an entire ISO Blob.
const PENDING_LIMIT=64*1024*1024
const PREFIX='ming-hybrid-v1-'

export class DiskPieceStore {
  constructor(pieceLength,size,root,name,releaseLock=()=>{}) {
    this.chunkLength=pieceLength
    this.length=size
    this.root=root
    this.name=name
    this.releaseLock=releaseLock
    this.directory=root.getDirectoryHandle(name,{create:true})
    this.available=new Set()
    this.pending=new Map()
    this.pendingBytes=0
    this.verifiedBytes=0
    this.disposed=false
    this.disposal=null
  }

  has(index) { return this.available.has(index) }

  async write(index,bytes) {
    const {length}=pieceRange(index,this.chunkLength,this.length)
    if(this.disposed || !(bytes instanceof Uint8Array) || bytes.length!==length) throw new Error('暂存分片无效。')
    if(this.available.has(index)) return
    if(this.pending.has(index)) return this.pending.get(index)
    if(this.pendingBytes+bytes.length>PENDING_LIMIT) throw new Error('分片暂存速度不足；已暂停 P2P。')
    this.pendingBytes+=bytes.length
    const operation=(async()=>{
      const directory=await this.directory
      const file=await directory.getFileHandle(String(index),{create:true})
      const writer=await file.createWritable({keepExistingData:false})
      try {
        await writer.write(bytes)
        await writer.close()
      } catch(error) {
        await writer.abort().catch(()=>{})
        throw error
      }
      this.available.add(index)
      this.verifiedBytes+=bytes.length
    })()
    this.pending.set(index,operation)
    try { await operation } finally { this.pending.delete(index);this.pendingBytes-=bytes.length }
  }

  async read(index,opts={}) {
    const {length}=pieceRange(index,this.chunkLength,this.length)
    if(this.disposed) throw new Error('暂存已关闭。')
    if(this.pending.has(index)) await this.pending.get(index)
    const error=new Error('Chunk not found')
    error.notFound=true
    if(!this.available.has(index)) throw error
    const offset=opts?.offset ?? 0, count=opts?.length ?? length-offset
    if(!Number.isSafeInteger(offset)||!Number.isSafeInteger(count)||offset<0||count<0||offset+count>length) {
      throw new Error('无效的分片范围。')
    }
    const file=await (await (await this.directory).getFileHandle(String(index))).getFile()
    if(file.size!==length) throw new Error('暂存文件异常。')
    return new Uint8Array(await file.slice(offset,offset+count).arrayBuffer())
  }

  put(index,buf,cb=()=>{}) { this.write(index,buf).then(()=>cb(null),cb) }
  get(index,opts,cb) {
    if(typeof opts==='function'){cb=opts;opts={}}
    this.read(index,opts).then(bytes=>cb(null,bytes),cb)
  }
  async idle(){ await Promise.allSettled(this.pending.values()) }
  // The enclosing session, not WebTorrent, owns the disk namespace. Close
  // drains queued writes so that missing-piece HTTP rescue can reuse it.
  close(cb=()=>{}) { this.idle().then(()=>cb(null),cb) }
  destroy(cb=()=>{}) { this.dispose().then(()=>cb(null),cb) }

  dispose() {
    if(this.disposal) return this.disposal
    this.disposed=true
    this.disposal=(async()=>{
      try {
        await this.idle()
        await this.directory.catch(()=>{})
        await this.root.removeEntry(this.name,{recursive:true}).catch(error=>{
          if(error.name!=='NotFoundError') throw error
        })
      } finally { this.releaseLock() }
    })()
    return this.disposal
  }
}

// A force-closed tab may not finish asynchronous OPFS deletion. The next
// explicitly requested download cleans old session directories *only* under
// this prefix, and only while holding the matching exclusive Web Lock.
async function reapOldSessions(root,locks) {
  const cutoff=Date.now()-24*60*60*1000
  let count=0
  for await(const [name,entry] of root.entries()) {
    if(++count>1000) break
    if(entry.kind!=='directory'||!/^ming-hybrid-v1-\d{13}-[a-f0-9-]{36}$/.test(name)||
        Number(name.slice(PREFIX.length,PREFIX.length+13))>cutoff) continue
    await locks.request(name,{ifAvailable:true},async lock=>{
      if(lock) await root.removeEntry(name,{recursive:true}).catch(()=>{})
    })
  }
}

export function browserHybridSupported() {
  return globalThis.isSecureContext===true && typeof globalThis.showSaveFilePicker==='function' &&
    typeof globalThis.RTCPeerConnection==='function' && !!globalThis.crypto?.subtle &&
    typeof globalThis.navigator?.storage?.getDirectory==='function' &&
    typeof globalThis.navigator?.storage?.estimate==='function' &&
    typeof globalThis.navigator?.locks?.request==='function' &&
    typeof AbortSignal.any==='function'
}

export async function openDiskPieceStore(method,meta,signal) {
  abortCheck(signal)
  const {quota,usage}=await navigator.storage.estimate()
  // Leave headroom for origin data, filesystem overhead and browser writes.
  if(!Number.isFinite(quota)||!Number.isFinite(usage)||quota-usage < method.size*1.05+16*1024*1024) {
    throw new Error('浏览器临时磁盘空间不足，将使用普通下载。')
  }
  const root=await navigator.storage.getDirectory()
  await reapOldSessions(root,navigator.locks).catch(()=>{})
  abortCheck(signal)
  const name=PREFIX+Date.now()+'-'+crypto.randomUUID()
  let releaseLock
  const untilDisposed=new Promise(resolve=>{releaseLock=resolve})
  await new Promise((resolve,reject)=>{
    void navigator.locks.request(name,{signal},async()=>{
      resolve()
      await untilDisposed
    }).catch(reject)
  })
  try {
    abortCheck(signal)
    return new DiskPieceStore(meta.pieceLength,method.size,root,name,releaseLock)
  } catch(err) {
    releaseLock()
    throw err
  }
}
