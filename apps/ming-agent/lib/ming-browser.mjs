import { spawn } from 'node:child_process';
import { constants, accessSync } from 'node:fs';

export const browserToolNames = Object.freeze(['browser_capabilities', 'browser_open_link', 'browser_open_briefing', 'browser_search_web']);
const launcher = '/usr/bin/ming-browserctl';
const schema = 'os.ming.browser.v1';
const commands = new Set(['capabilities', 'open-link', 'open-briefing', 'search-web']);
const errors = new Set(['invalid_url', 'invalid_url_list', 'invalid_search_query', 'unknown_operation', 'invalid_request', 'no_desktop_session',
  'approval_unavailable', 'user_declined', 'browser_unavailable']);
const sessionEnv = ['DISPLAY', 'WAYLAND_DISPLAY', 'XAUTHORITY', 'DBUS_SESSION_BUS_ADDRESS',
  'XDG_RUNTIME_DIR', 'XDG_DATA_HOME', 'XDG_CONFIG_HOME', 'XDG_CACHE_HOME', 'LANG', 'LC_ALL', 'HOME'];

export function canUseBrowser(env = process.env, access = accessSync) {
  if (process.platform !== 'linux' || env.MING_AGENT_DESKTOP_SOURCE || !(env.DISPLAY || env.WAYLAND_DISPLAY)) return false;
  try { access(launcher, constants.X_OK); return true; } catch { return false; }
}

export function callBrowser(command, input, signal, run = spawn) {
  const failure = error => ({schema, ok:false, error});
  if (signal?.aborted) return Promise.resolve(failure('cancelled'));
  if (!commands.has(command) || (command === 'open-link' &&
      (typeof input !== 'string' || input.length < 1 || input.length > 1200))) {
    return Promise.resolve(failure('invalid_request'));
  }
  if (command === 'open-briefing' &&
      (!Array.isArray(input) || input.length < 2 || input.length > 4 ||
       Array.from(input).some(url => typeof url !== 'string' || url.length < 1 || url.length > 256))) {
    return Promise.resolve(failure('invalid_request'));
  }
  if (command === 'search-web' && (
      typeof input !== 'string' || !input.trim() || input.length > 512 || [...input].length > 256 ||
      input.trim().startsWith('-') || /[\p{Cc}\p{Cf}\p{Cs}\p{Zl}\p{Zp}]/u.test(input))) {
    return Promise.resolve(failure('invalid_search_query'));
  }
  const requestUrls = command === 'open-briefing' ? [...input] : undefined;
  const body = command === 'open-link' ? JSON.stringify({schema, url:input}) :
    command === 'open-briefing' ? JSON.stringify({schema, urls:requestUrls}) :
    command === 'search-web' ? JSON.stringify({schema, query:input}) : '';
  const normalized = value => {
    const parts = /^https:\/\/([^/]+)(\/.*)?$/.exec(value);
    return parts && `https://${parts[1].toLowerCase()}${parts[2] ?? '/'}`;
  };
  const env = {PATH:'/usr/bin:/bin'};
  for (const key of sessionEnv) if (process.env[key]) env[key] = process.env[key];

  return new Promise(resolve => {
    let child;
    try {
      child = run(launcher, [command], {env, detached:true, stdio:['pipe','pipe','ignore']});
    } catch {
      return resolve(failure('browser_unavailable'));
    }
    let settled = false, length = 0;
    const output = [];
    function finish(value) {
      if (settled) return;
      settled = true;
      signal?.removeEventListener('abort', abort);
      clearTimeout(timer);
      resolve(value);
    }
    function stop(error) {
      finish(failure(error));
      // Also close the desktop review dialog when the current request is cancelled.
      try {
        if (child.pid) process.kill(-child.pid, 'SIGTERM');
        else child.kill();
      } catch {}
    }
    const abort = () => stop('cancelled');
    const timer = setTimeout(() => stop('approval_unavailable'), command === 'capabilities' ? 5_000 : 93_000);
    signal?.addEventListener('abort', abort, {once:true});
    if (signal?.aborted) abort();
    child.on('error', error => finish(failure(error.code === 'ENOENT' ? 'not_installed' : 'browser_unavailable')));
    child.stdin.on('error', () => {});
    child.stdout.on('data', chunk => {
      if (settled) return;
      length += chunk.length;
      if (length > 16_384) return stop('invalid_response');
      output.push(chunk);
    });
    child.on('close', code => {
      if (settled) return;
      try {
        const reply = JSON.parse(Buffer.concat(output).toString('utf8'));
        if (reply?.schema === schema && code === 0 && reply.ok === true && command === 'search-web' &&
            reply.result?.search_requested === true && reply.result?.destination === 'firefox_default_search_engine' &&
            Object.keys(reply.result).length === 2) {
          return finish({schema, ok:true, result:{search_requested:true, destination:'firefox_default_search_engine'}});
        }
        if (reply?.schema === schema && code === 0 && reply.ok === true && (
          (command === 'capabilities' && reply.result?.schema === schema && reply.result?.operations) ||
          (command === 'open-link' && reply.result?.launch_requested === true &&
            typeof reply.result?.url === 'string' && reply.result.url === normalized(input)) ||
          (command === 'open-briefing' && reply.result?.launch_requested === true &&
            Array.isArray(reply.result.urls) && reply.result.urls.length === requestUrls.length &&
            reply.result.urls.every((url, index) => typeof url === 'string' && url === normalized(requestUrls[index])))
        )) return finish({schema, ok:true, result:reply.result});
        if (reply?.schema === schema && code === 2 && reply.ok === false && errors.has(reply.error)) {
          return finish(failure(reply.error));
        }
      } catch {}
      finish(failure('invalid_response'));
    });
    child.stdin.end(body);
  });
}
