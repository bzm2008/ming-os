import { readFileSync } from 'node:fs';
import { execFileSync } from 'node:child_process';
import { homedir } from 'node:os';
import { join } from 'node:path';
import { pathToFileURL } from 'node:url';

export function siliconcloudConfig(home = homedir()) {
  try {
    const value = JSON.parse(readFileSync(join(home, '.baiwork', 'config.json'), 'utf8')).siliconflow;
    return typeof value === 'string' ? { key: value } : value ?? {};
  } catch (error) {
    if (error.code === 'ENOENT') return {};
    throw new Error('Cannot read SiliconCloud settings from Baiwork.');
  }
}

export function siliconcloudKey(home = homedir(), env = process.env, getKeychain = execFileSync) {
  const config = siliconcloudConfig(home);
  const key = env.SILICONFLOW_API_KEY || config.key || config.api_key;
  if (typeof key === 'string' && key.trim()) return key.trim();
  if (process.platform === 'darwin' && typeof config.key_ref === 'string' && /^[\w.-]+$/.test(config.key_ref)) {
    try {
      return getKeychain('/usr/bin/security', ['find-generic-password', '-s', 'bai-work', '-a', config.key_ref, '-w'],
        { encoding: 'utf8', stdio: ['ignore', 'pipe', 'ignore'], timeout: 10_000 }).trim();
    } catch {
      return '';
    }
  }
  return '';
}

export function modelsConfig(settings, keyCommand, config = siliconcloudConfig()) {
  if (settings.defaultProvider !== 'ming-siliconcloud') {
    throw new Error('Ming Agent requires the ming-siliconcloud provider. Check .pi/settings.json.');
  }
  if (typeof settings.defaultModel !== 'string' || !/^[^\s,*?\[\]]+$/.test(settings.defaultModel)) {
    throw new Error('Ming Agent requires an exact SiliconCloud model ID. Check .pi/settings.json or MING_SILICONCLOUD_MODEL.');
  }
  const base = new URL(config.base_url || 'https://api.siliconflow.cn/v1');
  if (!['https://api.siliconflow.cn', 'https://api.siliconflow.com'].includes(base.origin) ||
      !['/', '/v1', '/v1/'].includes(base.pathname) || base.username || base.password || base.search || base.hash) {
    throw new Error('SiliconCloud needs an official HTTPS API origin.');
  }
  return { providers: { [settings.defaultProvider]: {
    baseUrl: `${base.origin}/v1`, api: 'openai-completions', apiKey: keyCommand,
    models: [{ id: settings.defaultModel, name: settings.defaultModel, input: ['text'] }],
  } } };
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  const key = siliconcloudKey();
  if (key) process.stdout.write(key);
  else process.exitCode = 1;
}
