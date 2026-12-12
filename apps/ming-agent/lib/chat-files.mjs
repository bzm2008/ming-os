import { randomUUID } from 'node:crypto';
import { createReadStream } from 'node:fs';
import { lstat, mkdir, mkdtemp, open, readFile, rename, rm, writeFile } from 'node:fs/promises';
import { basename, extname, join } from 'node:path';
import { Readable, Transform } from 'node:stream';
import { pipeline } from 'node:stream/promises';
import { LibraryFiles } from './library-files.mjs';
import { isPrivateDirectory, isPrivateFile } from './private-path.mjs';
import { desktopDirectory, desktopId } from './state.mjs';

export const chatFileLimit = 50 * 1024 * 1024;
export const chatFileCount = 5;
const mimeTypes = new Map(Object.entries({
  '.png': 'image/png', '.jpg': 'image/jpeg', '.jpeg': 'image/jpeg', '.gif': 'image/gif',
  '.webp': 'image/webp', '.avif': 'image/avif', '.mp4': 'video/mp4', '.mov': 'video/quicktime', '.webm': 'video/webm',
  '.pdf': 'application/pdf', '.docx': 'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
  '.xlsx': 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
  '.pptx': 'application/vnd.openxmlformats-officedocument.presentationml.presentation',
  '.txt': 'text/plain', '.md': 'text/plain', '.csv': 'text/csv', '.tsv': 'text/plain', '.json': 'application/json',
  '.xml': 'text/plain', '.yaml': 'text/plain', '.yml': 'text/plain', '.toml': 'text/plain',
  '.log': 'text/plain', '.ini': 'text/plain', '.py': 'text/plain', '.js': 'text/plain', '.html': 'text/plain',
  '.css': 'text/plain', '.ts': 'text/plain', '.sh': 'text/plain',
}));
const utf8 = new TextDecoder('utf-8', {fatal: true});

