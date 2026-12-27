// Only these pinned upstream sources are needed for a fully offline build.
const fs = require('node:fs')
const path = require('node:path')
const root = path.resolve(__dirname, '..')
const files = [
  'electron/main/open-files-argv', 'src/lib/local-client', 'src/types/music',
  'src/server/db/migrations', 'src/server/db/sql',
  'src/server/local/rows', 'src/server/local/library', 'src/server/local/formats',
  'src/server/music/errors', 'src/server/music/ids',
  'src/server/user-data/legacy', 'src/server/user-data/listening', 'src/server/user-data/playlists',
  'src/server/user-data/tracks', 'src/server/user-data/types',
  'src/components/player/play-mode', 'src/components/player/queue-ops'
].map(name => name + '.ts')
module.exports = { root, files }
if (require.main === module) {
  if (process.argv.length !== 3) throw Error('Usage: node ming/source.cjs NEW_SOURCE_DIRECTORY')
  const target = path.resolve(process.argv[2])
  if (target.startsWith(__dirname + path.sep)) throw Error('Choose a destination outside ming/')
  fs.mkdirSync(target)
  for (const f of ['LICENSE', ...files]) {
    fs.mkdirSync(path.dirname(path.join(target, f)), { recursive: true })
    fs.copyFileSync(path.join(root, f), path.join(target, f))
  }
  fs.cpSync(__dirname, path.join(target, 'ming'), {
    recursive: true, filter: file => !['core', '.DS_Store', 'node_modules'].includes(path.basename(file))
  })
}
