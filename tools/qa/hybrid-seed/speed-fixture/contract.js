// The release API has already performed its server-side signature check. All
// torrent properties are nevertheless bound to that exact current ISO here.
export const TORRENT_BASE = 'https://downloads.sca-hub.cn/ota/'
export const TORRENT_TRACKERS = Object.freeze([
  'wss://ming.sca-hub.cn/ota/tracker/ws',
  'https://ming.sca-hub.cn/ota/tracker/announce',
])
export const MAX_TORRENT_BYTES = 2 * 1024 * 1024
const HEX256 = /^[a-f0-9]{64}$/
const HEX160 = /^[a-f0-9]{40}$/
const ISO_NAME = /^ming-os-[A-Za-z0-9][A-Za-z0-9._-]{0,148}\.iso$/
const VERSION = /^27\.\d+\.\d+(?:-(?:preview|beta|rc)\.\d+)?$/

export function descriptorBoundToRelease(release, descriptor) {
  if (!release || !descriptor || descriptor.schema_version !== 1 ||
      typeof release.version !== 'string' || !VERSION.test(release.version) ||
      typeof release.checksum !== 'string' || !HEX256.test(release.checksum) ||
      typeof release.filename !== 'string' || !ISO_NAME.test(release.filename) || !Number.isSafeInteger(release.size) || release.size < 1 ||
      release.download_url !== TORRENT_BASE + release.checksum + '.iso' ||
      descriptor.iso_sha256 !== release.checksum || descriptor.size !== release.size ||
      descriptor.filename !== release.filename || typeof descriptor.torrent_sha256 !== 'string' ||
      !HEX256.test(descriptor.torrent_sha256) || typeof descriptor.infohash !== 'string' || !HEX160.test(descriptor.infohash) ||
      descriptor.torrent_url !== TORRENT_BASE + release.checksum + '.torrent') return null
  return {
    schema_version: 1, iso_sha256: descriptor.iso_sha256, size: descriptor.size,
    filename: descriptor.filename, torrent_sha256: descriptor.torrent_sha256,
    infohash: descriptor.infohash, torrent_url: descriptor.torrent_url,
    version: release.version,
  }
}

export function normalizeBrowserTorrent(release) {
  if (release?.ready !== true || release?.download_available !== true ||
      !(release.signedRelease === true || release.preview === true) ||
      release.torrent?.version !== release.version) return null
  const channel = release.signedRelease === true ? 'stable' : 'preview'
  if (release.channel !== channel) return null
  const descriptor = descriptorBoundToRelease(release, release.torrent)
  return descriptor && { ...descriptor, download_url: release.download_url, channel }
}

export function matchesCurrentApiRelease(method, api) {
  if (!api || !method) return false
  const current = normalizeBrowserTorrent({
    ...api, filename: api.iso_filename,
    signedRelease: api.signed_public_release === true,
    preview: api.channel === 'preview' && api.prerelease === true,
  })
  // Compare identity and transport safety fields only. Presentation metadata,
  // archive URLs, additional API fields and challenge tokens are not identity.
  return !!current && ['channel', 'version', 'iso_sha256', 'size', 'filename',
    'torrent_sha256', 'infohash', 'torrent_url', 'download_url']
    .every(field => current[field] === method[field])
}

function demand(condition) {
  if (!condition) throw new Error('种子元数据与签名镜像不匹配。')
}

function ascii(value) {
  demand(value instanceof Uint8Array && value.length <= 512)
  let text = ''
  for (const byte of value) {
    demand(byte >= 32 && byte <= 126)
    text += String.fromCharCode(byte)
  }
  return text
}

