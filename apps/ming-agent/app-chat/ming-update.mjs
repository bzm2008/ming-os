import { platform as nodePlatform, arch as nodeArch } from 'node:process';
import { readFileSync } from 'node:fs';
import { createWriteStream } from 'node:fs';
import { mkdtemp, rm } from 'node:fs/promises';
import { createHash } from 'node:crypto';
import { join } from 'node:path';
import { Readable, Transform } from 'node:stream';
import { pipeline } from 'node:stream/promises';
import { releaseAsset, verifyReleaseManifest } from '../lib/release-manifest.mjs';

const DEFAULT_TIMEOUT_MS = 8_000;
const DEFAULT_MANIFEST_URL = 'https://sca-hub.cn/api/ming-tea/update';
const DEFAULT_MIRROR_MANIFEST_URL = 'https://gitee.com/bai-sca/ming-tea-updates/raw/main/latest.json';
const DEFAULT_GITHUB_PREVIEW_MANIFEST_URL = 'https://github.com/bzm2008/ming-os/releases/download/ming-tea-preview/latest.json';
const GITHUB_PREVIEW_ASSET_BASE_URL = 'https://github.com/bzm2008/ming-os/releases/download/ming-tea-preview/';

function bundledValue(fileName) {
  try {
    return readFileSync(new URL(`./${fileName}`, import.meta.url), 'utf8').trim();
  } catch {
    return '';
  }
}

function targetKey(platform, arch) {
  const normalizedPlatform = String(platform || '').toLowerCase();
  const normalizedArch = ['arm64', 'aarch64'].includes(String(arch || '').toLowerCase()) ? 'aarch64' : 'x86_64';
  if (normalizedPlatform === 'win32' || normalizedPlatform === 'windows') return `windows-${normalizedArch}`;
  if (normalizedPlatform === 'darwin' || normalizedPlatform === 'macos' || normalizedPlatform === 'mac') return `darwin-${normalizedArch}`;
  if (normalizedPlatform === 'linux') return `linux-${normalizedArch}`;
  return null;
}

function versionParts(value) {
  const match = String(value || '').trim().replace(/^v/i, '').match(/^(\d+)(?:\.(\d+))?(?:\.(\d+))?(?:[-+].*)?$/);
  return match ? [Number(match[1]), Number(match[2] || 0), Number(match[3] || 0), String(value).match(/-(.+)$/u)?.[1] || ''] : null;
}

function compareVersions(left, right) {
  const a = versionParts(left);
  const b = versionParts(right);
  if (!a || !b) return null;
  for (let index = 0; index < 3; index += 1) {
    if (a[index] !== b[index]) return a[index] > b[index] ? 1 : -1;
  }
  if (a[3] !== b[3]) return a[3] ? -1 : 1;
  if (a[3] && b[3]) return a[3].localeCompare(b[3], undefined, {numeric: true, sensitivity: 'case'});
  return 0;
}

function manifestUrlFromEnv(env = process.env) {
  return manifestUrlsFromEnv(env)[0] || '';
}

function manifestUrlsFromEnv(env = process.env) {
  const configured = String(env.MING_TEA_UPDATE_URLS || bundledValue('release-urls.json') || '').trim();
  const legacy = String(env.MING_TEA_UPDATE_MANIFEST_URL || bundledValue('release-url') || '').trim();
  let configuredUrls = [];
  if (configured) {
    try {
      const parsed = JSON.parse(configured);
      if (Array.isArray(parsed)) configuredUrls = parsed.map(value => String(value).trim()).filter(Boolean);
    } catch {}
    if (!configuredUrls.length) configuredUrls = configured.split(',').map(value => value.trim()).filter(Boolean);
  }
  const urls = configuredUrls.length ? configuredUrls : legacy ? [legacy] :
    [DEFAULT_MIRROR_MANIFEST_URL, DEFAULT_GITHUB_PREVIEW_MANIFEST_URL, DEFAULT_MANIFEST_URL].filter(Boolean);
  return [...new Set(urls)];
}

function publicKeyFromEnv(env = process.env) {
  return String(env.MING_TEA_UPDATE_PUBLIC_KEY || bundledValue('release-public.pem')).trim();
}

function validateUrl(value) {
  const parsed = new URL(value);
  if (parsed.protocol === 'https:') return parsed;
  if (parsed.protocol === 'http:' && ['localhost', '127.0.0.1'].includes(parsed.hostname)) return parsed;
  throw new Error('更新清单必须使用 HTTPS。');
}