export function normalizeChatFile(value) {
  if (!desktopId.test(value?.id ?? '') || typeof value.name !== 'string' || !value.name.trim() ||
      value.name.length > 180 || /^[. ]|[. ]$/u.test(value.name) || /[\\/:*?"<>|\x00-\x1f\x7f]/u.test(value.name) ||
      !Number.isSafeInteger(value.size) || value.size < 1 || value.size > chatFileLimit) {
    throw new Error('附件无效，单个文件上限为 50 MB。');
  }
  return {id: value.id, name: value.name, size: value.size,
    mimeType: mimeTypes.get(extname(value.name).toLowerCase()) ?? 'application/octet-stream'};
}

export async function chatMediaResponse(files, sessionId, id, range) {
  const {metadata, path} = await files.get(sessionId, id);
  if (!/^(image|video)\//u.test(metadata.mimeType)) return new Response(null, {status: 404});
  let start = 0;
  let end = metadata.size - 1;
  if (range) {
    const parts = /^bytes=(\d*)-(\d*)$/u.exec(range);
    if (parts?.[1]) {
      start = Number(parts[1]);
      if (parts[2]) end = Math.min(end, Number(parts[2]));
    } else start = parts?.[2] ? Math.max(0, metadata.size - Number(parts[2])) : metadata.size;
    if (start > end) return new Response(null, {status: 416, headers: {'Content-Range': `bytes */${metadata.size}`}});
  }
  const headers = {'Content-Type': metadata.mimeType, 'Content-Length': String(end - start + 1),
    'Accept-Ranges': 'bytes', 'X-Content-Type-Options': 'nosniff', 'Cache-Control': 'private, no-store'};
  if (range) headers['Content-Range'] = `bytes ${start}-${end}/${metadata.size}`;
  return new Response(Readable.toWeb(createReadStream(path, {start, end})), {status: range ? 206 : 200, headers});
}

export class ChatFiles {
  constructor({root = desktopDirectory('workspace'), library = new LibraryFiles({root})} = {}) {
    this.root = root;
    this.library = library;
  }

  async directory(sessionId, id, create = false) {
    if (!desktopId.test(sessionId ?? '') || !desktopId.test(id ?? '')) throw new Error('附件标识无效。');
    let path = this.root;
    if (!isPrivateDirectory(await lstat(path))) throw new Error('附件目录不安全。');
    for (const name of ['.chat-files', sessionId]) {
      path = join(path, name);
      if (create) await mkdir(path, {mode: 0o700}).catch(error => { if (error.code !== 'EEXIST') throw error; });
      if (!isPrivateDirectory(await lstat(path))) throw new Error('附件目录不安全。');
    }
    return join(path, id);
  }

  async get(sessionId, id) {
    const directory = await this.directory(sessionId, id);
    if (!isPrivateDirectory(await lstat(directory))) throw new Error('附件目录不安全。');
    const details = join(directory, 'metadata.json');
    const info = await lstat(details);
    if (!isPrivateFile(info, {singleLink: true}) || info.size > 4096) throw new Error('附件记录无效。');
    const record = JSON.parse(await readFile(details, 'utf8'));
    const metadata = normalizeChatFile({...record, id});
    const path = join(directory, 'content');
    const file = await lstat(path);
    if (!isPrivateFile(file, {singleLink: true}) || file.size !== metadata.size) throw new Error('附件文件不可用。');
    return {metadata, path, libraryPath: record.libraryPath};
  }

  async store(sessionId, value, source, {libraryPath, signal} = {}) {
    const metadata = normalizeChatFile(value);
    const directory = await this.directory(sessionId, metadata.id, true);
    const existing = await this.get(sessionId, metadata.id).catch(error => {
      if (error.code !== 'ENOENT') throw error;
      return null;
    });
    if (existing) {
      if (existing.metadata.size !== metadata.size || existing.metadata.name !== metadata.name) {
        throw new Error('附件标识已用于其他文件。');
      }
      return existing.metadata;
    }

    const temporary = await mkdtemp(join(directory, '..', '.upload-'));
    try {
      const handle = await open(join(temporary, 'content'), 'wx', 0o600);
      let size = 0;
      try {
        await pipeline(source(), new Transform({transform(chunk, _encoding, done) {
          size += chunk.length;
          done(size > metadata.size ? new Error('附件超过声明的大小。') : null, chunk);
        }}), handle.createWriteStream(), {signal});
      } finally {
        await handle.close();
      }
      if (size !== metadata.size) throw new Error('附件接收不完整。');
      await writeFile(join(temporary, 'metadata.json'), JSON.stringify({...metadata, libraryPath}), {flag: 'wx', mode: 0o600});
      try {
        await rename(temporary, directory);
      } catch (error) {
        const stored = await this.get(sessionId, metadata.id).catch(() => null);
        if (stored?.metadata.name !== metadata.name || stored.metadata.size !== metadata.size) throw error;
      }
      return metadata;
    } finally {
      await rm(temporary, {recursive: true, force: true});
    }
  }

  async importPath(sessionId, path) {
    const info = await lstat(path);
    if (!info.isFile() || info.isSymbolicLink()) throw new Error('只支持普通文件。');
    return this.store(sessionId, {id: randomUUID(), name: basename(path), size: info.size}, () => createReadStream(path));
  }

  async importArtifact(sessionId, libraryPath, id = randomUUID()) {
    if (typeof libraryPath !== 'string' || !/^artifacts\/[^/\\]+$/u.test(libraryPath)) throw new Error('产物路径无效。');
    const path = await this.library.open({path: libraryPath});
    const info = await lstat(path);
    if (!isPrivateFile(info, {singleLink: true})) throw new Error('产物必须是私有资源库文件。');
    return this.store(sessionId, {id, name: basename(path), size: info.size}, () => createReadStream(path), {libraryPath});
  }

  async receive(sessionId, metadata, openResponse, signal) {
    return this.store(sessionId, metadata, async function* () {
      const body = await openResponse();
      yield* Readable.fromWeb(body);
    }, {signal});
  }

  async saveToLibrary(sessionId, id) {
    const file = await this.get(sessionId, id);
    if (file.libraryPath && await this.library.open({path: file.libraryPath}).catch(() => null)) {
      return {path: file.libraryPath, name: file.metadata.name};
    }
    await this.library.initialize();
    return this.library.importFile({sourcePath: file.path, name: file.metadata.name});
  }

  async promptContext(sessionId, attachments) {
    let remaining = 32_768;
    const result = [];
    for (const {id, name: originalName} of attachments) {
      try {
        const {metadata: {name, size, mimeType}, path} = await this.get(sessionId, id);
        if (size <= 16_384 && size <= remaining && (mimeType.startsWith('text/') || mimeType === 'application/json')) {
          const content = utf8.decode(await readFile(path));
          if (!content.includes('\0')) {
            remaining -= size;
            result.push({name, content});
            continue;
          }
        }
        result.push({name, note: '已保存，当前模型未读取此文件内容。'});
      } catch {
        result.push({name: originalName, note: '当前无法读取此附件。'});
      }
    }
    return result;
  }
}
