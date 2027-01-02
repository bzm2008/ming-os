// Process-local, single-use preview grants. No ambient endpoint can create a
// playlist or apply a migration, even with a well-formed preview request.
const {randomUUID} = require('node:crypto')
const {dispatch,commitImport} = require('./library.cjs')
const {readLibraryTrack} = require('./core/src/server/local/rows.mjs')
const {QUEUE_LIMIT} = require('./core/src/server/user-data/types.mjs')
const sources=require('./sources.cjs')
function approval(db, clock=Date.now) {
  let pending
  const member = id=>{
    if (sources.remoteId(id)) return sources.version(db,id)
    if (typeof id!=='string' || !/^local:[0-9a-f]{20}$/.test(id)) throw Error('invalid track')
    const track=readLibraryTrack(db,id.slice(6))
    if (!track) throw Error('unknown track')
    return [track.id,track.size,track.mtime,track.ino,track.dev]
  }
  const revision = ids=>JSON.stringify(ids.map(member))
  function stage(kind,ids,plan) {
    const token=randomUUID()
    pending={token,kind,ids,plan,revision:revision(ids),until:clock()+5*60*1000}
    return token
  }
  return {
    playlist(ids) {
      if (!Array.isArray(ids) || ids.length>QUEUE_LIMIT || new Set(ids).size!==ids.length) throw Error('invalid list')
      return stage('playlist',ids.slice())
    },
    migration(plan) {
      const copy=structuredClone(plan)
      return stage('migration',[...new Set(copy.playlists.flatMap(p=>p.ids))],copy)
    },
    cancel() {pending=undefined},
    resolve(kind,input) {
      const grant=pending
      pending=undefined
      if (!grant || grant.token!==input?.token || grant.kind!==kind || clock()>=grant.until ||
          Object.keys(input).some(k=>!['token','confirmed','name'].includes(k))) throw Error('invalid grant')
      if (input.confirmed!==true) return
      if (grant.revision!==revision(grant.ids)) throw Error('stale preview')
      if (kind==='playlist') return dispatch(db,'create',{name:input.name,ids:grant.ids})
      commitImport(db,grant.plan)
    }
  }
}
module.exports=approval
