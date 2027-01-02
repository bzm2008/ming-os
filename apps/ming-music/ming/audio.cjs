// Bounded header parsing. Never decode audio or load arbitrary file URLs in the main process.
const fs = require('node:fs')
const path = require('node:path')
const { Readable } = require('node:stream')
const { AUDIO_TYPES, extensionOf } = require('./core/src/server/local/formats.mjs')
const { trackId, fromFileName, MAX_FILES, MAX_DEPTH } = require('./core/src/server/local/library.mjs')
const { putLibraryTrack, readLibraryTrack } = require('./core/src/server/local/rows.mjs')
const { transaction } = require('./core/src/server/db/sql.mjs')
const HEADER = 128 * 1024
const clean = s => String(s || '').replace(/[\p{Cc}\p{Cf}]/gu, '').trim().slice(0, 200)
const supported = file => Object.hasOwn(AUDIO_TYPES, extensionOf(file))

function metadata(b, ext) {
  const at = (s, i = 0) => b.toString('latin1', i, i + s.length) === s
  const tags = {}
  const allowed = {
    wav: () => (at('RIFF') || at('RF64')) && at('WAVE', 8),
    flac: () => at('fLaC'), ogg: () => at('OggS'), oga: () => at('OggS'), opus: () => at('OggS'),
    webm: () => b.readUInt32BE(0) === 0x1a45dfa3,
    m4a: () => at('ftyp', 4), aac: () => at('ID3') || (b.readUInt16BE(0) & 0xfff6) === 0xfff0,
    mp3: () => at('ID3') || (b.readUInt16BE(0) & 0xffe0) === 0xffe0
  }
  if (!Object.hasOwn(allowed, ext) || b.length < 12 || !allowed[ext]()) throw Error('audio-header')
  const grab = (name, value) => {
    const key = ({ TITLE: 'title', ARTIST: 'artist', ALBUM: 'album', TIT2: 'title', TPE1: 'artist', TALB: 'album' })[name]
    if (typeof key === 'string' && !tags[key]) tags[key] = clean(value)
  }
  // Durations for other formats are filled in by the sandboxed audio decoder.
  if (ext === 'wav') {
    let rate
    for (let i = 12; i + 8 <= b.length;) {
      const size = b.readUInt32LE(i + 4)
      if (at('fmt ', i) && i + 20 <= b.length) rate = b.readUInt32LE(i + 16)
      if (at('data', i) && rate) { tags.duration = size / rate; break }
      i += 8 + size + size % 2
    }
  }
  if (at('ID3') && [3,4].includes(b[3])) {
    for (let i = 10; i + 10 < b.length;) {
      const size = b[3] === 3 ? b.readUInt32BE(i + 4) :
        b.subarray(i + 4, i + 8).reduce((n, c) => n * 128 + (c & 127), 0)
      if (!size || i + 10 + size > b.length) break
      const name = b.toString('ascii', i, i + 4)
      if (['TIT2', 'TPE1', 'TALB'].includes(name)) {
        const encoding = ['latin1', b[i+11] === 254 ? 'utf-16be' : 'utf-16le', 'utf-16be', 'utf-8'][b[i+10]]
        if (encoding) grab(name, new TextDecoder(encoding).decode(b.subarray(i+11, i+10+Math.min(1024, size))))
      }
      i += 10 + size
    }
  }
  if (ext === 'flac' || at('OggS')) {
    let pos = -1
    if (ext === 'flac') {
      for (let i = 4; i + 4 <= b.length;) {
        const len = b.readUIntBE(i + 1, 3)
        if ((b[i] & 127) === 4) { pos = i + 4; break }
        if ((b[i] & 127) === 0 && len === 34 && i + 38 <= b.length) {
          const rate = b.readUIntBE(i+14, 3) >>> 4
          if (rate) tags.duration = (b.readUIntBE(i+17, 5) % 2**36) / rate
        }
        if (b[i] & 128) break
        i += len + 4
      }
    } else {
      for (const mark of ['OpusTags', '\x03vorbis']) {
        const i = b.indexOf(mark)
        if (i >= 0) { pos = i + mark.length; break }
      }
    }
    if (pos >= 0 && pos + 4 <= b.length) {
      pos += 4 + b.readUInt32LE(pos)
      if (pos + 4 <= b.length) {
        const count = Math.min(128, b.readUInt32LE(pos))
        pos += 4
        for (let n = 0; n < count && pos + 4 <= b.length; n++) {
          const len = b.readUInt32LE(pos)
          pos += 4
          if (len < 1024 && pos + len <= b.length) {
            const field = b.toString('utf8', pos, pos + len)
            const split = field.indexOf('=')
            if (split > 0) grab(field.slice(0, split).toUpperCase(), field.slice(split + 1))
          }
          pos += len
        }
      }
    }
  }
  return tags
}

