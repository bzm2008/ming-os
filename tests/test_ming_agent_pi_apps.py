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
        const request = {version: 2, id: 'abc', method: 'host.info'};
        assert.equal(hostReply(request), null);
        assert.equal(hostReply(request, 'expected'), null);
        assert.equal(hostReply({...request, version: 1, frameSecret: 'expected'}, 'expected'), null);
        assert.equal(hostReply({...request, method: 'fs.read', frameSecret: 'expected'}, 'expected').error,
          'Unsupported method');
    """, tmp_path)


def test_preview_bridge_requires_secret_and_browser_frame_source():
    node("""
        import assert from 'node:assert/strict';
        const warnings = [], errors = [], replies = [];
        console.warn = (message) => warnings.push(message);
        console.error = (message) => errors.push(message);
        let hostPort, init;
        const frame = new EventTarget();
        const frameWindow = {postMessage(data, target, ports) {
          assert.equal(target, '*');
          assert.equal(ports.length, 1);
          init = data;
        }};
        frame.contentWindow = frameWindow;
        globalThis.window = new EventTarget();
        globalThis.document = {querySelector: (selector) => selector === '#preview' ? frame : {textContent: 'preview'}};
        globalThis.MessageChannel = class {
          constructor() {
            this.port1 = hostPort = {postMessage: (reply) => replies.push(reply), close() {this.closed = true;}};
            this.port2 = {close() {}};
          }
        };
        await import('./app-editor/preview-bridge.mjs?first');
        frame.dispatchEvent(new Event('load'));
        const {frameSecret} = init;
        assert.equal(init.type, 'ming:init');
        assert.equal(init.version, 2);
        assert.match(frameSecret, /^[0-9a-f-]{36}$/);
        const request = {version: 2, id: 'abc', method: 'host.info', frameSecret};
        const send = (data, source = frameWindow, origin = 'null') => {
          const event = new Event('message');
          window.dispatchEvent(Object.assign(event, {data, source, origin}));
        };
        send({...request, frameSecret: undefined});
        send({...request, frameSecret: 'wrong'});
        send(request, {});
        send(request, frameWindow, 'https://unrelated.example');
        send({...request, version: 1});
        hostPort.onmessage(new MessageEvent('message', {data: request}));
        assert.deepEqual(replies, []);
        assert.match(warnings[0], /rejected/);
        for (let index = 0; index < 13; index += 1) send({...request, frameSecret: 'wrong'});
        assert.equal(hostPort.closed, undefined);
        send(request);
        assert.deepEqual(replies, [{type: 'ming:response', version: 2, id: 'abc', frameSecret,
          result: {mode: 'preview', apiVersion: 2}}]);
        assert.equal(hostPort.closed, true);
        send(request);
        assert.equal(replies.length, 1);

        await import('./app-editor/preview-bridge.mjs?second');
        frame.dispatchEvent(new Event('load'));
        assert.notEqual(init.frameSecret, frameSecret);
        send(request);
        frame.dispatchEvent(new Event('load'));
        assert.equal(hostPort.closed, true);
        send({...request, frameSecret: init.frameSecret});
        assert.equal(replies.length, 1);

        frameWindow.postMessage = () => { throw new Error('transfer failed'); };
        await import('./app-editor/preview-bridge.mjs?failed');
        frame.dispatchEvent(new Event('load'));
        assert.equal(hostPort.closed, true);
        assert.match(errors[0], /handoff failed/);
    """)


@pytest.mark.skipif(not (ROOT / "app-editor/node_modules/.bin/esbuild").exists(), reason="Editor dependencies not installed")
def test_editor_build():
    subprocess.run(["npm", "run", "build"], cwd=ROOT / "app-editor", check=True, timeout=60)
    assert (ROOT / "app-editor/dist/editor-ui.js").is_file()
    assert (ROOT / "app-editor/dist/editor.worker.js").is_file()
