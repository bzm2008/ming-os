import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import test from 'node:test';
import { desktopRouting, hostLabel, normalizeHosts } from '../workspace-view.mjs';

const self = 'desk-self';
const hosts = [
  {id: self, kind: 'desktop', online: true, lastSeenAt: '2026-11-28T00:00:00.000Z'},
  {id: 'official-a', kind: 'official-vps', online: true, lastSeenAt: '2026-11-28T00:00:00.000Z'},
];

test('desktop main sends locally only when this machine is the default host', () => {
  const local = desktopRouting({status: 'ok', selfHostId: self, defaultHostId: self, hosts});
  assert.equal(local.canSend, true);
  assert.equal(local.state, 'local');
  assert.match(local.text, /本机/u);
  const remote = desktopRouting({status: 'ok', selfHostId: self, defaultHostId: 'official-a', hosts});
  assert.equal(remote.canSend, false);
  assert.match(remote.text, /官方 VPS/u);
  assert.equal(desktopRouting({status: 'ok', selfHostId: self, defaultHostId: null, hosts: []}).canSend, true);
});

test('offline, legacy and signed-out states degrade without claiming online or misrouting', () => {
  const cachedRemote = desktopRouting({status: 'offline', selfHostId: self, defaultHostId: 'official-a', hosts});
  assert.equal(cachedRemote.canSend, false);
  const offline = desktopRouting({status: 'offline', selfHostId: self, defaultHostId: null, hosts: []});
  assert.equal(offline.canSend, true);
  assert.doesNotMatch(offline.text, /在线/u);
  assert.equal(desktopRouting({status: 'unsupported', selfHostId: self}).canSend, true);
  assert.equal(desktopRouting({status: 'signed_out', selfHostId: self}).canSend, true);
  assert.equal(desktopRouting({status: 'connecting', selfHostId: self}).canSend, false);
  assert.equal(desktopRouting({}).canSend, false);
});

test('host payload normalization and labels match the Worker schema', () => {
  const value = normalizeHosts({defaultHostId: 'official-a', hosts: [...hosts, {id: 'bad id'}]});
  assert.equal(value.hosts.length, 2);
  assert.equal(hostLabel(value.hosts[0], self), '本机');
  assert.equal(hostLabel(value.hosts[1], self), '官方 VPS');
  assert.equal(hostLabel({id: 'abcdef123', kind: 'desktop'}, self), '桌面 abcdef');
});

test('renderer wiring: ids exist, preload exposes hosts bridge, select-host uses im:connect', async () => {
  const read = name => readFile(new URL('../' + name, import.meta.url), 'utf8');
  const [script, html, preload, main, css] = await Promise.all(['app.js', 'index.html', 'preload.cjs', 'main.mjs', 'styles.css'].map(read));
  const ids = new Set([...html.matchAll(/\bid="([^"]+)"/gu)].map(match => match[1]));
  const used = [...new Set([...script.matchAll(/byId\('([^']+)'\)/gu)].map(match => match[1]))];
  const dynamic = new Set(['model-picker', 'page-notice']);
  assert.deepEqual(used.filter(id => !ids.has(id) && !dynamic.has(id)), []);
  assert.match(preload, /hosts: \(\) => ipcRenderer\.invoke\('ming-chat:hosts'\)/u);
  assert.match(preload, /ming-chat:relay-status/u);
  // selectHost must be exposed and route to the select-host channel
  assert.match(preload, /selectHost.*invoke.*'ming-chat:select-host'/su);
  // main must handle both read (hosts) and write (select-host) channels
  assert.match(main, /handle\('hosts'/u);
  assert.match(main, /handle\('select-host'/u);
  // The PUT must use the im:connect session, not the relay session
  assert.match(main, /role.*'connect'/u);
  assert.match(css, /prefers-reduced-motion: reduce/u);
  assert.doesNotMatch(css, /prefers-color-scheme: dark/u);
});
