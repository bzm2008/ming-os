import assert from 'node:assert/strict';
import { mkdtemp, mkdir, readFile, rm, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import test from 'node:test';
import { LibraryFiles } from '../apps/ming-agent/lib/library-files.mjs';

test('library presets expose the same file through directory and media views', async t => {
  const root = await mkdtemp(join(tmpdir(), 'ming-library-'));
  t.after(() => rm(root, { recursive: true, force: true }));
  const library = await new LibraryFiles({ root }).initialize();
  await writeFile(join(root, 'artifacts', 'cover.png'), 'image');
  await writeFile(join(root, 'your_files', 'notes.txt'), 'notes');
  const artifacts = await library.list({ section: 'artifacts' });
  const media = await library.list({ section: 'media' });
  const recent = await library.list({ section: 'recent' });
  assert.equal(artifacts.entries[0].path, 'artifacts/cover.png');
  assert.equal(media.entries[0].path, artifacts.entries[0].path);
  assert.equal(recent.total, 2);
  assert.equal((await library.list({ section: 'search', query: 'ARTIFACTS COVER' })).entries[0].name, 'cover.png');
});

test('library separates image and video assets while keeping a combined media view', async t => {
  const root = await mkdtemp(join(tmpdir(), 'ming-library-'));
  t.after(() => rm(root, { recursive: true, force: true }));
  const library = await new LibraryFiles({ root }).initialize();
  await writeFile(join(root, 'artifacts', 'cover.png'), 'image');
  await writeFile(join(root, 'artifacts', 'demo.mp4'), 'video');
  await writeFile(join(root, 'artifacts', 'notes.txt'), 'document');
  assert.deepEqual((await library.list({ section: 'images' })).entries.map(item => item.name), ['cover.png']);
  assert.deepEqual((await library.list({ section: 'videos' })).entries.map(item => item.name), ['demo.mp4']);
  assert.equal((await library.list({ section: 'media' })).total, 2);
});

test('library rename and delete stay inside the selected directory and reject collisions', async t => {
  const root = await mkdtemp(join(tmpdir(), 'ming-library-'));
  t.after(() => rm(root, { recursive: true, force: true }));
  const library = await new LibraryFiles({ root }).initialize();
  await writeFile(join(root, 'your_files', 'first.txt'), 'first');
  await writeFile(join(root, 'your_files', 'taken.txt'), 'taken');
  await assert.rejects(library.rename({ path: 'your_files/first.txt', name: 'taken.txt' }), /同名/);
  const renamed = await library.rename({ path: 'your_files/first.txt', name: 'renamed.txt' });
  assert.equal(await readFile(join(root, renamed.path), 'utf8'), 'first');
  await library.remove({ path: renamed.path });
  await assert.rejects(library.open({ path: 'your_files/renamed.txt' }));
  await assert.rejects(library.open({ path: '../outside.txt' }), /超出/);
});

test('library import copies files to Documents without overwriting an existing file', async t => {
  const root = await mkdtemp(join(tmpdir(), 'ming-library-'));
  const sourceDir = await mkdtemp(join(tmpdir(), 'ming-library-source-'));
  t.after(async () => { await rm(root, { recursive: true, force: true }); await rm(sourceDir, { recursive: true, force: true }); });
  const library = await new LibraryFiles({ root }).initialize();
  const source = join(sourceDir, 'notes.txt');
  await writeFile(source, 'imported');
  const result = await library.importFile({ sourcePath: source });
  assert.equal(await readFile(join(root, result.path), 'utf8'), 'imported');
  await assert.rejects(library.importFile({ sourcePath: source }), /同名/);
});

test('library batch import reports each success and conflict independently', async t => {
  const root = await mkdtemp(join(tmpdir(), 'ming-library-'));
  const sourceDir = await mkdtemp(join(tmpdir(), 'ming-library-source-'));
  t.after(async () => { await rm(root, { recursive: true, force: true }); await rm(sourceDir, { recursive: true, force: true }); });
  const library = await new LibraryFiles({ root }).initialize();
  await writeFile(join(root, 'your_files', 'taken.txt'), 'keep');
  const first = join(sourceDir, 'first.txt');
  const taken = join(sourceDir, 'taken.txt');
  await writeFile(first, 'first');
  await writeFile(taken, 'replace me');

  const result = await library.importFiles({ sourcePaths: [first, taken, join(sourceDir, 'missing.txt')] });

  assert.equal(result.imported, 1);
  assert.equal(result.failed, 2);
  assert.deepEqual(result.files.map(file => file.status), ['imported', 'failed', 'failed']);
  assert.equal(await readFile(join(root, 'your_files', 'taken.txt'), 'utf8'), 'keep');
  assert.equal(await readFile(join(root, 'your_files', 'first.txt'), 'utf8'), 'first');
});

test('library skips symlink entries while traversing user folders', async t => {
  const root = await mkdtemp(join(tmpdir(), 'ming-library-'));
  t.after(() => rm(root, { recursive: true, force: true }));
  const library = await new LibraryFiles({ root }).initialize();
  const outside = join(root, 'outside.txt');
  await writeFile(outside, 'secret');
  await mkdir(join(root, 'your_files', 'nested'));
  await writeFile(join(root, 'your_files', 'nested', 'visible.txt'), 'ok');
  const { symlink } = await import('node:fs/promises');
  await symlink(outside, join(root, 'your_files', 'linked.txt'));
  assert.deepEqual((await library.list({ section: 'your_files' })).entries.map(item => item.name), ['visible.txt']);
});
