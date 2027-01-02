import test from 'node:test';
import assert from 'node:assert/strict';
import { chmod, mkdtemp, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { FeedStore, validateGeneratedEdition } from '../../lib/feed-store.mjs';

const source = {title: '来源报道', url: 'https://news.example/article', publishedAt: '2026-12-05T08:30:00Z'};

test('feed unit source metadata is validated and preserved in the edition snapshot', async t => {
  const generated = validateGeneratedEdition({title: '今日资讯', units: [{
    title: '新进展', summary: '一条近期新闻', content: '新闻内容', sources: [source],
  }]});
  assert.deepEqual(generated.units[0].sources, [source]);

  const directory = await mkdtemp(join(tmpdir(), 'ming-feed-'));
  await chmod(directory, 0o700);
  t.after(async () => rm(directory, {recursive: true, force: true}));
  const store = new FeedStore({directory, clock: () => Date.parse('2026-12-05T09:00:00Z')});
  t.after(() => store.close());
  store.setPrompt({prompt: '关注科技新闻'});
  const edition = store.startEdition().edition;
  const saved = store.complete(edition.id, {title: '今日资讯', units: [{
    title: '新进展', summary: '一条近期新闻', content: '新闻内容', sources: [source],
  }]});
  assert.deepEqual(saved.units[0].sources, [source]);
});

test('feed unit sources reject insecure or malformed URLs', () => {
  assert.throws(() => validateGeneratedEdition({title: '今日资讯', units: [{
    title: '新进展', summary: '摘要', content: '正文',
    sources: [{...source, url: 'http://news.example/article'}],
  }]}), /来源/);
});
