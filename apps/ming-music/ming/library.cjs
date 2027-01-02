const fs = require('node:fs')
const os = require('node:os')
const path = require('node:path')
const { DatabaseSync } = require('node:sqlite')
const { migrate, SCHEMA_VERSION } = require('./core/src/server/db/migrations.mjs')
const { readValue, writeValue, transaction, parseRow } = require('./core/src/server/db/sql.mjs')
const { importRendererData } = require('./core/src/server/user-data/legacy.mjs')
const { localToTrack } = require('./core/src/lib/local-client.mjs')
const { readLibraryTrack, putLibraryTrack } = require('./core/src/server/local/rows.mjs')
const { playModes } = require('./core/src/components/player/play-mode.mjs')
const lists = require('./core/src/server/user-data/playlists.mjs')
const player = require('./core/src/server/user-data/listening.mjs')
const { QUEUE_LIMIT, PLAYLIST_NAME_MAX } = require('./core/src/server/user-data/types.mjs')
const { extensionOf } = require('./core/src/server/local/formats.mjs')

const sources=require('./sources.cjs')

function openLibrary(directory) {
  fs.mkdirSync(directory, { recursive:true, mode:0o700 })
  const file = path.join(directory, 'music.db')
  if (fs.existsSync(file) && !fs.lstatSync(file).isFile()) throw Error('Invalid library')
  const db = new DatabaseSync(file)
  try {
    fs.chmodSync(file, 0o600)
    db.exec('PRAGMA trusted_schema=OFF; PRAGMA busy_timeout=2000; PRAGMA foreign_keys=ON;')
    if (db.prepare('PRAGMA user_version').get().user_version > SCHEMA_VERSION) throw Error('Unsupported schema')
    db.exec('PRAGMA journal_mode=WAL; PRAGMA synchronous=NORMAL')
    migrate(db)
    importRendererData(db, {})
    return db
  } catch (e) { db.close(); throw e }
}
const shapes = {
  mode: playModes, theme: ['system','light','dark'], glass: ['auto','full','light','off'],
  scale:[100,125,150,175,200], volume: n => Number.isFinite(n) && n >= 0 && n <= 1
}
function preferences(raw) {
  const clean = {}
  for (const [key, rule] of Object.entries(shapes)) {
    if (typeof rule === 'function' ? rule(raw?.[key]) : rule.includes(raw?.[key])) clean[key] = raw[key]
  }
  return clean
}
function getPrefs(db) {
  return { mode:'loop', volume:0.62, theme:'system', glass:'auto', scale:100, ...preferences(readValue(db, 'ming:prefs')) }
}
function getTrack(db, id) {
  if (typeof id !== 'string' || !/^local:[0-9a-f]{20}$/.test(id)) throw Error('bad id')
  const track = readLibraryTrack(db, id.slice(6))
  if (!track) throw Error('missing')
  return track
}
function getSong(db,id) {
  const song=sources.remote(db,id)
  return song || localToTrack(getTrack(db,id))
}
function tracks(db, ids, saved=[]) {
  if (!Array.isArray(ids) || ids.length > QUEUE_LIMIT) throw Error('bad queue')
  // Preserve unavailable references while editing a saved mixed queue.
  const recover=new Map(saved.filter(t=>sources.remoteId(t.id)).map(t=>[t.id,t]))
  return Array.from(new Set(ids), id => sources.remote(db,id) || recover.get(id) || getSong(db,id))
}
function snapshot(db) {
  const library = db.prepare('SELECT data FROM library_tracks ORDER BY added_at DESC, rowid DESC').all()
    .flatMap(({data}) => {
      const row = parseRow(data)
      return row?.id && typeof row.path === 'string' ? [{...localToTrack(row), format:extensionOf(row.path), addedAt:row.addedAt}] : []
    })
  const saved = player.readPlayer(db)
  return {
    ...sources.sourceSnapshot(db), library, prefs:getPrefs(db), playlists:lists.listPlaylists(db).map(({id,name,trackCount}) => ({id,name,trackCount})),
    queue:saved.queue.map(t => t.id), currentId:saved.currentId, position:saved.position,
    recent:player.listRecentPlays(db).map(row => row.track.id), undo:readValue(db, 'ming:undo')
  }
}
function validName(name) {
  if (typeof name !== 'string' || !name.trim() || name.length > PLAYLIST_NAME_MAX || /[\p{Cc}\p{Cf}]/u.test(name)) throw Error('bad name')
  return name.trim()
}
function dispatch(db, action, data = {}) {
  const { id, ids, name } = data
  switch (action) {
    case 'snapshot': return snapshot(db)
    case 'prefs': {
      const settings = { ...getPrefs(db), ...preferences(data) }
      writeValue(db, 'ming:prefs', settings)
      return settings
    }
    case 'folder': return sources.inFolder(db,id)
    case 'favorite':
      if (data.add===true) getSong(db,id)
      return sources.favorite(db,id,data.add)
    case 'queue': {
      const items = tracks(db,ids,player.readPlayer(db).queue)
      if (id && !items.some(t => t.id === id)) throw Error('bad current')
      return player.saveQueue(db,items,id)
    }
    case 'position':
      getSong(db,id)
      if (!Number.isFinite(data.t) || data.t < 0) throw Error('bad time')
      return player.savePosition(db, {id,t:data.t})
    case 'played': {
      if (sources.remoteId(id)) {
        player.recordPlay(db,getSong(db,id))
        return player.listRecentPlays(db).map(r=>r.track.id)
      }
      const row = getTrack(db, id)
      if (Number.isFinite(data.duration) && data.duration > 0 && row.duration !== data.duration) {
        row.duration = data.duration
        putLibraryTrack(db,row)
      }
      player.recordPlay(db,localToTrack(row))
      return player.listRecentPlays(db).map(r => r.track.id)
    }
    case 'clearRecent': return player.removeRecentPlays(db)
    case 'playlist': return lists.getPlaylist(db,id).tracks.map(t => t.id)
    case 'create': return transaction(db, () => {
      const created = lists.createPlaylist(db,{name:validName(name), tracks:tracks(db,ids)})
      writeValue(db,'ming:undo', { id:created.id, name:created.name, members:lists.getPlaylist(db,created.id).tracks.map(t => t.id) })
      return created.id
    })
    case 'undo': return transaction(db, () => {
      const last = readValue(db,'ming:undo')
      if (!last || id !== last.id) throw Error('no undo')
      const target = lists.getPlaylist(db,id)
      if (target.name !== last.name || JSON.stringify(target.tracks.map(t => t.id)) !== JSON.stringify(last.members)) throw Error('changed')
      lists.deletePlaylist(db,id)
      writeValue(db,'ming:undo',null)
    })
    case 'add': case 'rename': case 'delete': case 'remove': return transaction(db, () => {
      if (id === readValue(db,'ming:undo')?.id) writeValue(db,'ming:undo',null)
      if (action === 'rename') return lists.renamePlaylist(db,id,validName(name)).name
      if (action === 'add') return lists.addTracks(db,id,tracks(db,ids))
      if (action === 'remove') return lists.removeTracks(db,id,tracks(db,ids,lists.getPlaylist(db,id).tracks).map(t=>t.id)).trackCount
      lists.deletePlaylist(db,id)
    })
    case 'forget': getTrack(db,id); return forget(db,[id])
    default: throw Error('unknown operation')
  }
}
function forget(db,ids,directory) {
  return transaction(db,()=>{
    const removed=new Set(ids)
    // Recheck the exact set that was shown before taking the transaction.
    if (directory) {
      const actual=sources.inFolder(db,directory)
      if (actual.length!==removed.size || actual.some(id=>!removed.has(id))) throw Error('stale directory')
      db.prepare('DELETE FROM library_folders WHERE path=?').run(sources.folderPath(db,directory))
    }
    const del=db.prepare('DELETE FROM library_tracks WHERE id=?')
    for (const id of removed) del.run(id.slice(6))
    for (const table of ['playlist_tracks','recent_plays','play_events']) {
      const remove=db.prepare('DELETE FROM '+table+' WHERE track_id IN (SELECT value FROM json_each(?))')
      for(let i=0;i<ids.length;i+=1000) remove.run(JSON.stringify(ids.slice(i,i+1000)))
    }
    const state=player.readPlayer(db)
    player.saveQueue(db,state.queue.filter(t=>!removed.has(t.id)),removed.has(state.currentId)?undefined:state.currentId)
    writeValue(db,'ming:favorites',[...sources.favorites(db)].filter(id=>!removed.has(id)))
    if (readValue(db,'ming:undo')?.members.some(id=>removed.has(id))) writeValue(db,'ming:undo',null)
  })
}
// Never accept paths or executable instructions from the agent. A second instance
// forwards only these display values. Commit is a separate user gesture.
function previewRequest(argv) {
  const i = argv.indexOf('--preview-json')
  if (i < 0) return null
  const source = argv[i+1]
  if (!source || Buffer.byteLength(source) > 2048) throw Error('invalid preview')
  const req = JSON.parse(source)
  if (req?.version !== 1 || !['search','playlist'].includes(req.action) ||
      typeof req.query !== 'string' || !req.query.trim() || req.query.length > 150 ||
      /[\p{Cc}\p{Cf}]/u.test(req.query) || Object.keys(req).some(k => !['version','action','query','name'].includes(k))) throw Error('invalid preview')
  return {action:req.action, query:req.query.trim(), name:req.name === undefined ? undefined : validName(req.name)}
}

