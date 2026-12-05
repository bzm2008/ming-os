// Pure helpers for the Worker's authenticated /api/hosts protocol and the signed release manifest.
const idPattern = /^[A-Za-z0-9_-]{1,160}$/u;

export function normalizeHosts(value) {
  const hosts = Array.isArray(value?.hosts) ? value.hosts.filter(item => idPattern.test(item?.id || '')).slice(0, 50).map(item => ({
    id: item.id,
    kind: item.kind === 'official-vps' ? 'official-vps' : 'desktop',
    online: item.online === true,
    lastSeenAt: typeof item.lastSeenAt === 'string' ? item.lastSeenAt : '',
  })) : [];
  const defaultHostId = idPattern.test(value?.defaultHostId || '') ? value.defaultHostId : null;
  return {defaultHostId, hosts};
}

export function hostLabel(host, hosts = []) {
  if (!host) return '未登记主机';
  if (host.kind === 'official-vps') {
    const official = hosts.filter(item => item.kind === 'official-vps');
    return official.length > 1 ? `官方 VPS ${official.indexOf(host) + 1}` : '官方 VPS';
  }
  return `桌面 ${host.id.slice(0, 6)}`;
}

// Only the user's own registered desktops are selectable. Cloud hosts have no supply yet, so the web/phone
// settings show a disabled "coming soon" placeholder and never send a request for one.
export function desktopHosts(hosts = []) { return hosts.filter(item => item.kind === 'desktop'); }
export const cloudHostPlaceholder = '云主机，敬请期待';

// state: ok | unsupported | offline | unknown. Text never claims online without the Worker saying so.
export function routingSummary({state = 'unknown', defaultHostId = null, hosts = []} = {}) {
  if (state === 'unsupported') return {tone: 'muted', canSend: true, text: '云端服务未提供主机列表（旧版），由桌面主机自动接收。'};
  if (state === 'offline') return {tone: 'muted', canSend: true, text: '离线：主机状态未确认，消息会在连接恢复后发送。'};
  if (state !== 'ok') return {tone: 'muted', canSend: true, text: '正在读取运行主机…'};
  const desktops = desktopHosts(hosts);
  const host = desktops.find(item => item.id === defaultHostId);
  if (!host) {
    const cloud = hosts.some(item => item.id === defaultHostId && item.kind !== 'desktop') ? '云主机暂未开放。' : '';
    return {tone: 'warn', canSend: false, text: cloud + (desktops.length ? '请在设置里选择要连接的桌面电脑。' : '还没有登记的桌面电脑。请在桌面登录同一 SCA 账户。')};
  }
  return host.online
    ? {tone: 'ok', canSend: true, text: `已连接${hostLabel(host, hosts)} · 在线`}
    : {tone: 'warn', canSend: false, text: `${hostLabel(host, hosts)} 离线。请打开该电脑，或在设置里选择另一台在线电脑。`};
}

// Picks the conversation model from the backend catalog. Free plans default to the free model instead of
// auto; paid plans keep auto and any explicit available choice. A legacy auto-only catalog stays on auto.
export function defaultModelId(models = [], current = '', planKey = '') {
  const ids = models.filter(item => typeof item?.id === 'string' && item.available !== false).map(item => item.id);
  const free = planKey === 'free';
  if (ids.includes(current) && !(free && current === 'auto' && ids.includes('free'))) return current;
  if ((free || !ids.includes('auto')) && ids.includes('free')) return 'free';
  return ids.includes('auto') ? 'auto' : ids[0] ?? 'auto';
}

export function hostsFailure(status, body) {
  if (status === 404 && body?.error === 'host_not_found') return {state: 'ok', message: '这台主机尚未登记，列表已刷新。'};
  if (status === 404 || status === 405) return {state: 'unsupported', message: '云端服务暂不支持切换运行主机。'};
  if (status === 403) return {state: 'ok', message: '当前票据无权切换运行主机。'};
  return {state: 'offline', message: '暂时无法读取运行主机。'};
}

