import { copyFile, lstat, mkdir, readdir, rename, rm } from 'node:fs/promises';
import { basename, extname, isAbsolute, join, relative, resolve, sep } from 'node:path';
import { desktopDirectory } from './state.mjs';
import { isPrivateDirectory } from './private-path.mjs';

const folders = ['your_files', 'artifacts', 'podcasts', 'avatars', 'configuration', 'diagnostic', 'symbol'];
const mediaExtensions = new Set(['.png', '.jpg', '.jpeg', '.gif', '.webp', '.svg', '.mp4', '.mov', '.webm']);
const imageExtensions = new Set(['.png', '.jpg', '.jpeg', '.gif', '.webp', '.svg']);
const videoExtensions = new Set(['.mp4', '.mov', '.webm']);
const title = { your_files: 'Documents', artifacts: '产物', podcasts: '播客', avatars: '头像', configuration: '配置', diagnostic: '诊断', symbol: '符号', images: '图片', videos: '视频' };

export class LibraryFiles {
  #root;

  constructor({ root = desktopDirectory('workspace') } = {}) {
    this.#root = resolve(root);
  }

  async initialize() {
    await mkdir(this.#root, { recursive: true, mode: 0o700 });
    const verifyPrivate = async path => {
      const info = await lstat(path);
      if (info.isSymbolicLink() || !isPrivateDirectory(info)) {
        throw new Error('资源库目录必须由当前用户独占并设为 0700。');
      }
    };
    await verifyPrivate(this.#root);
    for (const folder of folders) {
      const path = join(this.#root, folder);
      await mkdir(path, { recursive: true, mode: 0o700 });
      await verifyPrivate(path);
    }
    return this;
  }

  #path(path) {
    if (typeof path !== 'string' || path.includes('\\') || path.includes('\0')) throw new Error('文件路径无效。');
    const resolved = resolve(this.#root, path);
    const rel = relative(this.#root, resolved);
    if (!rel || rel === '..' || rel.startsWith('..' + sep) || resolve(resolved) !== resolved ||
        !folders.includes(rel.split(sep)[0])) throw new Error('文件路径超出资源库。');
    return resolved;
  }

  async #assertNoSymlink(target) {
    let current = this.#root;
    for (const segment of relative(this.#root, target).split(sep)) {
      current = join(current, segment);
      if ((await lstat(current)).isSymbolicLink()) throw new Error('不支持通过符号链接访问资源库文件。');
    }
  }

  async #walk(folder, prefix = '') {
    const directory = join(this.#root, folder, prefix);
    const items = await readdir(directory, { withFileTypes: true });
    const entries = [];
    for (const item of items) {
      if (item.name.startsWith('.')) continue;
      const path = join(prefix, item.name);
      const absolute = this.#path(join(folder, path));
      const info = await lstat(absolute);
      if (info.isSymbolicLink()) continue;
      if (info.isDirectory()) entries.push(...await this.#walk(folder, path));
      else if (info.isFile()) entries.push({ name: item.name, path: join(folder, path).split(sep).join('/'), section: folder,
        type: mediaExtensions.has(extname(item.name).toLowerCase()) ? 'media' : 'file', size: info.size, modifiedAt: info.mtime.toISOString() });
    }
    return entries;
  }

  async list({ section = 'your_files', query = '', limit = 200, offset = 0 } = {}) {
    if (!['recent', ...folders, 'media', 'images', 'videos', 'files', 'search'].includes(section)) throw new Error('资源库分区无效。');
    const all = (await Promise.all(folders.map(folder => this.#walk(folder)))).flat();
    let entries = section === 'recent' ? all.sort((a, b) => b.modifiedAt.localeCompare(a.modifiedAt)).slice(0, 48)
      : section === 'media' ? all.filter(entry => entry.type === 'media')
      : section === 'images' ? all.filter(entry => imageExtensions.has(extname(entry.name).toLowerCase()))
      : section === 'videos' ? all.filter(entry => videoExtensions.has(extname(entry.name).toLowerCase()))
      : section === 'files' ? all.filter(entry => ['configuration', 'diagnostic', 'symbol'].includes(entry.section))
      : folders.includes(section) ? all.filter(entry => entry.section === section) : all;
    const words = String(query).normalize('NFKC').toLocaleLowerCase().trim().split(/\s+/u).filter(Boolean);
    if (section === 'search' || words.length) entries = entries.filter(entry => words.every(word =>
      (entry.path + ' ' + entry.name).normalize('NFKC').toLocaleLowerCase().includes(word)));
    entries.sort((a, b) => b.modifiedAt.localeCompare(a.modifiedAt));
    const start = Math.max(0, Number.isSafeInteger(offset) ? offset : 0);
    const count = Math.max(1, Math.min(200, Number.isSafeInteger(limit) ? limit : 200));
    return { section, title: section === 'recent' ? 'Library' : section === 'media' ? 'All Media' : title[section] ?? 'System files',
      entries: entries.slice(start, start + count), total: entries.length, hasMore: start + count < entries.length };
  }

  async rename({ path, name }) {
    if (typeof name !== 'string' || !/^[^/\\.][^/\\]*$/u.test(name.trim()) || name.length > 180) throw new Error('新文件名无效。');
    const source = this.#path(path);
    await this.#assertNoSymlink(source);
    const info = await lstat(source);
    if (!info.isFile() || info.isSymbolicLink()) throw new Error('只能重命名资源库中的普通文件。');
    const target = join(resolve(source, '..'), name.trim());
    try { await lstat(target); throw new Error('此目录已有同名文件。'); }
    catch (error) { if (error.code !== 'ENOENT') throw error; }
    await rename(source, target);
    return { path: relative(this.#root, target).split(sep).join('/'), name: basename(target) };
  }

  async open({ path }) {
    const target = this.#path(path);
    await this.#assertNoSymlink(target);
    const info = await lstat(target);
    if (!info.isFile() || info.isSymbolicLink()) throw new Error('找不到资源库文件。');
    return target;
  }

  async importFile({ sourcePath, section = 'your_files', name = typeof sourcePath === 'string' ? basename(sourcePath) : '' }) {
    if (!folders.includes(section) || typeof sourcePath !== 'string' || !isAbsolute(sourcePath) ||
        typeof name !== 'string' || !name || name === '.' || name === '..' || /[/\\\0]/u.test(name)) throw new Error('导入文件无效。');
    const sourceInfo = await lstat(sourcePath);
    if (!sourceInfo.isFile() || sourceInfo.isSymbolicLink() || sourceInfo.size > 50 * 1024 * 1024) throw new Error('仅支持 50 MB 以内的普通文件。');
    const target = this.#path(join(section, name));
    try { await lstat(target); throw new Error('此目录已有同名文件。'); }
    catch (error) { if (error.code !== 'ENOENT') throw error; }
    await copyFile(sourcePath, target, 1);
    return { path: join(section, name).split(sep).join('/'), name };
  }

  async importFiles({ sourcePaths, section = 'your_files' }) {
    if (!Array.isArray(sourcePaths) || sourcePaths.length > 100) throw new Error('一次最多选择 100 个文件。');
    const files = [];
    for (const sourcePath of sourcePaths) {
      const name = typeof sourcePath === 'string' ? basename(sourcePath) : '未知文件';
      try {
        files.push({ ...(await this.importFile({ sourcePath, section })), status: 'imported' });
      } catch (error) {
        files.push({ name, status: 'failed', error: error instanceof Error ? error.message : '文件导入失败。' });
      }
    }
    const imported = files.filter(file => file.status === 'imported').length;
    return { imported, failed: files.length - imported, files };
  }

  async remove({ path }) {
    const target = this.#path(path);
    await this.#assertNoSymlink(target);
    const info = await lstat(target);
    if (!info.isFile() || info.isSymbolicLink()) throw new Error('只能删除资源库中的普通文件。');
    await rm(target);
    return { removed: true };
  }
}
