import { execFile } from 'node:child_process';
import { randomUUID } from 'node:crypto';
import { existsSync } from 'node:fs';
import { lstat, mkdir } from 'node:fs/promises';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { isPrivateDirectory, isPrivateFile } from './private-path.mjs';
import { desktopDirectory } from './state.mjs';

const exporter = fileURLToPath(new URL('../office/ming-export.py', import.meta.url));
const pptxRuntime = fileURLToPath(new URL('../office/vendor/pptx/__init__.py', import.meta.url));
const bundledPython = fileURLToPath(new URL('../../../../python/bin/python3.12', import.meta.url));
const python = process.platform === 'darwin' && existsSync(bundledPython) ? bundledPython : '/usr/bin/python3';
export const officeTools = Object.freeze({pdf: 'create_pdf', docx: 'create_docx', pptx: 'create_pptx', xlsx: 'create_xlsx'});

export function officeAvailable() {
  return existsSync(python) && existsSync(exporter) && existsSync(pptxRuntime);
}

export async function exportDocument({kind, title, data}, signal, run = execFile) {
  signal?.throwIfAborted();
  if (typeof kind !== 'string' || !Object.hasOwn(officeTools, kind) || typeof title !== 'string' || !title.trim() ||
      [...title].length > 100 || /[\x00-\x1f\x7f]/u.test(title) || !data ||
      typeof data !== 'object' || Array.isArray(data)) throw new Error('文档格式、标题或内容无效。');
  const input = JSON.stringify({kind, title, data});
  if (Buffer.byteLength(input) > 240_000) throw new Error('文档请求过大。');

  const directory = join(desktopDirectory('workspace'), 'artifacts');
  await mkdir(directory, {recursive: true, mode: 0o700});
  if (!isPrivateDirectory(await lstat(directory))) throw new Error('文档目录必须是私有目录。');
  signal?.throwIfAborted();
  // Fixed prefix avoids reserved device names and hidden files.
  const label = [...title.trim().replace(/[\\/:*?"<>|]/gu, ' ').replace(/\s+/gu, ' ')].slice(0, 56).join('').trim();
  const filename = `铭荼-${label || '文档'}-${randomUUID().slice(0, 8)}.${kind}`;
  const target = join(directory, filename);

  const size = await new Promise((resolve, reject) => {
    const child = run(python, ['-I', '-B', exporter, target], {
      signal, timeout: 30_000, maxBuffer: 65_536, env: {PATH: '/usr/bin:/bin', LANG: 'C.UTF-8'},
    }, (error, stdout) => {
      try {
        const result = JSON.parse(stdout);
        if (error || result.ok !== true || !Number.isSafeInteger(result.size) || result.size < 1) {
          throw new Error(result.error || '文档导出失败。');
        }
        resolve(result.size);
      } catch (failure) {
        reject(error && !stdout ? new Error('文档导出失败，请检查生成组件。') : failure);
      }
    });
    child.stdin.on('error', reject);
    child.stdin.end(input);
  });
  const info = await lstat(target);
  if (!isPrivateFile(info, {singleLink: true}) || info.size !== size) throw new Error('无法核对生成的文档。');
  return {filename, format: kind, size, libraryPath: `artifacts/${filename}`};
}
