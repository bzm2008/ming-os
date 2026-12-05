import { execFile, spawn } from 'node:child_process';
import { promisify } from 'node:util';
import { storeConnectorSecret } from './connector-secrets.mjs';

const execute = promisify(execFile);
export function createConnectorLinks({ runtime, fetch: request = globalThis.fetch, exec = execute,
  launch = spawn, store = storeConnectorSecret } = {}) {
  let pending;
  let child;
  let connecting;
  let stopped = false;
  async function attach() {
    const { stdout } = await exec('gh', ['auth', 'token', '--hostname', 'github.com'], {
      timeout: 5000, maxBuffer: 4096, env: { ...process.env, GH_PROMPT_DISABLED: '1' },
    });
    const token = stdout.trim();
    if (!/^[A-Za-z0-9._~-]{1,1024}$/u.test(token)) throw new Error('GitHub 登录未返回有效授权。');
    const response = await request('https://api.github.com/user', {
      headers: { Authorization: 'Bearer ' + token, 'User-Agent': 'Ming-Assistant', Accept: 'application/vnd.github+json' },
      redirect: 'error', signal: AbortSignal.timeout(10_000),
    });
    if (!response.ok) { await response.body?.cancel(); throw new Error('请重新登录 GitHub。'); }
    const text = await response.text();
    if (text.length > 65536) throw new Error('GitHub 账号响应过大。');
    const profile = JSON.parse(text);
    if (typeof profile.login !== 'string' || !/^[a-zA-Z0-9-]{1,39}$/u.test(profile.login)) throw new Error('GitHub 账号无法确认。');
    if (stopped) throw new Error('关联已取消。');
    const credentialRef = 'github_' + profile.login.replaceAll('-', '_');
    await store('github', credentialRef, Buffer.from(JSON.stringify({token})));
    const inventory = await runtime.dispatch('connector.list');
    const old = inventory.accounts.find(account => account.connectorId === 'github' && account.credentialRef === credentialRef);
    const account = await runtime.dispatch('connector.account.save', { ...(old && { id: old.id }),
      connectorId: 'github', label: profile.login, credentialRef, enabled: true });
    // The association action grants the three read capabilities advertised on the card.
    for (const method of inventory.methods.filter(method => method.connectorId === 'github' && method.actionClass === 'read')) {
      await runtime.dispatch('connector.method.set', {accountId: account.id, methodId: method.methodId, allowed: true});
    }
    return { status: 'connected', accountId: account.id, username: profile.login };
  }
  async function start() {
    if (pending?.status === 'pending') return pending;
    try { return await attach(); }
    catch (error) {
      if (error?.code === 'ENOENT') return {status: 'unavailable', message: '请安装 GitHub CLI 后使用浏览器关联。'};
    }
    pending = {status: 'pending', verificationUrl: 'https://github.com/login/device'};
    const env = {...process.env, GH_BROWSER: 'true', BROWSER: 'true'};
    child = launch('gh', ['auth','login','--web','--hostname','github.com','--git-protocol','https','--skip-ssh-key'], {
      env, stdio: ['ignore','pipe','pipe'],
    });
    const parse = chunk => {
      const code = String(chunk).match(/\b[A-Z0-9]{4}-[A-Z0-9]{4}\b/);
      if (code) pending = {...pending, userCode: code[0]};
    };
    child.stdout.on('data', parse);
    child.stderr.on('data', parse);
    child.once('error', () => { pending = {status:'failed',message:'无法启动 GitHub 浏览器登录。'}; });
    child.once('close', code => {
      child = undefined;
      if (stopped) return;
      if (code !== 0) { pending = {status:'failed',message:'GitHub 关联未完成，请重试。'}; return; }
      connecting = attach().then(result => { pending = result; }).catch(() => {
        pending = {status:'failed',message:'授权成功后无法保存账号，请重试。'};
      }).finally(() => { connecting = undefined; });
    });
    child.once('close', () => clearTimeout(timeout));
    const timeout = setTimeout(() => {
      if (child) { child.kill(); child = undefined; pending = {status:'expired',message:'GitHub 登录已过期。'}; }
    }, 600_000);
    timeout.unref();
    return pending;
  }
  return {
    async start() {
      if (connecting) return connecting;
      connecting = Promise.resolve().then(start).finally(() => { connecting = undefined; });
      return connecting;
    },
    status: () => pending ?? {status:'idle'},
    close() { stopped = true; child?.kill(); },
  };
}
