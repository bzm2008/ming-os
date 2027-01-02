// GPL-3.0-only. Transient access is separate from saved CoCo track references.
// A saved track, a playlist or a DB edit never grants network access.
const fs=require('node:fs')
const path=require('node:path')
const {createHash}=require('node:crypto')
const {readValue,writeValue}=require('./core/src/server/db/sql.mjs')
const {QUEUE_LIMIT}=require('./core/src/server/user-data/types.mjs')
const {readLibraryFolders}=require('./core/src/server/local/rows.mjs')
const {trackId}=require('./core/src/server/local/library.mjs')
const sources=new WeakMap()
const remoteId=id=>typeof id==='string' && /^jellyfin:[0-9a-f]{64}$/.test(id)
function bind(db,provider) {
  const catalog={provider,items:new Map(),generation:0}
  sources.set(db,catalog)
  return ()=>{
    catalog.items=new Map(provider.tracks().map(song=>[song.id,song]))
    catalog.generation++
  }
}
function remote(db,id) {
  return sources.get(db)?.items.get(id)
}
function version(db,id) {
  if (!remote(db,id)) throw Error('unknown source track')
  return [id,sources.get(db).generation]
}
function favorites(db) {
  const ids=readValue(db,'ming:favorites')
  return new Set(Array.isArray(ids)?ids.filter(id=>remoteId(id)||/^local:[a-f0-9]{20}$/.test(id)):[])
}
function favorite(db,id,add) {
  const ids=favorites(db)
  if (add===true && ids.size<QUEUE_LIMIT) ids.add(id)
  else if (add===false) ids.delete(id)
  else throw Error('favorite limit or invalid request')
  writeValue(db,'ming:favorites',[...ids])
}
const folderKey=dir=>createHash('sha256').update(dir).digest('hex')
function folders(db) {
  return readLibraryFolders(db).map(dir=>({id:folderKey(dir),name:path.basename(dir)||'/'}))
}
function folderPath(db,key) {
  const dir=readLibraryFolders(db).find(d=>folderKey(d)===key)
  if (!dir) throw Error('unknown directory')
  return dir
}
function inFolder(db,key) {
  const dir=folderPath(db,key)
  return db.prepare('SELECT id,path FROM library_tracks ORDER BY added_at DESC,rowid DESC').all()
    .filter(r=>r.path.startsWith(dir.endsWith('/')?dir:dir+path.sep)).map(r=>'local:'+r.id)
}
function sourceSnapshot(db) {
  const catalog=sources.get(db)
  return {sources:catalog?.provider.status()||{phase:'disconnected',count:0},
    online:catalog?[...catalog.items.values()]:[],favorites:[...favorites(db)],folders:folders(db)}
}
function readM3U(db,file) {
  // Never dereference paths supplied by a playlist. Match only the existing
  // user-approved index, including for absolute paths. URLs and HLS are inert.
  if (!/\.m3u8?$/i.test(file) || !path.isAbsolute(file) || !fs.lstatSync(file).isFile()) throw Error('bad file')
  const fd=fs.openSync(file,fs.constants.O_RDONLY|fs.constants.O_NOFOLLOW|fs.constants.O_NONBLOCK)
  let content
  try {
    const st=fs.fstatSync(fd)
    if (!st.isFile() || st.size>1024**2) throw Error('bad size')
    const b=Buffer.alloc(st.size)
    if (fs.readSync(fd,b)!==st.size) throw Error('short file')
    content=new TextDecoder('utf-8',{fatal:true}).decode(b)
  } finally {fs.closeSync(fd)}
  const seen=new Set()
  const indexed=db.prepare('SELECT id FROM library_tracks WHERE id=? AND path=?')
  let skipped=0
  if (/^\s*#EXT-X-/mi.test(content)) throw Error('no streams')
  const lines=content.split(/\r?\n/)
  if (lines.length>20000) throw Error('playlist size')
  for (let line of lines) {
    line=line.trim()
    if (!line || line.startsWith('#')) continue
    if (/^(?:[a-z][a-z0-9+.-]*:|\/\/)|[\p{Cc}\p{Cf}]/iu.test(line) || line.length>4096 || seen.size>=QUEUE_LIMIT) { skipped++; continue }
    const match=path.resolve(path.dirname(file),line)
    const id=trackId(match)
    if (!indexed.get(id,match)) {skipped++;continue}
    seen.add('local:'+id)
  }
  return {ids:[...seen],skipped,name:path.parse(file).name.replace(/[\p{Cc}\p{Cf}]/gu,'').slice(0,40)}
}
module.exports={bind,remote,remoteId,version,favorite,favorites,sourceSnapshot,readM3U,inFolder,folderPath}
