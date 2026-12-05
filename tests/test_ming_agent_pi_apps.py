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


def test_list_and_delete_mini_apps_require_exact_sentinel_approval(tmp_path):
    node("""
        import assert from 'node:assert/strict';
        import apps from './.pi/extensions/ming-apps.ts';
        import { createApp } from './lib/apps.mjs';
        import { permissionGate } from './lib/permissions.mjs';
        import { existsSync, readdirSync, statSync, symlinkSync, writeFileSync } from 'node:fs';
        import { join } from 'node:path';
        process.env.MING_AGENT_STATE_DIR = process.argv[1];
        const root = join(process.argv[1], 'apps');
        const tools = new Map(), requests = [];
        let approved = false;
        const gate = permissionGate(async (operation, input) => { requests.push([operation, input]); return approved; });
        apps({registerTool: (tool) => tools.set(tool.name, tool)}, gate);
        const list = async () => (await tools.get('list_apps').execute()).details;
        const remove = async (input) => tools.get('delete_app').execute('delete', input);
        const ask = async (input) => gate.before({toolName: 'delete_app', toolCallId: 'delete', input}, {cwd: root});
        assert.deepEqual(await list(), []);
        const {app_id: appId} = createApp('hello-world', 'basic');
        const path = join(root, appId, 'index.html');
        const info = statSync(path);
        const outside = join(process.argv[1], 'outside.txt');
        writeFileSync(outside, 'keep');
        symlinkSync(outside, join(root, appId, 'linked-outside'));
        const invalidStorage = 'other-' + appId.slice(-36);
        symlinkSync(process.argv[1], join(root, invalidStorage));
        assert.deepEqual(await list(), [{app_id: appId, name: 'hello-world', size_bytes: info.size,
          modified_at: info.mtime.toISOString()}]);
        assert.deepEqual(requests, []);

        const input = {app_id: appId};
        assert.deepEqual(await ask(input), {block: true, reason: 'Sentinel did not approve this action.'});
        await assert.rejects(remove(input), /Sentinel approval required/);
        assert.equal(existsSync(path), true);
        approved = true;
        const traversal = {app_id: '../' + appId};
        await ask(traversal);
        await assert.rejects(remove(traversal), /Invalid app ID/);
        const linked = {app_id: invalidStorage};
        await ask(linked);
        await assert.rejects(remove(linked), /private, owned directories/);
        assert.equal(existsSync(path), true);

        assert.equal(await ask(input), undefined);
        assert.deepEqual((await remove(input)).details, {app_id: appId, deleted: true});
        assert.deepEqual(await list(), []);
        assert.deepEqual(readdirSync(root), [invalidStorage]);
        assert.equal(existsSync(outside), true);
        await assert.rejects(remove(input), /Sentinel approval required/);
        assert.deepEqual(requests.map(([operation]) => operation), Array(4).fill('delete_app'));
    """, tmp_path)


@pytest.mark.parametrize(("available_bytes", "allow_editor"), [
    (4 * 1024**3, True),
    (600 * 1024**2, True),
    (600 * 1024**2 - 1, False),
])
def test_editor_memory_budget(available_bytes, allow_editor):
    node("""
        import assert from 'node:assert/strict';
        import { memory_budget } from './lib/memory.mjs';
        const allowEditor = process.argv[2] === 'True';
        const result = memory_budget(Number(process.argv[1]));
        assert.equal(result.allowEditor, allowEditor);
        if (allowEditor) assert.equal(result.reason, '');
        else assert.match(result.reason, /600 MiB.*599 MiB/);
    """, available_bytes, allow_editor)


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


def test_inject_preview_shim_preserves_document_structure():
    node(r"""
        import assert from 'node:assert/strict';
        import { injectPreviewShim } from './app-editor/preview-client.mjs';
        import { appHeaders } from './app-editor/preview-security.mjs';
        const marker = '<script data-ming-preview-shim>';
        const header = '<!doctype html>\n<HTML lang="en"><!-- <head> -->\n<HEAD data-label="a > b">';
        for (const [html, prefix, suffix] of [
          [header + '<title>App</title></HEAD>', header, '<title>App</title></HEAD>'],
          ['<p>App</p>', '', '<p>App</p>'],
          ['<script>const fake = "<head>";</script>', '', '<script>const fake = "<head>";</script>'],
          ['<!doctype html>\n<body>App</body>', '<!doctype html>\n', '<body>App</body>'],
          ['<!doctype html><body>App</body>', '<!doctype html>\n', '<body>App</body>'],
          ['', '', ''],
        ]) {
          const injected = injectPreviewShim(html);
          assert.ok(injected.startsWith(prefix + marker));
          assert.ok(injected.endsWith('</script>' + suffix));
          assert.equal(injected.split(marker).length, 2);
          assert.equal(injectPreviewShim(injected), injected);
          if (html.startsWith('<!doctype html>')) assert.equal(injected.split('\n', 1)[0], '<!doctype html>');
        }
        const csp = appHeaders['Content-Security-Policy'];
        assert.match(csp, /(?:^|; )default-src 'none'(?:;|$)/);
        assert.match(csp, /(?:^|; )script-src 'unsafe-inline'(?:;|$)/);
        assert.match(csp, /(?:^|; )sandbox allow-scripts(?:;|$)/);
        assert.doesNotMatch(csp, /script-src-elem|allow-same-origin/);
    """)


