import { readFileSync } from 'node:fs';
import { freemem } from 'node:os';

const editorMinimumBytes = 600 * 1024 * 1024;

export function memory_budget(availableBytes) {
  const allowEditor = Number.isFinite(availableBytes) && availableBytes >= editorMinimumBytes;
  return { allowEditor, reason: allowEditor ? '' : '内存不足，先关掉其他程序，再打开小程序编辑器。' };
}

export function availableMemory() {
  if (process.platform !== 'linux') return freemem();
  try {
    const available = /^MemAvailable:[ \t]+(\d+)[ \t]+kB$/m.exec(readFileSync('/proc/meminfo', 'utf8'));
    if (available) return Number(available[1]) * 1024;
  } catch {}
  return freemem();
}
