import {existsSync} from 'node:fs';
import {execFile} from 'node:child_process';
import {fileURLToPath} from 'node:url';
import {join} from 'node:path';
import {setTimeout as delay} from 'node:timers/promises';

const helper = name => fileURLToPath(new URL(`./computer-${name}`, import.meta.url));

function invoke(request, signal) {
  const drivers = {
    linux:['/usr/bin/python3', '-I', '-B', helper('linux.py')],
    darwin:existsSync(helper('mac')) ? [helper('mac')] : ['/usr/bin/swift', helper('mac.swift')],
    win32:[join(process.env.SystemRoot || 'C:\\Windows', 'System32', 'WindowsPowerShell', 'v1.0', 'powershell.exe'),
      '-NoLogo', '-NoProfile', '-NonInteractive', '-File', helper('windows.ps1')],
  };
  const [file, ...args] = drivers[process.platform];
  return new Promise((resolve, reject) => {
    const child = execFile(file, args, {signal, windowsHide:true, timeout:12_000, maxBuffer:512*1024}, (error, stdout) => {
      if (!error) {
        try { return resolve(JSON.parse(stdout)); } catch { /* Invalid driver response. */ }
      }
      const hint = process.platform === 'darwin' ? '请检查系统设置中的辅助功能与自动化权限。' : '请检查系统辅助功能服务。';
      reject(new Error(`无法读取应用控件。${hint}如已提交操作，请先检查结果。`));
    });
    child.stdin.on('error', () => {});
    child.stdin.end(JSON.stringify(request));
  });
}

export function openNative(app, signal) {
  let windowId;
  const stop = new AbortController();
  return {
    close: () => stop.abort(),
    async run(command, cancel) {
      if (command.action === 'scroll') throw new Error('当前仅支持在网页中滚动。');
      const active = AbortSignal.any([signal, cancel, stop.signal]);
      const call = async operation => {
        const result = await invoke({app, windowId, ...operation}, active);
        if (result.error === 'permission') throw new Error('请在 macOS 系统设置 → 隐私与安全性 → 辅助功能中允许铭荼访问。');
        if (result.error === 'missing') throw new Error('没有找到唯一匹配的应用窗口，请打开应用并使用完整的进程名。');
        if (result.error || !result.windowId || (windowId && result.windowId !== windowId)) {
          throw new Error('窗口或控件已发生变化，请检查操作结果。');
        }
        windowId = result.windowId;
        return result;
      };
      if (command.action !== 'inspect') {
        await call(command);
        await delay(250, undefined, {signal:active});
      }
      return call({action:'inspect'});
    },
  };
}
