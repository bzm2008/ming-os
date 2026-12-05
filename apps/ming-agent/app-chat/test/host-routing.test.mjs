import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import test from 'node:test';
import { defaultModelId, desktopRouting, hostLabel, normalizeHosts } from '../workspace-view.mjs';

const self = 'desk-self';
const hosts = [
  {id: self, kind: 'desktop', online: true, lastSeenAt: '2026-11-28T00:00:00.000Z'},
  {id: 'official-a', kind: 'official-vps', online: true, lastSeenAt: '2026-11-28T00:00:00.000Z'},
];

test('desktop always runs Pi locally regardless of the account default host', () => {
  for (const defaultHostId of [self, 'official-a', 'desk-other', null]) {
    for (const status of ['ok', 'offline', 'unsupported', 'signed_out', 'connecting']) {
      const route = desktopRouting({status, selfHostId: self, defaultHostId, hosts});
      assert.equal(route.state, 'local');
      assert.equal(route.canSend, true);
      assert.match(route.text, /^本机运行 Pi/u);
      assert.doesNotMatch(route.text, /官方 VPS|暂停|停止发送/u);
    }
  }
  assert.equal(desktopRouting({}).canSend, true);
  assert.match(desktopRouting({status: 'ok', selfHostId: self, hosts}).text, /已接入云端/u);
  assert.doesNotMatch(desktopRouting({status: 'offline', selfHostId: self, hosts}).text, /在线/u);
  assert.match(desktopRouting({status: 'signed_out'}).text, /未登录/u);
});

test('free plans default to the free model; paid plans keep auto and explicit choices', () => {
  const freeCatalog = [{id: 'free', name: 'Free'}];
  assert.equal(defaultModelId(freeCatalog, 'auto', 'free'), 'free');
  assert.equal(defaultModelId([{id: 'auto', name: 'Auto'}, ...freeCatalog], 'auto', 'free'), 'free');
  assert.equal(defaultModelId(freeCatalog, 'gone-model', ''), 'free');
  const paid = [{id: 'auto', name: 'Auto'}, {id: 'pro-a', name: 'Pro A'}, {id: 'old', name: 'Old', available: false}];
  assert.equal(defaultModelId(paid, 'auto', 'pro'), 'auto');
  assert.equal(defaultModelId(paid, 'pro-a', 'pro'), 'pro-a');
  assert.equal(defaultModelId(paid, 'old', 'pro'), 'auto');
  assert.equal(defaultModelId([{id: 'auto', name: 'Auto'}], 'auto', 'free'), 'auto');
  assert.equal(defaultModelId([], 'auto', ''), 'auto');
});

test('host payload normalization and labels match the Worker schema', () => {
  const value = normalizeHosts({defaultHostId: 'official-a', hosts: [...hosts, {id: 'bad id'}]});
  assert.equal(value.hosts.length, 2);
  assert.equal(hostLabel(value.hosts[0], self), '本机');
  assert.equal(hostLabel(value.hosts[1], self), '官方 VPS');
  assert.equal(hostLabel({id: 'abcdef123', kind: 'desktop'}, self), '桌面 abcdef');
});

test('renderer wiring: ids exist, desktop never switches hosts or opens remote main', async () => {
  const read = name => readFile(new URL('../' + name, import.meta.url), 'utf8');
  const [script, html, preload, css] = await Promise.all(['app.js', 'index.html', 'preload.cjs', 'styles.css'].map(read));
  const ids = new Set([...html.matchAll(/\bid="([^"]+)"/gu)].map(match => match[1]));
  const used = [...new Set([...script.matchAll(/byId\('([^']+)'\)/gu)].map(match => match[1]))];
  const dynamic = new Set(['model-picker', 'page-notice']);
  assert.deepEqual(used.filter(id => !ids.has(id) && !dynamic.has(id)), []);
  assert.match(preload, /hosts: \(\) => ipcRenderer\.invoke\('ming-chat:hosts'\)/u);
  assert.match(preload, /ming-chat:relay-status/u);
  assert.match(html, /id="report-problem-button"/u);
  assert.match(html, /id="report-form"/u);
  assert.match(script, /api\.reportProblem\(\{description\}\)/u);
  assert.match(preload, /reportProblem: payload => ipcRenderer\.invoke\('ming-chat:report-problem', payload\)/u);
  // The desktop renderer must not change the account default host or route the main chat remotely.
  assert.doesNotMatch(script, /selectHost|remoteMain|设为默认/u);
  assert.match(css, /prefers-reduced-motion: reduce/u);
  assert.doesNotMatch(css, /prefers-color-scheme: dark/u);
});
