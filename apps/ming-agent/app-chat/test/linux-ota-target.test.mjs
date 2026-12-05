import assert from 'node:assert/strict';
import test from 'node:test';
import { assertMingOsTarget } from '../../bin/verify-linux-ota.mjs';

test('installed-target OTA verifier accepts only x64 Ming OS', () => {
  assert.equal(assertMingOsTarget({platform: 'linux', arch: 'x64', osRelease: 'NAME="Ming OS"\nID=ming-os\n'}), true);
  assert.throws(() => assertMingOsTarget({platform: 'linux', arch: 'x64', osRelease: 'ID=ubuntu\n'}), /Ming OS/u);
  assert.throws(() => assertMingOsTarget({platform: 'linux', arch: 'arm64', osRelease: 'ID=ming-os\n'}), /amd64/u);
  assert.throws(() => assertMingOsTarget({platform: 'darwin', arch: 'arm64', osRelease: 'ID=ming-os\n'}), /Linux/u);
});