// Strict bounded bencode: track the original raw 'info' bytes instead of
// hashing a re-encoding, and reject duplicate/noncanonical dictionary keys.
function parseRoot(bytes) {
  demand(bytes instanceof Uint8Array && bytes.length > 0 && bytes.length <= MAX_TORRENT_BYTES)
  let cursor = 0, nodes = 0
  function read(depth) {
    demand(depth <= 8 && cursor < bytes.length && ++nodes <= 16000)
    const start = cursor
    const head = bytes[cursor++]
    let value
    if (head === 105) { // i<number>e
      const begin = cursor
      while (cursor < bytes.length && bytes[cursor] !== 101) cursor++
      demand(cursor < bytes.length && cursor - begin <= 18)
      const number = ascii(bytes.subarray(begin, cursor++))
      demand(/^(?:0|-?[1-9][0-9]*)$/.test(number) && Number.isSafeInteger(Number(number)))
      value = Number(number)
    } else if (head === 108 || head === 100) { // list or dictionary
      if (head === 108) {
        value = []
        while (cursor < bytes.length && bytes[cursor] !== 101) value.push(read(depth + 1).value)
      } else {
        value = new Map()
        let previous = null
        while (cursor < bytes.length && bytes[cursor] !== 101) {
          const key = ascii(read(depth + 1).value)
          demand(key.length > 0 && (previous === null || previous < key))
          previous = key
          value.set(key, read(depth + 1))
        }
      }
      demand(cursor < bytes.length && bytes[cursor++] === 101)
    } else { // byte string: <length>:<bytes>
      cursor--
      while (cursor < bytes.length && bytes[cursor] >= 48 && bytes[cursor] <= 57) cursor++
      demand(cursor > start && cursor - start <= 8 && bytes[cursor] === 58)
      const digits = ascii(bytes.subarray(start, cursor++))
      demand(/^(?:0|[1-9][0-9]*)$/.test(digits))
      const length = Number(digits)
      demand(length <= bytes.length - cursor)
      value = bytes.subarray(cursor, cursor += length)
    }
    return { start, end: cursor, value }
  }
  const root = read(0)
  demand(cursor === bytes.length && root.value instanceof Map)
  return root.value
}

const read = (map, key) => map.get(key)?.value

export function inspectV1Torrent(bytes, descriptor) {
  const root = parseRoot(bytes)
  const infoNode = root.get('info')
  const info = infoNode?.value
  demand(info instanceof Map && [...info.keys()].every(k => ['length', 'name', 'piece length', 'pieces', 'private'].includes(k)))
  demand(!info.has('private') || read(info, 'private') === 0 || read(info, 'private') === 1)
  const pieceLength = read(info, 'piece length')
  const pieces = read(info, 'pieces')
  demand(ascii(read(info, 'name')) === descriptor.filename && read(info, 'length') === descriptor.size)
  demand(Number.isSafeInteger(pieceLength) && pieceLength >= 16384 && pieceLength <= 8 * 1024 * 1024 &&
      (pieceLength & (pieceLength - 1)) === 0)
  demand(pieces instanceof Uint8Array && pieces.length === Math.ceil(descriptor.size / pieceLength) * 20)
  demand(!root.has('nodes') && !root.has('httpseeds'))
  const seed = read(root, 'url-list')
  const webSeeds = seed instanceof Uint8Array ? [ascii(seed)] : Array.isArray(seed) ? seed.map(ascii) : []
  demand(webSeeds.length === 1 && webSeeds[0] === TORRENT_BASE + descriptor.iso_sha256 + '.iso')
  const announceList = read(root, 'announce-list')
  const announce = [ascii(read(root, 'announce'))]
  if (announceList !== undefined) {
    demand(Array.isArray(announceList) && announceList.length <= 8)
    for (const group of announceList) {
      demand(Array.isArray(group) && group.length > 0 && group.length <= 8)
      announce.push(...group.map(ascii))
    }
  }
  const unique = [...new Set(announce)]
  demand(unique.length === TORRENT_TRACKERS.length && unique.every(uri => TORRENT_TRACKERS.includes(uri)))
  return {
    infoBytes: bytes.subarray(infoNode.start, infoNode.end),
    pieceLength, pieces, announce: unique, webSeeds,
  }
}

export function bytesToHex(bytes) {
  return Array.from(bytes, n => n.toString(16).padStart(2, '0')).join('')
}

export async function hexDigest(algorithm, bytes) {
  return bytesToHex(new Uint8Array(await globalThis.crypto.subtle.digest(algorithm, bytes)))
}

export async function verifyTorrentBytes(bytes, descriptor) {
  demand(await hexDigest('SHA-256', bytes) === descriptor.torrent_sha256)
  const parsed = inspectV1Torrent(bytes, descriptor)
  demand(await hexDigest('SHA-1', parsed.infoBytes) === descriptor.infohash)
  return { ...parsed, infohash: descriptor.infohash }
}