function supportedPackage(target, url) {
  const pathname = new URL(url).pathname.toLowerCase();
  return packageExtensions[target]?.some(extension => pathname.endsWith(extension)) === true;
}

async function fetchUpdate(url, options, fetchImpl) {
  const githubRelease = new URL(url).href.startsWith(GITHUB_PREVIEW_ASSET_BASE_URL);
  const response = await fetchImpl(url, {
    ...options,
    redirect: githubRelease ? 'manual' : options.redirect,
  });
  if (!githubRelease || ![301, 302, 303, 307, 308].includes(response.status)) return response;

  await response.body?.cancel();
  const location = response.headers.get('location');
  const assetUrl = location ? new URL(location, url) : null;
  if (assetUrl?.origin !== 'https://release-assets.githubusercontent.com' || assetUrl.username || assetUrl.password) {
    throw new Error('GitHub 更新重定向地址无效。');
  }
  return fetchImpl(assetUrl, {...options, redirect: 'error'});
}

export async function checkMingUpdate({
  env = process.env,
  currentVersion = '0.0.0',
  platform = nodePlatform,
  arch = nodeArch,
  timeoutMs = DEFAULT_TIMEOUT_MS,
  fetchImpl = globalThis.fetch,
} = {}) {
  const manifestUrls = manifestUrlsFromEnv(env);
  if (!manifestUrls.length) return { status: 'not_configured', currentVersion, target: targetKey(platform, arch) };
  const publicKey = publicKeyFromEnv(env);
  if (typeof fetchImpl !== 'function') return { status: 'unavailable', currentVersion, target: targetKey(platform, arch), error: '当前运行时没有网络请求能力。' };
  const failures = [];
  const failureKinds = [];
  let notPublishedCount = 0;
  let bestResult;
  for (const [index, manifestUrl] of manifestUrls.entries()) {
    if (index >= 2 && bestResult) break;
    let url;
    try { url = validateUrl(manifestUrl); }
    catch (error) { failures.push(`${manifestUrl}：${error.message}`); failureKinds.push('invalid_config'); continue; }
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), Math.max(500, Number(timeoutMs) || DEFAULT_TIMEOUT_MS));
    try {
      const response = await fetchUpdate(url, {headers: {accept: 'application/json'}, signal: controller.signal}, fetchImpl);
      if (!response.ok) {
        const detail = await response.json().catch(() => ({}));
        const notPublished = response.status === 404 && detail?.error?.code === 'ming_tea_release_not_published';
        if (notPublished) notPublishedCount += 1;
        failures.push(`${url.host}：${notPublished ? '尚未发布更新清单' : `HTTP ${response.status}`}`);
        failureKinds.push(notPublished ? 'not_published' : 'unavailable');
        continue;
      }
      if (!publicKey) {
        await response.body?.cancel();
        return { status: 'invalid_config', currentVersion, target: targetKey(platform, arch), error: '未配置可信的铭荼发布公钥。' };
      }
      const manifest = await response.json();
      if (!verifyReleaseManifest(manifest, publicKey)) { failures.push(`${url.host}：更新清单签名无效`); failureKinds.push('invalid_manifest'); continue; }
      const latestVersion = String(manifest?.version || '').trim();
      const comparison = compareVersions(latestVersion, currentVersion);
      if (!latestVersion || comparison === null) { failures.push(`${url.host}：清单缺少有效版本号`); failureKinds.push('invalid_manifest'); continue; }
      const target = targetKey(platform, arch);
      const asset = target ? releaseAsset(manifest?.platforms?.[target]) : null;
      if (!asset) { failures.push(`${url.host}：清单未包含 ${target || '当前'} 平台`); failureKinds.push('unsupported_target'); continue; }
      if (!supportedPackage(target, asset.url)) {
        failures.push(`${url.host}：${target} 更新包必须是可执行安装器`);
        failureKinds.push('unsupported_target');
        continue;
      }
      const result = {
        status: comparison > 0 ? 'update_available' : 'up_to_date', currentVersion, latestVersion, target,
        notes: typeof manifest.notes === 'string' ? manifest.notes : '',
        publishedAt: typeof manifest.pub_date === 'string' ? manifest.pub_date : '',
        url: url.hostname === 'github.com'
          ? new URL(encodeURIComponent(new URL(asset.url).pathname.split('/').pop()), GITHUB_PREVIEW_ASSET_BASE_URL).href
          : asset.url,
        downloadFallbackUrl: url.hostname === 'github.com' ? asset.url : '',
        sha256: asset.sha256, size: asset.size, sourceUrl: url.href,
        fallbackUsed: manifestUrls.indexOf(manifestUrl) > 0,
      };
      if (!bestResult || compareVersions(result.latestVersion, bestResult.latestVersion) > 0) bestResult = result;
    } catch (error) {
      failures.push(`${url.host}：${error?.name === 'AbortError' ? '检查更新超时' : '无法读取更新清单'}`);
      failureKinds.push('unavailable');
    } finally { clearTimeout(timer); }
  }
  if (bestResult) return bestResult;
  if (notPublishedCount === manifestUrls.length) return { status: 'not_published', currentVersion, target: targetKey(platform, arch),
    error: '生产服务器尚未发布更新清单。' };
  if (failureKinds.length === 1 && ['invalid_manifest', 'unsupported_target'].includes(failureKinds[0]))
    return { status: failureKinds[0], currentVersion, target: targetKey(platform, arch), error: failures[0] };
  return { status: 'unavailable', currentVersion, target: targetKey(platform, arch),
    error: `所有更新来源均不可用。${failures.join('；')}` };
}

