import { readFileSync } from 'node:fs';
import { freemem } from 'node:os';

const editorMinimumBytes = 600 * 1024 * 1024;

export function memory_budget(availableBytes) {
  const allowEditor = Number.isFinite(availableBytes) && availableBytes >= editorMinimumBytes;
  const mbAvailable = Math.floor(availableBytes / 1024 / 1024);
  const mbNeeded = Math.floor(editorMinimumBytes / 1024 / 1024);
  const reason = allowEditor ? '' :
    `小程序编辑器需要 ${mbNeeded} MiB 可用内存，当前只有 ${mbAvailable} MiB。\n` +
    `建议：关闭浏览器标签页、其他应用，或重启系统释放内存。`;
  return { allowEditor, reason };
}

export function availableMemory() {
  if (process.platform !== 'linux') return freemem();
  try {
    const available = /^MemAvailable:[ \t]+(\d+)[ \t]+kB$/m.exec(readFileSync('/proc/meminfo', 'utf8'));
    if (available) return Number(available[1]) * 1024;
  } catch {}
  return freemem();
}
