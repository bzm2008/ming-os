import assert from 'node:assert/strict';
import { execFile, spawn } from 'node:child_process';
import { mkdir, mkdtemp, readFile, rm, symlink, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { test } from 'node:test';
import { promisify } from 'node:util';
import * as apps from '../apps/ming-agent/lib/apps.mjs';
import * as launch from '../apps/ming-agent/app-editor/launch.mjs';

test('editor launch waits for the requested app to become ready', async () => {
  const child = spawn(process.execPath, ['-e', `setTimeout(() => {
    require('node:fs').writeSync(3, JSON.stringify({ appId: 'ledger', ready: true }) + '\\n');
  }, 100);`], { stdio: ['ignore', 'ignore', 'ignore', 'pipe'] });
  let ready = false;
  const opening = launch.waitForEditor(child, 'ledger', undefined, 2000).then(() => { ready = true; });
  await new Promise((resolve, reject) => { child.once('spawn', resolve); child.once('error', reject); });
  assert.equal(ready, false);
  await opening;
  assert.equal(ready, true);
});

test('abort closes a startup still waiting for readiness', async () => {
  const child = spawn(process.execPath, ['-e', 'setInterval(() => {}, 1000)'], { stdio: ['ignore', 'ignore', 'ignore', 'pipe'] });
  const controller = new AbortController();
  const opening = launch.waitForEditor(child, 'ledger', controller.signal, 2000);
  controller.abort(new Error('Editor open canceled'));
  await assert.rejects(opening, /Editor open canceled/);
  assert.equal(child.killed, true);
});

test('editor launch reports startup errors, early exits, wrong app and timeout', async () => {
  const children = [
    [`require('node:fs').writeSync(3, '{"appId":"ledger","error":"missing assets"}\\n')`, /missing assets/, 2000],
    ['process.exit(7)', /exited before.*7/i, 2000],
    [`require('node:fs').writeSync(3, '{"appId":"other","ready":true}\\n')`, /invalid.*readiness/i, 2000],
    ['setInterval(() => {}, 1000)', /timed out/i, 50],
  ];
  for (const [script, error, timeout] of children) {
    const child = spawn(process.execPath, ['-e', script], { stdio: ['ignore', 'ignore', 'ignore', 'pipe'] });
    await assert.rejects(launch.waitForEditor(child, 'ledger', undefined, timeout), error);
  }
});

test('preview data is isolated by app and supports bounded atomic updates', async (t) => {
  const directory = await mkdtemp(join(tmpdir(), 'ming-editor-test-'));
  const previous = process.env.MING_AGENT_STATE_DIR;
  process.env.MING_AGENT_STATE_DIR = directory;
  t.after(async () => {
    if (previous === undefined) delete process.env.MING_AGENT_STATE_DIR;
    else process.env.MING_AGENT_STATE_DIR = previous;
    await rm(directory, { recursive: true, force: true });
  });
  const { app_id: ledger } = apps.createApp('ledger', 'basic');
  const { app_id: separate } = apps.createApp('separate', 'basic');
  const saved = '[{"cents":1275}]';
  const source = apps.readApp(ledger);
  assert.equal(apps.readAppData(ledger), null);
  assert.equal(apps.writeAppData(ledger, saved), true);
  assert.equal(apps.readAppData(ledger), saved);
  assert.equal(apps.readAppData(separate), null);
  assert.deepEqual(apps.readApp(ledger), source);
  assert.throws(() => apps.writeAppData(ledger, '"' + 'é'.repeat(32768) + '"'), /64 KiB/);
  assert.throws(() => apps.writeAppData(ledger, 'invalid JSON'), /JSON/);
  assert.equal(apps.readAppData(ledger), saved);
  const outside = join(directory, 'outside');
  await writeFile(outside, '"private"');
  await symlink(outside, join(directory, 'apps', separate, 'preview-data.json'));
  assert.throws(() => apps.readAppData(separate));
  assert.equal(apps.writeAppData(separate, '[]'), true);
  assert.equal(await readFile(outside, 'utf8'), '"private"');
  assert.equal(apps.readAppData(separate), '[]');
  apps.deleteApp(ledger);
  assert.throws(() => apps.writeAppData(ledger, '[]'));
});

test('actual Node and Electron main launch the shared editor', { skip: process.env.MING_EDITOR_LIVE_TEST !== '1' }, async (t) => {
  const directory = await mkdtemp(join(tmpdir(), 'ming-editor-live-'));
  t.after(() => rm(directory, { recursive: true, force: true }));
  const state = join(directory, 'state');
  await mkdir(state, { mode: 0o700 });
  const main = join(directory, 'main.cjs');
  await writeFile(main, `
    const assert = require('node:assert/strict');
    const { syncBuiltinESMExports } = require('node:module');
    // Exercise the launch on machines where macOS reports under 600 MiB of free pages.
    require('node:os').freemem = () => 1024 ** 3;
    const childProcess = require('node:child_process');
    const spawn = childProcess.spawn;
    let editor;
    childProcess.spawn = (...args) => (editor = spawn(...args));
    syncBuiltinESMExports();
    const electron = process.versions.electron && require('electron');
    async function check() {
      process.env.MING_AGENT_STATE_DIR = 'state';
      const { createApp, openAppEditor } = await import(${JSON.stringify(new URL('../apps/ming-agent/lib/apps.mjs', import.meta.url).href)});
      const { resolveEditorElectron } = await import(${JSON.stringify(new URL('../apps/ming-agent/app-editor/launch.mjs', import.meta.url).href)});
      assert.equal(resolveEditorElectron(), process.env.MING_TEST_ELECTRON);
      if (electron) assert.equal(typeof electron, 'object');
      const { app_id } = createApp(electron ? 'electron-parent' : 'node-parent', 'basic');
      try {
        assert.deepEqual(await openAppEditor(app_id), { app_id, editor_started: true });
        assert.equal(editor.exitCode, null);
      } finally {
        if (editor?.exitCode === null) {
          const exited = new Promise((resolve) => editor.once('exit', resolve));
          editor.ref();
          editor.kill();
          await exited;
        }
      }
    }
    check().then(() => {
      if (electron) electron.app.exit(0);
    }, (error) => {
      console.error(error);
      if (electron) electron.app.exit(1);
      else process.exitCode = 1;
    });
  `);
  const binary = launch.resolveEditorElectron();
  for (const executable of [process.execPath, binary]) {
    const env = { ...process.env, MING_TEST_ELECTRON: binary };
    delete env.ELECTRON_RUN_AS_NODE;
    await promisify(execFile)(executable, [main], { cwd: directory, env, timeout: 25_000 });
  }
  const missingId = 'missing-00000000-0000-0000-0000-000000000000';
  const env = { ...process.env, MING_AGENT_STATE_DIR: state };
  delete env.ELECTRON_RUN_AS_NODE;
  const child = spawn(binary, [launch.editorDirectory, launch.managedLaunchFlag, missingId], {
    env, stdio: ['ignore', 'ignore', 'ignore', 'pipe'],
  });
  await assert.rejects(launch.waitForEditor(child, missingId), /ENOENT.*index\.html/);
});