def test_preview_shim_authenticates_handshake_and_correlates_replies():
    node(r"""
        import assert from 'node:assert/strict';
        import vm from 'node:vm';
        import { injectPreviewShim } from './app-editor/preview-client.mjs';
        import { hostReply } from './app-editor/preview-protocol.mjs';
        const script = injectPreviewShim('').match(/<script[^>]*>([\s\S]+)<\/script>/)[1];
        const messages = [], timers = new Map(), listeners = new Set();
        const parent = {postMessage(data, origin) { messages.push([structuredClone(data), origin]); }};
        const window = {parent, addEventListener(name, callback) { listeners.add(callback); },
          removeEventListener(name, callback) { listeners.delete(callback); }};
        vm.runInNewContext(script, {window, setTimeout(callback, delay) {
          assert.equal(delay, 15000);
          const id = Symbol();
          timers.set(id, callback);
          return id;
        }, clearTimeout: (id) => timers.delete(id)});
        const session = {type: 'ming:init', version: 2, frameSecret: 'expected'};
        const port = {};
        const deliver = (data, source = parent, ports = [port]) => {
          for (const listener of listeners) listener({data, source, ports});
        };
        const beforeInit = window.mingHost.info();
        const initTimeout = assert.rejects(beforeInit, /timed out/);
        deliver({...session, frameSecret: 'wrong'}, {});
        deliver({...session, frameSecret: ''});
        deliver({...session, version: 1});
        deliver(session, parent, []);
        assert.equal(port.onmessage, undefined);
        assert.deepEqual(messages, []);
        timers.values().next().value();
        await initTimeout;

        const info = window.mingHost.info();
        deliver(session);
        const impostorPort = {};
        deliver({...session, frameSecret: 'wrong'}, parent, [impostorPort]);
        assert.equal(impostorPort.onmessage, undefined);
        assert.equal(messages.length, 1);
        const [[request, target]] = messages;
        assert.equal(target, '*');
        assert.match(request.id, /^[a-z0-9]{1,64}$/);
        assert.deepEqual(request, {type: 'ming:request', version: 2, id: request.id,
          frameSecret: 'expected', method: 'host.info', params: undefined});
        const reply = hostReply(request, 'expected');
        let settled = false;
        info.then(() => { settled = true; });
        port.onmessage({data: {...reply, frameSecret: 'wrong'}});
        port.onmessage({data: {...reply, id: 'unknown'}});
        port.onmessage({data: {...reply, version: 1}});
        deliver(reply);
        await Promise.resolve();
        assert.equal(settled, false);
        port.onmessage({data: reply});
        assert.deepEqual(await info, {mode: 'preview', apiVersion: 2});
        assert.equal(timers.size, 0);

        const denied = window.mingHost.request('fs.read', {path: '/private'});
        const [unsupported] = messages.at(-1);
        assert.notEqual(unsupported.id, request.id);
        assert.deepEqual(unsupported.params, {path: '/private'});
        port.onmessage({data: hostReply(unsupported, 'expected')});
        await assert.rejects(denied, /Unsupported method/);

        const noReply = assert.rejects(window.mingHost.info(), /timed out/);
        timers.values().next().value();
        await noReply;
        assert.equal(timers.size, 0);
    """)


def test_injected_preview_script_passes_node_check(tmp_path):
    script = tmp_path / "preview-shim.js"
    script.write_text(node(r"""
        import { injectPreviewShim } from './app-editor/preview-client.mjs';
        process.stdout.write(injectPreviewShim('').match(/<script[^>]*>([\s\S]+)<\/script>/)[1]);
    """))
    subprocess.run(["node", "--check", script], check=True)


@pytest.mark.skipif(not (ROOT / "app-editor/node_modules/.bin/esbuild").exists(), reason="Editor dependencies not installed")
def test_editor_build():
    subprocess.run(["npm", "run", "build"], cwd=ROOT / "app-editor", check=True, timeout=60)
    assert (ROOT / "app-editor/dist/editor-ui.js").is_file()
    assert (ROOT / "app-editor/dist/editor.worker.js").is_file()