// Explicit opt-in. Only read the user-picked files. A private disposable copy
// avoids SQLite ever creating sidecars next to the original DB. Reject live WAL.
function importPreview(db, chosen) {
  const plan = { prefs:{}, playlists:[], skipped:0 }
  for (const file of chosen) {
    const base = path.basename(file)
    const st = fs.lstatSync(file)
    if (!st.isFile()) throw Error('invalid selection')
    if (base === 'preferences.json' && st.size <= 8*1024*1024) {
      const values = JSON.parse(fs.readFileSync(file,'utf8'))
      const settings = parseRow(values['coco:settings'])
      plan.prefs = preferences({theme:settings?.themeMode, mode:values['coco:play-mode'],
        volume:typeof values['coco:volume'] === 'string' && values['coco:volume'].trim() ? Number(values['coco:volume']) : NaN})
      continue
    }
    if (base !== 'coco.db' || st.size > 128*1024*1024 || ['-wal','-journal'].some(s => fs.existsSync(file+s) && fs.statSync(file+s).size)) throw Error('close CoCo')
    const dir = fs.mkdtempSync(path.join(os.tmpdir(),'ming-music-'))
    let old
    try {
      const copy = path.join(dir,'original.db')
      fs.copyFileSync(file,copy)
      old = new DatabaseSync(copy,{readOnly:true})
      old.exec('PRAGMA trusted_schema=OFF; PRAGMA query_only=ON')
      if (old.prepare('PRAGMA user_version').get().user_version !== SCHEMA_VERSION ||
          old.prepare("SELECT count(*) AS n FROM sqlite_schema WHERE type='table' AND name IN ('playlists','playlist_tracks') AND sql LIKE 'CREATE TABLE %'").get().n !== 2) throw Error('unexpected schema')
      const matched = new Set(db.prepare('SELECT id FROM library_tracks').all().map(r => 'local:' + r.id))
      const members = old.prepare('SELECT substr(track_id,1,64) AS ref FROM playlist_tracks WHERE playlist_id=? ORDER BY position LIMIT 2001')
      let total = 0
      for (const row of old.prepare('SELECT substr(id,1,80) AS id,substr(name,1,40) AS name FROM playlists LIMIT 501').iterate()) {
        if (++total > 500) throw Error('import limit')
        const ids = []
        for (const {ref} of members.iterate(row.id)) {
          if (matched.has(ref) && ids.length < QUEUE_LIMIT) ids.push(ref)
          else plan.skipped++
        }
        if (ids.length) plan.playlists.push({name:validName(row.name),ids})
      }
    } finally {
      old?.close()
      fs.rmSync(dir,{recursive:true,force:true})
    }
  }
  return plan
}
function commitImport(db, plan) {
  if (!plan) throw Error('no pending import')
  return transaction(db, () => {
    for (const entry of plan.playlists) lists.createPlaylist(db,{ name:entry.name, tracks:tracks(db,entry.ids) })
    dispatch(db,'prefs',plan.prefs)
  })
}
module.exports = { openLibrary, dispatch, snapshot, previewRequest, importPreview, commitImport, forget }