function canonicalJson(value) {
  if (Array.isArray(value)) return '[' + value.map(canonicalJson).join(',') + ']';
  if (value !== null && typeof value === 'object') {
    return '{' + Object.keys(value).sort().map(key => JSON.stringify(key) + ':' + canonicalJson(value[key])).join(',') + '}';
  }
  return JSON.stringify(value);
}

function base64UrlBytes(value) {
  const normalized = value.replaceAll('-', '+').replaceAll('_', '/');
  const binary = atob(normalized.padEnd(Math.ceil(normalized.length / 4) * 4, '='));
  return Uint8Array.from(binary, character => character.charCodeAt(0));
}

function pemBytes(pem) {
  const body = String(pem || '').replace(/-----(BEGIN|END) PUBLIC KEY-----/gu, '').replace(/\s+/gu, '');
  return body ? base64UrlBytes(body.replaceAll('+', '-').replaceAll('/', '_').replace(/=+$/u, '')) : null;
}

export function releaseAsset(value) {
  if (typeof value?.url !== 'string' || !/^[a-f0-9]{64}$/u.test(value.sha256 || '') ||
      !Number.isSafeInteger(value.size) || value.size < 1) return null;
  try {
    const url = new URL(value.url);
    if (url.protocol !== 'https:' || url.username || url.password || url.hash) return null;
    return {url: url.href, sha256: value.sha256, size: value.size};
  } catch { return null; }
}

// Returns 'verified', 'invalid', 'no_key' or 'unsupported'. Only 'verified' may be shown as signed.
export async function verifyManifest(manifest, publicKeyPem, subtle = globalThis.crypto?.subtle) {
  const spki = pemBytes(publicKeyPem);
  if (!spki) return 'no_key';
  if (!subtle) return 'unsupported';
  if (!/^[A-Za-z0-9_-]{86}$/u.test(manifest?.manifest_signature || '')) return 'invalid';
  let key;
  try { key = await subtle.importKey('spki', spki, {name: 'Ed25519'}, false, ['verify']); }
  catch { return 'unsupported'; }
  const {manifest_signature: signature, ...body} = manifest;
  try {
    return await subtle.verify({name: 'Ed25519'}, key, base64UrlBytes(signature), new TextEncoder().encode(canonicalJson(body))) ? 'verified' : 'invalid';
  } catch { return 'invalid'; }
}

export const releaseTargets = {'windows-x86_64': 'Windows', 'darwin-aarch64': 'macOS (Apple 芯片)', 'linux-x86_64': 'Ming OS', 'android-aarch64': 'Android'};

export function manifestSummary(manifest, verification) {
  const version = typeof manifest?.version === 'string' && /^\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?$/u.test(manifest.version) ? manifest.version : null;
  if (!version) return {status: 'invalid', text: '更新清单缺少有效版本号。', assets: []};
  const assets = verification === 'verified' ? Object.entries(releaseTargets).flatMap(([target, label]) => {
    const asset = releaseAsset(manifest.platforms?.[target]);
    return asset ? [{target, label, ...asset}] : [];
  }) : [];
  const status = verification === 'verified' ? 'verified' : verification === 'invalid' ? 'invalid' : 'unverified';
  const text = status === 'verified' ? `最新版本 ${version} · 清单 Ed25519 签名已验证` :
    status === 'invalid' ? '更新清单签名无效，已忽略其中的下载地址。' :
      `服务器报告最新版本 ${version}。浏览器未能验签（${verification === 'no_key' ? '网页未配置发布公钥' : '浏览器不支持 Ed25519'}），不提供下载链接，请在桌面端检查更新。`;
  return {status, version, text, assets, notes: status === 'verified' && typeof manifest.notes === 'string' ? manifest.notes.slice(0, 2000) : ''};
}

export async function verifiedDesktopRelease(manifest, publicKey) {
  const result = manifestSummary(manifest, await verifyManifest(manifest, publicKey));
  const targets = new Set(result.assets.map(asset => asset.target));
  const desktopTargets = ['windows-x86_64', 'darwin-aarch64', 'linux-x86_64'];
  return result.status === 'verified' && desktopTargets.every(target => targets.has(target)) ? result : null;
}
