import assert from 'node:assert/strict';
import { mkdtempSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import test from 'node:test';
import { isPrivateDirectory, isPrivateFile } from '../../lib/private-path.mjs';
import { stateDirectory } from '../../lib/state.mjs';

test('Windows state stays inside the current user Local AppData directory', t => {
  const root = mkdtempSync(join(tmpdir(), 'ming-local-appdata-'));
  t.after(() => rmSync(root, {recursive: true, force: true}));
  const env = {LOCALAPPDATA: root};
  const state = stateDirectory({platform: 'win32', env});
  assert.equal(state, join(root, 'ming-agent'));
  assert.equal(isPrivateDirectory({isDirectory: () => true}, 'win32'), true);
  assert.equal(isPrivateFile({isFile: () => true, nlink: 1}, {platform: 'win32', singleLink: true}), true);
  assert.throws(() => stateDirectory({platform: 'win32', env: {
    LOCALAPPDATA: root, MING_AGENT_STATE_DIR: join(root, '..', 'shared'),
  }}), /Local AppData/u);
});

test('POSIX private-path checks retain owner, mode and link validation', () => {
  const owner = process.getuid();
  assert.equal(isPrivateDirectory({isDirectory: () => true, uid: owner, mode: 0o40700}, 'linux'), true);
  assert.equal(isPrivateDirectory({isDirectory: () => true, uid: owner, mode: 0o40755}, 'linux'), false);
  assert.equal(isPrivateFile({isFile: () => true, uid: owner, mode: 0o100600, nlink: 1},
    {platform: 'linux', singleLink: true}), true);
  assert.equal(isPrivateFile({isFile: () => true, uid: owner, mode: 0o100600, nlink: 2},
    {platform: 'linux', singleLink: true}), false);
});
