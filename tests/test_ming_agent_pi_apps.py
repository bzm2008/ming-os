import subprocess

import pytest

from test_ming_agent_pi_config import ROOT, node


def test_mini_app_storage_preview_and_protocol(tmp_path):
    node("""
        import assert from 'node:assert/strict';
        import { createApp, readApp, editApp } from './lib/apps.mjs';
        import { appHeaders, shellPage } from './app-editor/preview-security.mjs';
        import { hostReply } from './app-editor/preview-protocol.mjs';
        import { unlinkSync, symlinkSync, writeFileSync } from 'node:fs';
        import { join } from 'node:path';
        process.env.MING_AGENT_STATE_DIR = process.argv[1];
        assert.throws(() => createApp('../private', 'basic'), /lowercase/);
        const { app_id: id } = createApp('hello-world', 'basic');
        const { code, revision } = readApp(id);
        assert.match(code, /<h1>hello-world<\\/h1>/);
        assert.match(code, /<style>/);
        assert.match(code, /<script>/);
        const saved = editApp(id, '<b>updated</b>', revision);
        assert.equal(readApp(id).revision, saved.revision);
        assert.throws(() => editApp(id, 'overwrite', revision), /changed/);
        assert.throws(() => editApp(id, 'x'.repeat(256 * 1024 + 1)), /256 KiB/);
        assert.throws(() => readApp('../private'), /Invalid app ID/);
        const index = join(process.argv[1], 'apps', id, 'index.html');
        const other = join(process.argv[1], 'unrelated.txt');
        writeFileSync(other, 'unrelated');
        unlinkSync(index);
        symlinkSync(other, index);
        assert.throws(() => readApp(id));
        assert.throws(() => editApp(id, 'should not overwrite'));
        assert.match(shellPage('test'), /sandbox="allow-scripts"/);
        assert.doesNotMatch(shellPage('test'), /allow-same-origin|allow-popups|allow-forms/);
        assert.match(appHeaders['Content-Security-Policy'], /default-src 'none'/);
        assert.equal(hostReply({version: 2, id: 'abc', method: 'host.info'}), null);
        assert.deepEqual(hostReply({version: 1, id: 'abc', method: 'host.info'}).result,
          {mode: 'preview', apiVersion: 1});
        assert.equal(hostReply({version: 1, id: 'abc', method: 'fs.read'}).error, 'Unsupported method');
    """, tmp_path)


@pytest.mark.skipif(not (ROOT / "app-editor/node_modules/.bin/esbuild").exists(), reason="Editor dependencies not installed")
def test_editor_build():
    subprocess.run(["npm", "run", "build"], cwd=ROOT / "app-editor", check=True, timeout=60)
    assert (ROOT / "app-editor/dist/editor-ui.js").is_file()
    assert (ROOT / "app-editor/dist/editor.worker.js").is_file()
