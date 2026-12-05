import assert from 'node:assert/strict';
import { generateKeyPairSync, webcrypto } from 'node:crypto';
import { readFile } from 'node:fs/promises';
import test from 'node:test';
import { hostLabel, hostsFailure, manifestSummary, normalizeHosts, routingSummary, verifyManifest, verifiedDesktopRelease } from '../public/hosts-state.mjs';
import { signReleaseManifest } from '../../lib/release-manifest.mjs';

const desktop = {id: 'desk-123456789', kind: 'desktop', online: true, lastSeenAt: '2026-11-28T00:00:00.000Z'};
const vps = {id: 'official-a', kind: 'official-vps', online: false, lastSeenAt: '2026-11-28T00:00:00.000Z'};

test('normalizes the Worker hosts payload and drops invalid entries', () => {
  const value = normalizeHosts({defaultHostId: 'official-a', hosts: [desktop, vps, {id: 'bad id'}, {id: 'x', kind: 'evil'}]});
  assert.equal(value.defaultHostId, 'official-a');
  assert.deepEqual(value.hosts.map(item => [item.id, item.kind]), [['desk-123456789', 'desktop'], ['official-a', 'official-vps'], ['x', 'desktop']]);
  assert.deepEqual(normalizeHosts({defaultHostId: '../x'}), {defaultHostId: null, hosts: []});
  assert.equal(hostLabel(vps, [desktop, vps]), '官方 VPS');
  assert.equal(hostLabel(desktop, [desktop]), '桌面 desk-1');
});

test('routing never reports online or allows sending to an offline default host', () => {
  assert.deepEqual(routingSummary({state: 'ok', defaultHostId: desktop.id, hosts: [desktop, vps]}).canSend, true);
  const offline = routingSummary({state: 'ok', defaultHostId: vps.id, hosts: [desktop, vps]});
  assert.equal(offline.canSend, false);
  assert.match(offline.text, /暂未开放/u);
  const offlineDesktop = {...desktop, online: false};
  assert.match(routingSummary({state: 'ok', defaultHostId: desktop.id, hosts: [offlineDesktop]}).text, /离线/u);
  assert.equal(routingSummary({state: 'ok', defaultHostId: null, hosts: []}).canSend, false);
  assert.doesNotMatch(routingSummary({state: 'offline'}).text, /在线/u);
  assert.match(routingSummary({state: 'unsupported'}).text, /旧版/u);
});

test('distinguishes legacy services from unknown hosts and forbidden tickets', () => {
  assert.equal(hostsFailure(404, {error: 'not_found'}).state, 'unsupported');
  assert.equal(hostsFailure(404, {error: 'host_not_found'}).state, 'ok');
  assert.equal(hostsFailure(403, {error: 'forbidden'}).state, 'ok');
  assert.equal(hostsFailure(503, {}).state, 'offline');
});

test('browser verification accepts only manifests signed by the configured Ed25519 key', async () => {
  const keys = generateKeyPairSync('ed25519', {privateKeyEncoding: {type: 'pkcs8', format: 'pem'}, publicKeyEncoding: {type: 'spki', format: 'pem'}});
  const other = generateKeyPairSync('ed25519', {privateKeyEncoding: {type: 'pkcs8', format: 'pem'}, publicKeyEncoding: {type: 'spki', format: 'pem'}});
  const asset = {url: 'https://sca-hub.cn/downloads/ming.apk', sha256: 'a'.repeat(64), size: 10};
  const manifest = signReleaseManifest({version: '1.2.0', pub_date: '2026-11-28', notes: '修复', platforms: {'android-aarch64': asset}}, keys.privateKey);
  assert.equal(await verifyManifest(manifest, keys.publicKey, webcrypto.subtle), 'verified');
  assert.equal(await verifyManifest(manifest, other.publicKey, webcrypto.subtle), 'invalid');
  assert.equal(await verifyManifest({...manifest, version: '9.9.9'}, keys.publicKey, webcrypto.subtle), 'invalid');
  assert.equal(await verifyManifest(manifest, '', webcrypto.subtle), 'no_key');
  const verified = manifestSummary(manifest, 'verified');
  assert.equal(verified.assets[0].sha256, asset.sha256);
  const unverified = manifestSummary(manifest, 'no_key');
  assert.equal(unverified.status, 'unverified');
  assert.deepEqual(unverified.assets, []);
  assert.doesNotMatch(unverified.text, /已验证/u);
});