async function openLocal(file) {
  if (!supported(file) || !path.isAbsolute(file) || !((await fs.promises.lstat(file)).isFile())) throw Error('not-file')
  const f = await fs.promises.open(file, fs.constants.O_RDONLY | fs.constants.O_NOFOLLOW | fs.constants.O_NONBLOCK)
  try {
    const st = await f.stat()
    if (!st.isFile() || !st.size) throw Error('empty')
    return { f, st }
  } catch (e) { await f.close(); throw e }
}

async function describe(file, previous) {
  const { f, st } = await openLocal(file)
  try {
    const b = Buffer.alloc(Math.min(HEADER, st.size))
    const { bytesRead } = await f.read(b, 0, b.length, 0)
    const tags = metadata(b.subarray(0,bytesRead), extensionOf(file))
    const fallback = fromFileName(file)
    return {
      id: trackId(file), path: file, title: tags.title || clean(fallback.title) || '未命名',
      artist: tags.artist || clean(fallback.artist) || '未知歌手', album: tags.album,
      duration: tags.duration || (previous?.mtime === st.mtimeMs ? previous.duration : undefined),
      addedAt: previous?.addedAt ?? Date.now(), size: st.size, mtime: st.mtimeMs, dev: st.dev, ino: st.ino
    }
  } finally { await f.close() }
}

async function indexAudio(db, paths, { folder = false, signal, progress = () => {} } = {}) {
  const waiting = []
  const files = new Set()
  let skipped = 0, limited = false
  if (folder) {
    const dir = paths[0]
    if (!(await fs.promises.lstat(dir)).isDirectory()) throw Error('folder')
    waiting.push([dir, 0])
  } else {
    for (const file of paths.slice(0, MAX_FILES)) if (supported(file)) files.add(path.resolve(file))
    limited = paths.length > MAX_FILES
  }
  let visited = 0
  for (let i = 0; i < waiting.length && !limited; i++) {
    const [dir, depth] = waiting[i]
    try {
      const entries = await fs.promises.opendir(dir)
      for await (const entry of entries) {
        signal?.throwIfAborted()
        if (++visited > 100000 || files.size >= MAX_FILES) { limited = true; break }
        if (entry.name.startsWith('.')) continue
        const file = path.join(dir, entry.name)
        if (entry.isDirectory() && depth < MAX_DEPTH) waiting.push([file, depth + 1])
        if (entry.isFile() && supported(file)) files.add(file)
      }
    } catch { signal?.throwIfAborted(); skipped++ }
  }
  const rows = []
  let count = db.prepare('SELECT count(*) AS n FROM library_tracks').get().n
  for (const file of files) {
    signal?.throwIfAborted()
    const previous = readLibraryTrack(db, trackId(file))
    if (!previous && count >= MAX_FILES) { limited = true; continue }
    try {
      rows.push(await describe(file, previous))
      if (!previous) count++
    } catch { skipped++ }
    if ((rows.length + skipped) % 50 === 0) progress(rows.length + skipped, files.size)
  }
  signal?.throwIfAborted()
  transaction(db, () => {
    for (const row of rows) putLibraryTrack(db,row)
    if (folder && rows.length) require('./core/src/server/local/rows.mjs').addLibraryFolder(db,paths[0])
  })
  return { ids: rows.map(row => 'local:' + row.id), skipped, limited }
}

// CoCo local/stream Range semantics, but validate and stream the same descriptor.
async function serveAudio(db, id, range) {
  if (!/^[a-f0-9]{20}$/.test(id)) return new Response(null, { status:404 })
  const row = readLibraryTrack(db, id)
  if (!row || trackId(row.path) !== id) return new Response(null, { status:404 })
  const opened = await openLocal(row.path).catch(() => null)
  if (!opened) return new Response(null, { status:404 })
  const { f, st } = opened
  const size = st.size
  if (size !== row.size || st.mtimeMs !== row.mtime || st.dev !== row.dev || st.ino !== row.ino) {
    await f.close()
    return new Response(null, { status:409 })
  }
  const headers = { 'Content-Type': AUDIO_TYPES[extensionOf(row.path)], 'Accept-Ranges':'bytes', 'Cache-Control':'no-store', 'X-Content-Type-Options':'nosniff' }
  const m = range?.match(/^bytes=(\d*)-(\d*)$/)
  const start = !range ? 0 : m?.[1] ? Number(m[1]) : Math.max(0, size - Number(m?.[2]))
  const end = m?.[1] && m[2] ? Math.min(size-1, Number(m[2])) : size-1
  if (!Number.isSafeInteger(start) || start > end || start >= size) {
    await f.close()
    return new Response(null, { status:416, headers:{ 'Content-Range':'bytes */' + size } })
  }
  if (range) headers['Content-Range'] = 'bytes ' + start + '-' + end + '/' + size
  headers['Content-Length'] = String(end - start + 1)
  return new Response(Readable.toWeb(f.createReadStream({start, end})), {status:range ? 206 : 200, headers})
}
module.exports = { metadata, indexAudio, serveAudio }
