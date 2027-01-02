import assert from 'node:assert/strict';
import { chmodSync, mkdtempSync, statSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import http from 'node:http';
import net from 'node:net';
import test from 'node:test';
import { DatabaseSync } from 'node:sqlite';
import { createFeedRuntime, generateFeedEdition } from '../apps/ming-agent/lib/feed-runtime.mjs';

const edition = {title: '家庭收支阅读', units: [
  {title: '了解固定支出', summary: '从每月账单入手。', content: '把每月重复支付的费用记录下来，再比较计划与实际支出。'},
]};

test('feed persists prompt, editions and unit reading/reactions independently of activity records', async () => {
  const directory = mkdtempSync(join(tmpdir(), 'ming-feed-'));
  let runtime = createFeedRuntime({directory, generate: async () => edition});
  runtime.setPrompt({prompt: '家庭记账和消费心理'});
  const generated = await runtime.generate();
  assert.equal(generated.status, 'completed');
  assert.equal(generated.units.length, 1);
  const unitId = generated.units[0].id;
  runtime.markRead({editionId: generated.id, unitId});
  runtime.react({editionId: generated.id, unitId, reaction: 'love'});
  runtime.react({editionId: generated.id, unitId, saved: true});
  await runtime.close();
  assert.equal(statSync(join(directory, 'feed.sqlite3')).mode & 0o777, 0o600);
  runtime = createFeedRuntime({directory, generate: async () => edition});
  const snapshot = runtime.snapshot();
  assert.equal(snapshot.preferences.prompt, '家庭记账和消费心理');
  assert.equal(snapshot.days[0].editions[0].id, generated.id);
  assert.equal(snapshot.editions[0].units[0].origin, 'generated');
  assert.ok(snapshot.editions[0].units[0].readAt);
  assert.equal(snapshot.editions[0].units[0].reaction, 'love');
  assert.equal(snapshot.editions[0].units[0].saved, true);
  assert.throws(() => runtime.react({editionId: generated.id, unitId, reaction: '👍'}), /资讯反应无效/);
  assert.throws(() => runtime.react({editionId: 'missing', unitId, reaction: 'love'}), /找不到/);
  await runtime.close();
});
test('feed keeps Muse card metadata, supports three reactions and records exposure signals', async () => {
  const directory = mkdtempSync(join(tmpdir(), 'ming-feed-'));
  const runtime = createFeedRuntime({directory, generate: async () => ({title: '今日版次', units: [{
    title: '金融新闻', summary: '一条有来源的内容。', content: '正文内容。', kicker: '今日精选',
    bodyMd: '**正文内容。**', whyDidISeeThis: '你最近关注金融。', attachment: {kind: 'hero_image', heroImageUrl: 'https://example.test/a.png'},
    category: '金融', connectorAttribution: '联网搜索', isReflective: true, stats: [{label: '来源', value: 2}],
    origin: 'idea', ideaAction: {ideaId: 'idea-1', state: 'available'},
  }]})});
  runtime.setPrompt({prompt: '金融动态'});
  const generated = await runtime.generate();
  const unit = generated.units[0];
  assert.equal(unit.kicker, '今日精选');
  assert.equal(unit.bodyMd, '**正文内容。**');
  assert.equal(unit.whyDidISeeThis, '你最近关注金融。');
  assert.deepEqual(unit.attachment, {kind: 'hero_image', heroImageUrl: 'https://example.test/a.png'});
  assert.equal(unit.origin, 'idea');
  assert.deepEqual(unit.ideaAction, {ideaId: 'idea-1', state: 'available'});
  assert.deepEqual(unit.stats, [{label: '来源', value: '2'}]);
  runtime.react({editionId: generated.id, unitId: unit.id, reaction: 'like'});
  runtime.react({editionId: generated.id, unitId: unit.id, reaction: 'dislike'});
  runtime.react({editionId: generated.id, unitId: unit.id, reaction: null});
  runtime.recordSeen({views: [{unitId: unit.id, timespentMs: 1800, seenAtMs: 1000}]});
  runtime.recordTap({unitId: unit.id, kind: 'attachment'});
  const snapshot = runtime.snapshot();
  assert.equal(snapshot.editions[0].units[0].reaction, null);
  assert.equal(snapshot.editions[0].units[0].seenAtMs, 1000);
  assert.equal(snapshot.editions[0].units[0].tapCount, 1);
  assert.equal(snapshot.editions[0].units[0].stats[0].value, '2');
  await runtime.close();
});

test('feed migrates existing six-field unit rows without losing their content or saved state', async () => {
  const directory = mkdtempSync(join(tmpdir(), 'ming-feed-'));
  const database = new DatabaseSync(join(directory, 'feed.sqlite3'));
  database.exec(`CREATE TABLE feed_editions (
      id TEXT PRIMARY KEY, title TEXT NOT NULL, prompt TEXT NOT NULL, prompt_id TEXT NOT NULL,
      status TEXT NOT NULL, error TEXT, local_date TEXT NOT NULL, created_at TEXT NOT NULL,
      updated_at TEXT NOT NULL, owner_pid INTEGER NOT NULL
    );
    CREATE TABLE feed_units (
      id TEXT PRIMARY KEY, edition_id TEXT NOT NULL, position INTEGER NOT NULL,
      title TEXT NOT NULL, summary TEXT NOT NULL, content TEXT NOT NULL, read_at TEXT, reaction TEXT,
      saved INTEGER NOT NULL DEFAULT 0, UNIQUE(edition_id,position)
    );
    INSERT INTO feed_editions VALUES('10000000-0000-4000-8000-000000000001','旧版','旧主题','legacy-prompt','completed',NULL,
      '2026-11-28','2026-11-28T00:00:00.000Z','2026-11-28T00:00:00.000Z',1);
    INSERT INTO feed_units VALUES('20000000-0000-4000-8000-000000000002','10000000-0000-4000-8000-000000000001',
      0,'旧卡片','旧摘要','旧正文',NULL,'❤️',1);`);
  database.close();
  chmodSync(join(directory, 'feed.sqlite3'), 0o600);
  const runtime = createFeedRuntime({directory, generate: async () => edition});
  const unit = runtime.getEdition('10000000-0000-4000-8000-000000000001').units[0];
  assert.equal(unit.content, '旧正文');
  assert.equal(unit.bodyMd, '旧正文');
  assert.equal(unit.reaction, 'love');
  assert.equal(unit.saved, true);
  assert.equal(unit.origin, 'generated');
  assert.deepEqual(unit.attachment, {kind: 'none'});
  await runtime.close();
});

test('generation exposes writing state, coalesces concurrent requests and preserves the captured prompt', async () => {
  const directory = mkdtempSync(join(tmpdir(), 'ming-feed-'));
  let finish;
  let calls = 0;
  const runtime = createFeedRuntime({directory, generate: ({prompt}) => {
    calls++;
    assert.equal(prompt, '家庭记账');
    return new Promise(resolve => { finish = resolve; });
  }});
  runtime.setPrompt({prompt: '家庭记账'});
  const first = runtime.startGeneration();
  assert.equal(first.status, 'writing');
  const repeated = runtime.startGeneration();
  assert.equal(repeated.id, first.id);
  runtime.setPrompt({prompt: '摄影基础'});
  const pending = runtime.generate();
  await new Promise(resolve => setImmediate(resolve));
  finish(edition);
  const complete = await pending;
  assert.equal(calls, 1);
  assert.equal(complete.prompt, '家庭记账');
  assert.equal(runtime.preferences().prompt, '摄影基础');
  assert.equal(runtime.list().editions.length, 1);
  await runtime.close();
});

test('failed or invalid generation keeps an observable edition and permits explicit retry', async () => {
  const directory = mkdtempSync(join(tmpdir(), 'ming-feed-'));
  let malformed = true;
  const runtime = createFeedRuntime({directory, generate: async () => malformed ? {kind: 'tool', status: 'completed'} : edition});
  await assert.rejects(runtime.generate(), /主题/);
  runtime.setPrompt({prompt: '阅读主题'});
  await assert.rejects(runtime.generate(), /版次/);
  assert.equal(runtime.list().editions[0].status, 'failed');
  assert.ok(runtime.list().editions[0].error);
  malformed = false;
  assert.equal((await runtime.generate()).status, 'completed');
  assert.equal(runtime.list().editions.length, 2);
  await runtime.close();
});

test('edition pagination preserves every edition generated at the same instant', async () => {
  const directory = mkdtempSync(join(tmpdir(), 'ming-feed-'));
  const runtime = createFeedRuntime({directory, clock: () => 1_800_000_000_000, generate: async () => edition});
  runtime.setPrompt({prompt: '阅读主题'});
  const first = await runtime.generate();
  const second = await runtime.generate();
  const page = runtime.list({limit: 1});
  assert.equal(page.editions[0].id, second.id);
  assert.equal(page.hasMore, true);
  const rest = runtime.list({limit: 1, before: page.nextBefore});
  assert.equal(rest.editions.length, 1);
  assert.equal(rest.editions[0].id, first.id);
  await runtime.close();
});

test('SCA generator sends the persistent topic through the broker and decodes split Chinese bytes', async t => {
  const requests = [];
  const server = http.createServer(async (req, res) => {
    const chunks = [];
    for await (const chunk of req) chunks.push(chunk);
    requests.push({path: req.url, body: JSON.parse(Buffer.concat(chunks).toString('utf8'))});
    const response = req.url === '/search' ? {topic: 'news', depth: 'advanced', answer: 'News summary', results: [
      {title: 'AI report', url: 'https://news.example.test/ai', content: 'News text.', published: '2026-12-04T08:00:00Z'},
    ]} : {choices: [{message: {content: JSON.stringify(edition)}}]};
    const body = Buffer.from(JSON.stringify(response));
    res.writeHead(200, {'content-type': 'application/json'});
    for (let offset = 0; offset < body.length; offset += 7) res.write(body.subarray(offset, offset + 7));
    res.end();
  });
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  t.after(() => new Promise(resolve => server.close(resolve)));
  const connect = () => new Promise((resolve, reject) => {
    const socket = net.createConnection({host: '127.0.0.1', port: server.address().port});
    socket.once('connect', () => resolve(socket));
    socket.once('error', reject);
  });
  const result = await generateFeedEdition({prompt: '家庭记账', recentTitles: ['上期内容']}, {connect});
  assert.equal(requests.length, 2);
  assert.deepEqual(requests.map(({path}) => path), ['/search', '/v1/chat/completions']);
  assert.equal(requests[0].body.query, '家庭记账 最新新闻');
  assert.equal(requests[1].body.model, 'auto');
  assert.equal(requests[1].body.stream, false);
  assert.deepEqual(JSON.parse(requests[1].body.messages[1].content), {coveragePrompt: '家庭记账',
    recentEditionTitles: ['上期内容'], research: {answer: 'News summary', results: [{title: 'AI report',
      url: 'https://news.example.test/ai', publishedAt: '2026-12-04T08:00:00Z', content: 'News text.'}]}});
  assert.deepEqual(result.units[0].sources, [{title: 'AI report', url: 'https://news.example.test/ai',
    publishedAt: '2026-12-04T08:00:00Z'}]);
  assert.match(requests[1].body.messages[0].content, /不要捏造来源/);
});

test('current-news feed prompts search first and pass source URLs and dates into generation context', async t => {
  const requests = [];
  const search = {answer: 'Recent AI reporting summary.', topic: 'news', depth: 'advanced', results: [
    {title: 'Fixture AI report', url: 'https://news.example.test/ai', content: 'A reported development.',
      published: '2026-11-28T08:00:00Z', score: 0.92},
  ]};
  const server = http.createServer(async (req, res) => {
    const chunks = [];
    for await (const chunk of req) chunks.push(chunk);
    const body = JSON.parse(Buffer.concat(chunks).toString('utf8'));
    requests.push({path: req.url, body});
  const generated = structuredClone(edition);
  generated.units[0].sources = [
    {title: 'Fixture AI report', url: 'https://news.example.test/ai', publishedAt: '2026-11-28T08:00:00Z'},
    {title: '伪造来源', url: 'https://fake.example.test/story'},
  ];
  const response = req.url === '/search' ? search : {choices: [{message: {content: JSON.stringify(generated)}}]};
    res.writeHead(200, {'content-type': 'application/json'});
    res.end(JSON.stringify(response));
  });
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  t.after(() => new Promise(resolve => server.close(resolve)));
  const connect = () => new Promise((resolve, reject) => {
    const socket = net.createConnection({host: '127.0.0.1', port: server.address().port});
    socket.once('connect', () => resolve(socket));
    socket.once('error', reject);
  });
  const result = await generateFeedEdition({prompt: '最新 AI 新闻', recentTitles: ['上期内容']}, {connect});
  assert.deepEqual(result.units[0].sources, [{title: 'Fixture AI report', url: 'https://news.example.test/ai',
    publishedAt: '2026-11-28T08:00:00Z'}]);
  assert.deepEqual(requests.map(({path}) => path), ['/search', '/v1/chat/completions']);
  assert.deepEqual(requests[0].body, {query: '最新 AI 新闻 最新新闻', topic: 'news', depth: 'advanced'});
  assert.deepEqual(JSON.parse(requests[1].body.messages[1].content), {
    coveragePrompt: '最新 AI 新闻', recentEditionTitles: ['上期内容'],
    research: {answer: 'Recent AI reporting summary.', results: [
      {title: 'Fixture AI report', url: 'https://news.example.test/ai', publishedAt: '2026-11-28T08:00:00Z',
        content: 'A reported development.'},
    ]},
  });
  assert.match(requests[1].body.messages[0].content, /来源 URL 和发布时间/);
});

test('daily feed checks up and creates one news edition for a missed local day', async () => {
  const directory = mkdtempSync(join(tmpdir(), 'ming-feed-'));
  let now = Date.parse('2026-12-05T09:00:00+08:00');
  let generated = 0;
  const runtime = createFeedRuntime({directory, clock: () => now, scheduleDaily: false,
    generate: async () => { generated++; return edition; }});
  runtime.setPrompt({prompt: '关注 AI、金融和消费趋势'});
  const first = await runtime.checkDaily();
  assert.equal(first.status, 'completed');
  assert.equal(generated, 1);
  assert.equal(await runtime.checkDaily(), null);
  assert.equal(generated, 1);
  now += 86_400_000;
  const nextDay = await runtime.checkDaily();
  assert.equal(nextDay.status, 'completed');
  assert.equal(generated, 2);
  await runtime.close();
});