const packageExtensions = {
  'darwin-aarch64': ['.dmg', '.pkg'],
  'darwin-x86_64': ['.dmg', '.pkg'],
  'linux-x86_64': ['.deb'],
  // Windows updates must be an installer so the downloaded artifact can replace the active install.
  'windows-x86_64': ['.msi', '.exe'],
};

export function installerArguments(target, processId) {
  if (target !== 'windows-x86_64' || !Number.isSafeInteger(processId) || processId <= 0) return [];
  return [`/WAITPID=${processId}`];
}

export function linuxInstallerCommand(target, file) {
  if (target !== 'linux-x86_64' || typeof file !== 'string' || !file) return null;
  return {command: '/usr/bin/pkexec', args: ['/usr/bin/apt-get', 'install', '--yes', '--', file]};
}

export async function downloadMingUpdate(update, directory, {fetchImpl = globalThis.fetch} = {}) {
  const asset = releaseAsset(update);
  if (update?.status !== 'update_available' || !asset) throw new Error('没有已验签的可用更新。');
  const pathname = new URL(asset.url).pathname.toLowerCase();
  const extension = packageExtensions[update.target]?.find(value => pathname.endsWith(value));
  if (!extension) throw new Error('当前平台的更新包格式不受支持。');

  const staging = await mkdtemp(join(directory, 'ming-update-'));
  const file = join(staging, 'Ming-Tea' + extension);
  const signal = AbortSignal.timeout(15 * 60_000);
  try {
    let lastError;
    const downloadUrls = [...new Set([asset.url, update.downloadFallbackUrl].filter(Boolean))];
    for (const downloadUrl of downloadUrls) {
      try {
        const response = await fetchUpdate(downloadUrl, {redirect: 'error', signal,
          headers: {'accept-encoding': 'identity'}}, fetchImpl);
        if (!response.ok || !response.body) {
          await response.body?.cancel();
          throw new Error(`更新包下载失败（HTTP ${response.status}）。`);
        }
        const hash = createHash('sha256');
        let received = 0;
        const verifyChunk = new Transform({
          transform(chunk, _encoding, callback) {
            received += chunk.length;
            if (received > asset.size) return callback(new Error('更新包大小与签名清单不符。'));
            hash.update(chunk);
            callback(null, chunk);
          },
        });
        await pipeline(Readable.fromWeb(response.body), verifyChunk,
          createWriteStream(file, {flags: 'wx', mode: 0o600}), {signal});
        if (received !== asset.size || hash.digest('hex') !== asset.sha256) {
          throw new Error('更新包大小或 SHA-256 与签名清单不符。');
        }
        return file;
      } catch (error) {
        lastError = error;
        await rm(file, {force: true});
      }
    }
    throw lastError || new Error('更新包下载失败。');
  } catch (error) {
    await rm(staging, {recursive: true, force: true});
    throw error;
  }
}

export { compareVersions, manifestUrlFromEnv, manifestUrlsFromEnv, publicKeyFromEnv, targetKey,
  DEFAULT_MANIFEST_URL, DEFAULT_MIRROR_MANIFEST_URL, DEFAULT_GITHUB_PREVIEW_MANIFEST_URL };