test('every element id used by the web client exists in index.html', async () => {
  const [script, html] = await Promise.all([readFile(new URL('../public/app.js', import.meta.url), 'utf8'),
    readFile(new URL('../public/index.html', import.meta.url), 'utf8')]);
  const ids = new Set([...html.matchAll(/\bid="([^"]+)"/gu)].map(match => match[1]));
  const used = new Set([...script.matchAll(/\$\('([^']+)'\)/gu)].map(match => match[1]));
  const missing = [...used].filter(id => !ids.has(id) && !['feed-prompt'].includes(id));
  assert.deepEqual(missing, []);
  assert.match(script, /'https:\/\/sca-hub\.cn\/api\/ming-tea\/update'/u);
  assert.doesNotMatch(script + html, /gitee/iu);
  assert.match(html, /prefers-reduced-motion:reduce/u);
  assert.match(html, /id="update-panel"[^>]*\bhidden\b/u);
  const htmlIds = [...html.matchAll(/\bid="([^"]+)"/gu)].map(([, id]) => id);
  assert.equal(new Set(htmlIds).size, htmlIds.length, 'HTML element IDs must be unique');
});

test('the shared pet remains available in a compact dock when the inspector is collapsed', async () => {
  const [html, script, pet, css] = await Promise.all([
    readFile(new URL('../public/index.html', import.meta.url), 'utf8'),
    readFile(new URL('../public/app.js', import.meta.url), 'utf8'),
    readFile(new URL('../public/pet.mjs', import.meta.url), 'utf8'),
    readFile(new URL('../public/pet.css', import.meta.url), 'utf8'),
  ]);
  assert.match(html, /id="pet-dock-slot"[^>]*hidden/u);
  assert.match(script, /pet\.moveTo\(\$\('pet-dock-slot'\),\s*\{\s*compact:\s*true\s*\}\)/u);
  assert.match(script, /pet\.moveTo\(\$\('pet-slot'\),\s*\{\s*compact:\s*false\s*\}\)/u);
  assert.match(pet, /moveTo\(container,\s*\{ compact = false \} = \{\}\)/u);
  assert.match(pet, /data-compact/u);
  assert.match(pet, /art\.disabled = !current\.taskId && root\.dataset\.compact !== 'true'/u);
  assert.match(pet, /art\.disabled = !current\.taskId && !compact/u);
  assert.match(pet, /onOpenInspector/u);
  assert.match(script, /function syncPetDock\(\)/u);
  assert.match(script, /function setInspector\(open\)/u);
  assert.match(css, /\.ming-pet\[data-compact="true"\]/u);
});

test('the web workspace exposes compact account controls, attachments, starter prompts, and collapsible feed guidance', async () => {
  const [html, script] = await Promise.all([
    readFile(new URL('../public/index.html', import.meta.url), 'utf8'),
    readFile(new URL('../public/app.js', import.meta.url), 'utf8'),
  ]);
  assert.match(html, /id="report-problem-open"[\s\S]*?class="sidebar-account-actions"[\s\S]*?id="connection-toggle"[\s\S]*?id="settings-shortcut"/u);
  assert.match(html, /id="attachment-input"[^>]*type="file"/u);
  assert.match(html, /id="attachment-button"/u);
  assert.match(html, /id="mic-button"[\s\S]*?id="send-button"/u);
  assert.match(script, /attachment-input/u);
  assert.match(script, /附件最多/u);
  assert.match(script, /feed-guidance/u);
  assert.match(script, /盯一只股票/u);
  assert.match(script, /整理邮箱/u);
  assert.match(script, /目标示例/u);
  assert.match(html, /sidebar[^\n]*transition/u);
  assert.match(html, /nav button[^\n]*transition/u);
});

test('workspace collections distinguish ideas, goals, and saved resources while retaining action endpoints', async () => {
  const [script, html] = await Promise.all([
    readFile(new URL('../public/app.js', import.meta.url), 'utf8'),
    readFile(new URL('../public/index.html', import.meta.url), 'utf8'),
  ]);
  assert.match(script, /setAttribute\('data-collection'/u);
  assert.match(script, /setAttribute\('data-kind'/u);
  assert.match(script, /idea\.accept/u);
  assert.match(script, /resource\.pin/u);
  assert.match(script, /\/api\/workspace\/action/u);
  assert.match(html, /\.collection-card\[data-collection="ideas"\]/u);
  assert.match(html, /\.collection-card\[data-collection="goals"\]/u);
  assert.match(html, /\.collection-card\[data-collection="resources"\]/u);
});

test('the web release entry requires a signed manifest covering the three desktop previews', async () => {
  const {privateKey, publicKey} = generateKeyPairSync('ed25519', {
    privateKeyEncoding: {type: 'pkcs8', format: 'pem'}, publicKeyEncoding: {type: 'spki', format: 'pem'},
  });
  const asset = {url: 'https://sca-hub.cn/downloads/ming-tea/setup.zip', sha256: 'a'.repeat(64), size: 10};
  const platforms = {'windows-x86_64': asset, 'darwin-aarch64': asset, 'linux-x86_64': asset};
  const manifest = signReleaseManifest({version: '1.2.0', platforms}, privateKey);
  assert.equal((await verifiedDesktopRelease(manifest, publicKey)).assets.length, 3);
  assert.equal(await verifiedDesktopRelease({...manifest, version: '1.2.1'}, publicKey), null);
  assert.equal(await verifiedDesktopRelease(manifest, ''), null);
  const incomplete = signReleaseManifest({version: '1.2.0', platforms: {'windows-x86_64': asset}}, privateKey);
  assert.equal(await verifiedDesktopRelease(incomplete, publicKey), null);
});
