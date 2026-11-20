import asyncio
import importlib.util
import json

import pytest

from test_ming_agent_pi_config import ROOT, node


def test_mobile_websocket_protocol():
    pytest.importorskip("websockets.asyncio.server")
    spec = importlib.util.spec_from_file_location("ming_mobile", ROOT / "mobile-server.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    class FakeSocket:
        def __init__(self, messages):
            self.messages = iter(messages)
            self.sent = []

        async def __aiter__(self):
            for message in self.messages:
                yield json.dumps(message)

        async def send(self, message):
            self.sent.append(json.loads(message))

    socket = FakeSocket([
        {"type": "query_tasks"},
        {"type": "register", "device_id": "phone-123", "capabilities": ["view_tasks", "send_command"]},
        {"type": "query_tasks", "filter": "running", "device_id": "spoofed"},
        {"type": "execute", "command": "bash", "args": {}},
        {"type": "execute", "command": "open_file", "args": {"path": "doc.txt"}},
    ])
    requests = []

    async def rpc(request):
        requests.append(request)
        return {"type": "ok"}

    asyncio.run(module.handle_connection(socket, rpc))
    assert [reply["type"] for reply in socket.sent] == ["error", "registered", "ok", "error", "ok"]
    assert requests == [
        {"type": "query_tasks", "filter": "running", "device_id": "phone-123"},
        {"type": "execute", "command": "open_file", "args": {"path": "doc.txt"}, "device_id": "phone-123"},
    ]

    from types import SimpleNamespace

    from websockets.datastructures import Headers

    check = module.auth_check("test-token")
    connection = SimpleNamespace(respond=lambda status, message: status)
    request = SimpleNamespace(path="/", headers=Headers())
    assert check(connection, request) == 401
    request.headers["Authorization"] = "Bearer test-token"
    assert check(connection, request) is None
    request.headers["Authorization"] = "Bearer test-token"
    assert check(connection, request) == 401


def test_mobile_agent_checks_document_and_approval(tmp_path):
    shared = tmp_path / "shared"
    shared.mkdir()
    (shared / "doc.txt").write_text("test")
    (tmp_path / "outside.txt").write_text("private")
    (shared / "escape.txt").symlink_to(tmp_path / "outside.txt")
    node("""
        import assert from 'node:assert/strict';
        import { mobileDispatch } from './lib/mobile.mjs';
        import { TaskStore } from './lib/tasks.mjs';
        const store = new TaskStore(':memory:');
        let allow = false;
        const commands = [];
        const dispatch = mobileDispatch({ store, sharedDirectory: process.argv[1],
          approve: async () => allow, open: async (...params) => commands.push(params) });
        const request = {type: 'execute', device_id: 'phone-123', command: 'open_file'};
        const open = (path) => dispatch({...request, args: {path}});
        await assert.rejects(open('escape.txt'), /outside/);
        await assert.rejects(open('doc.txt'), /Sentinel/);
        assert.equal(commands.length, 0);
        allow = true;
        assert.equal((await open('doc.txt')).opened, true);
        assert.equal(commands[0][0], '/usr/bin/xdg-open');
        assert.equal(commands[0][1].length, 1);
        const {tasks} = await dispatch({type: 'query_tasks', device_id: 'phone-123', filter: 'completed'});
        assert.equal(tasks.length, 1);
        assert.deepEqual(Object.keys(tasks[0]).sort(), ['created_at', 'job_id', 'status']);
        const [activity] = store.status(tasks[0].job_id).runs[0].activities;
        assert.equal(activity.trigger_source, 'manual');
        store.close();
    """, shared)
