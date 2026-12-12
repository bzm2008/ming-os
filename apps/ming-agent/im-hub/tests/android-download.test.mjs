import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';
import test from 'node:test';
import {androidDownload} from '../src/android-download.mjs';

const artifactUrl = 'https://sca-hub.cn/downloads/ming-tea/Ming-Tea-android-arm64-26.4.4-preview.apk?v=26.4.4-preview';

test('serves the current SCA Android release through the Hub download URL', async () => {
  const requests = [];
  const fetchImpl = async (input, init) => {
    requests.push({url: String(input), init});
    if (requests.length === 1) {
      return new Response(null, {status: 302, headers: {location: artifactUrl}});
    }
    return new Response('apk bytes', {status: 200, headers: {
      'content-type': 'application/octet-stream', 'content-length': '9',
    }});
  };

  const response = await androidDownload(new Request('https://hub.test/downloads/ming-assistant.apk'), fetchImpl);

  assert.equal(response.status, 200);
  assert.equal(response.headers.get('content-type'), 'application/octet-stream');
  assert.equal(response.headers.get('content-disposition'), 'attachment; filename="Ming-Tea-android-arm64-26.4.4-preview.apk"');
  assert.equal(await response.text(), 'apk bytes');
  assert.equal(requests.length, 2);
  assert.match(requests[0].url, /^https:\/\/sca-hub\.cn\/api\/ming-tea\/download\/latest\?platform=android&arch=arm64$/u);
  assert.equal(requests[1].url, artifactUrl);
  assert.equal(requests[1].init.redirect, 'manual');
});

test('rejects a release redirect outside the trusted Android artifact path', async () => {
  let calls = 0;
  const response = await androidDownload(new Request('https://hub.test/downloads/ming-assistant.apk'), async () => {
    calls++;
    return new Response(null, {status: 302, headers: {location: 'https://attacker.test/file.apk'}});
  });

  assert.equal(response.status, 502);
  assert.equal(calls, 1);
});

test('supports HEAD without reading the APK body', async () => {
  const methods = [];
  const response = await androidDownload(new Request('https://hub.test/downloads/ming-assistant.apk', {method: 'HEAD'}), async (_input, init) => {
    methods.push(init.method);
    if (methods.length === 1) return new Response(null, {status: 302, headers: {location: artifactUrl}});
    return new Response(null, {status: 200, headers: {'content-type': 'application/octet-stream', 'content-length': '9'}});
  });

  assert.equal(response.status, 200);
  assert.deepEqual(methods, ['HEAD', 'HEAD']);
  assert.equal(await response.text(), '');
});

test('the Hub service worker does not cache release downloads', async () => {
  const worker = await readFile(new URL('../public/sw.js', import.meta.url), 'utf8');
  assert.match(worker, /const CACHE = 'ming-im-hub-v\d+'/u);
  assert.match(worker, /url\.pathname\.startsWith\('\/downloads\/'\)/u);
  assert.match(worker, /url\.pathname\.startsWith\('\/api\/'\)/u);
});
