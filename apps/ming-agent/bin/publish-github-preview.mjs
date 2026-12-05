#!/usr/bin/env node
import {createHash} from 'node:crypto';
import {createReadStream} from 'node:fs';
import {mkdtemp, readFile, rm, stat, writeFile} from 'node:fs/promises';
import {execFile} from 'node:child_process';
import {promisify} from 'node:util';
import {basename, join, resolve} from 'node:path';
import {tmpdir} from 'node:os';
import {pathToFileURL} from 'node:url';
import {releaseAsset, verifyReleaseManifest} from '../lib/release-manifest.mjs';

const execFileAsync = promisify(execFile);
const repository = 'bzm2008/ming-os';
const previewChannelTag = 'ming-tea-preview';
const trustKeyPath = new URL('../../../assets/trusted-keys/ming-tea-update-public.pem', import.meta.url);
const targets = ['windows-x86_64', 'darwin-aarch64', 'linux-x86_64', 'android-aarch64'];

async function sha256File(path) {
  const hash = createHash('sha256');
  for await (const chunk of createReadStream(path)) hash.update(chunk);
  return hash.digest('hex');
}

async function uploadVerifiedAssets(tag, files, hashes) {
  const {stdout: initial} = await execFileAsync('gh', ['release', 'view', tag, '--repo', repository, '--json', 'assets'],
    {encoding: 'utf8'});
  const currentAssets = new Map(JSON.parse(initial).assets.map(asset => [asset.name, asset.digest]));
  const uploads = files.filter(file => currentAssets.get(basename(file)) !== `sha256:${hashes.get(basename(file))}`);
  if (uploads.length) {
    await execFileAsync('gh', ['release', 'upload', tag, '--repo', repository, '--clobber', ...uploads],
      {encoding: 'utf8'});
  }
  const {stdout: final} = await execFileAsync('gh', ['release', 'view', tag, '--repo', repository, '--json', 'assets'],
    {encoding: 'utf8'});
  const verifiedAssets = new Map(JSON.parse(final).assets.map(asset => [asset.name, asset.digest]));
  for (const file of files) {
    if (verifiedAssets.get(basename(file)) !== `sha256:${hashes.get(basename(file))}`) {
      throw new Error(`GitHub Release 资产摘要与本地文件不符：${basename(file)}`);
    }
  }
}

export async function validatePreviewBundle(directory, manifest, publicKey) {
  if (!/^\d+\.\d+\.\d+-preview$/u.test(manifest?.version || '') ||
      !verifyReleaseManifest(manifest, publicKey)) {
    throw new Error('预览包清单版本无效或签名验证失败。');
  }

  const assets = [];
  for (const target of targets) {
    const declared = releaseAsset(manifest.platforms?.[target]);
    if (!declared) throw new Error(`签名清单缺少有效平台资产：${target}`);
    const name = basename(new URL(declared.url).pathname);
    if (!name || name === 'latest.json' || name === 'SHA256SUMS') throw new Error(`资产文件名无效：${target}`);
    const candidates = [
      join(directory, name),
      join(directory, '..', 'releases', manifest.version, name),
    ];
    const path = (await Promise.all(candidates.map(async candidate => ({
      candidate,
      info: await stat(candidate).catch(() => null),
    })))).find(result => result.info?.isFile())?.candidate ?? candidates[0];
    const info = await stat(path).catch(() => null);
    if (!info?.isFile() || info.size !== declared.size || await sha256File(path) !== declared.sha256) {
      throw new Error(`资产与已签名清单不一致：${target} (${name})`);
    }
    assets.push({name, path, size: info.size, sha256: declared.sha256});
  }
  return assets;
}

async function run() {
  const [directoryArg] = process.argv.slice(2);
  if (!directoryArg) throw new Error('Usage: node bin/publish-github-preview.mjs <release-directory>');
  const directory = resolve(directoryArg);
  const manifestPath = join(directory, 'latest.json');
  const manifest = JSON.parse(await readFile(manifestPath, 'utf8'));
  const publicKey = await readFile(trustKeyPath);
  const assets = await validatePreviewBundle(directory, manifest, publicKey);
  const tag = `v${manifest.version}`;
  const temporaryDirectory = await mkdtemp(join(tmpdir(), 'ming-preview-release-'));
  const checksumPath = join(temporaryDirectory, 'SHA256SUMS');
  const checksumLines = assets.map(asset => `${asset.sha256}  ${asset.name}`);
  checksumLines.push(`${await sha256File(manifestPath)}  latest.json`);
  await writeFile(checksumPath, `${checksumLines.join('\n')}\n`, {flag: 'wx'});
  const releaseFiles = [manifestPath, checksumPath, ...assets.map(asset => asset.path)];
  const releaseHashes = new Map(await Promise.all(releaseFiles.map(async file => [basename(file), await sha256File(file)])));

  try {
    let exists = false;
    try {
      await execFileAsync('gh', ['release', 'view', tag, '--repo', repository], {encoding: 'utf8'});
      exists = true;
    } catch {}

    const title = `铭荼 ${manifest.version} 预览版`;
    const notes = [manifest.notes || '', '', '此 GitHub Release 是签名预览包的下载镜像。OTA 信任仍由生产签名清单决定。',
      '安装前可运行 `sha256sum -c SHA256SUMS` 核对文件。'].join('\n');
    if (exists) {
      await execFileAsync('gh', ['release', 'edit', tag, '--repo', repository, '--title', title,
        '--notes', notes, '--prerelease'], {encoding: 'utf8'});
    } else {
      await execFileAsync('gh', ['release', 'create', tag, '--repo', repository, '--target', 'feat/de-ming-2650',
        '--title', title, '--notes', notes, '--prerelease'], {encoding: 'utf8'});
    }

    await uploadVerifiedAssets(tag, releaseFiles, releaseHashes);
    const {stdout} = await execFileAsync('gh', ['release', 'view', tag, '--repo', repository, '--json', 'url,assets'],
      {encoding: 'utf8'});
    const release = JSON.parse(stdout);
    const uploaded = new Set(release.assets.map(asset => asset.name));
    for (const name of ['latest.json', 'SHA256SUMS', ...assets.map(asset => asset.name)]) {
      if (!uploaded.has(name)) throw new Error(`GitHub Release 缺少已上传资产：${name}`);
    }

    let previewExists = false;
    try {
      await execFileAsync('gh', ['release', 'view', previewChannelTag, '--repo', repository], {encoding: 'utf8'});
      previewExists = true;
    } catch {}
    const previewNotes = [manifest.notes || '', '', '此通道始终指向已验签的最新 Ming Tea 预览清单。安装包地址仍取自清单中的生产 HTTPS 地址。'].join('\n');
    if (previewExists) {
      await execFileAsync('gh', ['release', 'edit', previewChannelTag, '--repo', repository,
        '--title', '铭荼预览更新通道', '--notes', previewNotes, '--prerelease'], {encoding: 'utf8'});
    } else {
      await execFileAsync('gh', ['release', 'create', previewChannelTag, '--repo', repository,
        '--target', 'feat/de-ming-2650', '--title', '铭荼预览更新通道', '--notes', previewNotes, '--prerelease'], {encoding: 'utf8'});
    }
    await uploadVerifiedAssets(previewChannelTag, releaseFiles, releaseHashes);
    process.stdout.write(`${release.url}\nhttps://github.com/${repository}/releases/download/${previewChannelTag}/latest.json\n`);
  } finally {
    await rm(temporaryDirectory, {recursive: true, force: true});
  }
}

if (process.argv[1] && import.meta.url === pathToFileURL(resolve(process.argv[1])).href) await run();
