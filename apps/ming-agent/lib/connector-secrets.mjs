import { execFile, spawn } from 'node:child_process';
import { promisify } from 'node:util';
import { connectorError, externalId } from './connector-feishu.mjs';
import { wechatCredentials } from './wechat-ilink.mjs';
import { wecomCredentials } from './wecom-transport.mjs';
import { qqCredentials } from './qq-bot.mjs';
import { feishuBotCredentials } from './feishu-bot-transport.mjs';

const execute = promisify(execFile);
const macService = kind => 'MingAgentConnector-' + kind;
const secretTool = '/usr/bin/secret-tool';

export function secretKey(kind, reference) {
  if (!['feishu-doc', 'feishu-im', 'feishu-bot', 'github', 'mcp', 'mcp-oauth', 'wechat-ilink', 'wecom-aibot', 'qq-bot'].includes(kind) || !externalId(reference, /^[A-Za-z][A-Za-z0-9_-]{0,63}$/u)) {
    throw connectorError('invalid_input', '凭据引用无效。');
  }
  return ['application', 'ming-agent', 'component', 'connectors', 'kind', kind, 'reference', reference];
}

export async function resolveConnectorSecret(kind, reference) {
  const attributes = secretKey(kind, reference);
  try {
    const { stdout } = process.platform === 'darwin'
      ? await execute('/usr/bin/security', ['find-generic-password', '-s', macService(kind), '-a', reference, '-w'], {timeout: 5000, maxBuffer: 65536})
      : await execute(secretTool, ['lookup', ...attributes], { timeout: 5000, maxBuffer: 65536 });
    return parseConnectorSecret(kind, JSON.parse(stdout));
  } catch {
    throw connectorError('credentials_unavailable', '系统密钥环中没有可用的连接器凭据。');
  }
}

export function parseConnectorSecret(kind, value) {
  if (kind === 'wechat-ilink') return wechatCredentials(value);
  if (kind === 'wecom-aibot') return wecomCredentials(value);
  if (kind === 'qq-bot') return qqCredentials(value);
  if (kind === 'feishu-bot') return feishuBotCredentials(value);
  if (kind === 'mcp-oauth') {
    if (!value || typeof value !== 'object' || Array.isArray(value) ||
        typeof value.serverUrl !== 'string' || value.serverUrl.length > 2048 ||
        Buffer.byteLength(JSON.stringify(value)) > 60_000 ||
        Object.keys(value).some(key => !['serverUrl', 'clientInformation', 'tokens', 'tokensExpireAt', 'codeVerifier', 'oauthState', 'discovery'].includes(key))) {
      throw connectorError('invalid_input', 'MCP 授权凭据无效。');
    }
    return structuredClone(value);
  }
  if (kind === 'github' || kind === 'mcp') {
    if (!value || typeof value !== 'object' || Array.isArray(value) || Object.keys(value).length !== 1 ||
        typeof value.token !== 'string' || !(kind === 'github' ? /^[A-Za-z0-9._~-]{1,1024}$/u : /^[A-Za-z0-9._~+\/=-]{1,1024}$/u).test(value.token)) {
      throw connectorError('invalid_input', '令牌凭据 JSON 无效。');
    }
    return {token: value.token};
  }
  const token = kind === 'feishu-im' ? value?.verificationToken : value?.appSecret;
  const isSecret = text => typeof text === 'string' && /^[\x21-\x7e]{1,256}$/u.test(text);
  const hasApp = kind === 'feishu-doc' || value?.appId !== undefined || value?.appSecret !== undefined;
  if (!['feishu-doc', 'feishu-im'].includes(kind) || !isSecret(token) ||
      (hasApp && (!externalId(value?.appId, /^cli_[A-Za-z0-9_-]{1,120}$/u) || !isSecret(value?.appSecret))) ||
      (value?.tenantKey !== undefined && (!hasApp || !externalId(value.tenantKey, /^[A-Za-z0-9_-]{1,120}$/u)))) {
    throw connectorError('invalid_input', '凭据 JSON 无效。');
  }
  return {
    ...(kind === 'feishu-im' ? { verificationToken: token } : {}),
    ...(hasApp ? { appId: value.appId, appSecret: value.appSecret } : {}),
    ...(value.tenantKey !== undefined ? { tenantKey: value.tenantKey } : {}),
  };
}

export async function clearConnectorSecret(kind, reference) {
  const attributes = secretKey(kind, reference);
  try {
    if (process.platform === 'darwin') {
      await execute('/usr/bin/security', ['delete-generic-password', '-s', macService(kind), '-a', reference], {timeout: 5000});
    } else {
      await execute(secretTool, ['clear', ...attributes], {timeout: 5000});
    }
  } catch (error) {
    if (process.platform === 'darwin' && error.code === 44 ||
        process.platform !== 'darwin' && error.code === 1 && !error.stderr?.trim()) return;
    throw connectorError('credentials_unavailable', '无法从系统密钥环移除连接器凭据。');
  }
}

export async function storeConnectorSecret(kind, reference, input) {
  const attributes = secretKey(kind, reference);
  const content = Buffer.isBuffer(input) ? input : Buffer.from(input);
  let saved;
  try {
    saved = Buffer.from(JSON.stringify(parseConnectorSecret(kind, JSON.parse(content.toString('utf8')))));
  } catch {
    throw connectorError('invalid_input', '凭据 JSON 无效。');
  }
  if (process.platform === 'darwin') {
    const quote = value => "'" + value.replaceAll("'", "'\\''") + "'";
    try {
      await new Promise((resolve, reject) => {
        const child = spawn('/usr/bin/security', ['-i'], {stdio:['pipe','ignore','ignore'],timeout:30_000});
        child.on('error', reject);
        child.stdin.on('error', reject);
        child.on('close', code => code === 0 ? resolve() : reject(connectorError('credentials_unavailable', '无法存储账号授权。')));
        child.stdin.end('add-generic-password -U -s ' + quote(macService(kind)) + ' -a ' + quote(reference) + ' -w ' + quote(saved.toString()) + '\n');
      });
    } finally { saved.fill(0); }
    return;
  }
  return new Promise((resolve, reject) => {
    const child = spawn(secretTool, ['store', '--label=Ming Agent connector ' + kind, ...attributes], {
      stdio: ['pipe', 'ignore', 'ignore'], timeout: 30_000,
    });
    const unavailable = () => reject(connectorError('credentials_unavailable', '无法写入系统密钥环。'));
    child.on('error', unavailable);
    child.stdin.on('error', unavailable);
    child.on('close', code => code === 0 ? resolve() : unavailable());
    child.stdin.end(saved);
  }).finally(() => saved.fill(0));
}
