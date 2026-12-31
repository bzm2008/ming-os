import { openSync, close, read, fstatSync, constants } from 'node:fs'
import { join } from 'node:path'

/** fs-chunk-store defaults to a writer. A seeder needs only immutable reads. */
export function readOnlyStore(meta, verified) {
  return class {
    constructor(chunkLength, opts) {
      if (chunkLength !== meta.pieceLength || opts.length !== meta.size ||
          !Array.isArray(opts.files) || opts.files.length !== 1 ||
          join(opts.path, meta.filename) !== verified.path) throw Error('invalid seed store')
      this.chunkLength = chunkLength; this.length = opts.length
      this.fd = openSync(verified.path, constants.O_RDONLY | constants.O_NOFOLLOW)
      const st = fstatSync(this.fd)
      if (st.ino !== verified.ino || st.dev !== verified.dev || st.size !== meta.size ||
          st.mtimeMs !== verified.mtimeMs || st.ctimeMs !== verified.ctimeMs) {
        close(this.fd,()=>{}); this.fd = null; throw Error('seed changed before opening store')
      }
    }
    get(index, opts, cb) {
      if (typeof opts === 'function') { cb = opts; opts = {} }
      const offset = opts?.offset ?? 0
      const size = Math.min(this.chunkLength, this.length-index*this.chunkLength)
      const length = opts?.length ?? size-offset
      if (this.fd === null || !Number.isSafeInteger(index) || index<0 || size<=0 ||
          !Number.isSafeInteger(offset)||!Number.isSafeInteger(length)||offset<0||length<1||offset+length>size)
        return queueMicrotask(()=>cb(Error('invalid seed read')))
      const position = index*this.chunkLength+offset, buffer = Buffer.allocUnsafe(length)
      read(this.fd,buffer,0,length,position,(err,n)=>cb(err || (n!==length?Error('short seed read'):null),buffer))
    }
    put(index,buf,cb=()=>{}) { queueMicrotask(()=>cb(Error('immutable seed cannot be written'))) }
    close(cb=()=>{}) { if(this.fd===null)return queueMicrotask(cb); const fd=this.fd;this.fd=null;close(fd,cb) }
    destroy(cb=()=>{}) { this.close(cb) } // never unlink approved data
  }
}
