import asyncio
import base64
from email.message import Message
import io
import json
from pathlib import Path
import os
import stat
import subprocess
import sys
import threading
import time
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from test_ming_browser import HOST, load, frame


@pytest.fixture
def host(monkeypatch):
    for key in ("MING_AI_LOCAL_MODEL_NAME", "MING_AI_LOCAL_MODEL_PORT"):
        monkeypatch.delenv(key, raising=False)
    return load("browser_sca_fixture", HOST)


def event(text):
    return ("data: " + json.dumps({"choices": [{"delta": {"content": text}}]}, ensure_ascii=False) + "\n\n").encode()


class FixtureResponse(io.BytesIO):
    def __init__(self, body, status=200, content_type="text/event-stream"):
        super().__init__(body)
        self.status = status
        self.headers = Message()
        self.headers["Content-Type"] = content_type


def transact(host, body, status=200, message=None, content_type="text/event-stream"):
    connection = Mock()
    connection.getresponse.return_value = FixtureResponse(body, status, content_type)
    connect = Mock(return_value=(connection, "auto"))
    output = []
    host.stream(message if message is not None else {"type": host.TEXT_STREAM, "prompt": "网页 fixture"}, None,
                output.append, connect=connect)
    return output, connect, connection


def test_main_uses_versioned_length_prefixed_stream(host, monkeypatch):
    message = {"type": host.TEXT_STREAM, "prompt": "合成资料"}
    input_stream = SimpleNamespace(buffer=io.BytesIO(frame(message)))
    input_stream.buffer.fileno = lambda: 42
    output_stream = SimpleNamespace(buffer=io.BytesIO())
    monkeypatch.setattr(host, "sys", SimpleNamespace(stdin=input_stream, stdout=output_stream))
    def stream(request, fd, emit):
        assert request == message and fd == 42
        emit({"type": "done", "delta_count": 1, "char_count": 2})
    monkeypatch.setattr(host, "stream", stream)
    host.main()
    response = output_stream.buffer.getvalue()
    assert host.HEADER.unpack(response[:4])[0] == len(response[4:])
    assert json.loads(response[4:]) == {"type": "done", "delta_count": 1, "char_count": 2}


def test_text_only_stream_no_provider_credentials_and_correct_counters(host, monkeypatch):
    monkeypatch.setenv("MING_SILICONFLOW_KEY", "must-never-read-fixture-silicon-key")
    body = event("你𠮷") + event("好") + b"data: [DONE]\n"
    events, connect, connection = transact(host, body)
    assert events == [{"type": "delta", "seq": 1, "text": "你𠮷"},
                      {"type": "delta", "seq": 2, "text": "好"},
                      {"type": "done", "delta_count": 2, "char_count": 3}]
    assert connect.call_count == 1
    assert connection.request.call_args.args == ("POST", "/v1/chat/completions")
    request = connection.request.call_args.kwargs
    assert json.loads(request["body"]) == {"model": "auto", "stream": True, "max_tokens": 1024,
                                           "messages": [{"role": "user", "content": "网页 fixture"}]}
    assert "Authorization" not in request["headers"]
    assert "silicon-key" not in repr(request)
    connection.close.assert_called_once()


@pytest.mark.parametrize("code,status", [
    ("auth", 401), ("expired", 401), ("quota", 429), ("denied", 403), ("busy", 503), ("keyring", 503),
    ("credit_balance_empty", 402), ("offline", 503), ("timeout", 504),
])
def test_local_broker_codes_are_localized_without_raw_details_or_fallback(host, code, status):
    events, connect, connection = transact(
        host, json.dumps({"error": {"code": code, "message": "do not display raw token/diagnostic"}}).encode(),
        status=status, content_type="application/json")
    assert events == [host.error_event(code)]
    assert connect.call_count == connection.request.call_count == 1
    assert "raw token" not in repr(events)


@pytest.mark.parametrize("body", [
    event("partial without terminator"),
    b"data: invalid\n\ndata: [DONE]\n",
    b"data: [DONE]\n",
    b"data: " + b"a" * 200_000 + b"\n\n",
    b'data: {"choices":[{"delta":{"content":"\\ud800"}}]}\n\ndata: [DONE]\n',
])
def test_malformed_incomplete_or_oversized_stream_never_completes(host, body):
    events, _, _ = transact(host, body)
    assert events[-1] == host.error_event("server")
    assert not any(event["type"] == "done" for event in events)


@pytest.mark.parametrize("extra,code", [
    ({"image": "data:image/jpeg;base64,evidence"}, "vision_unavailable"),
    ({"image": None}, "vision_unavailable"),
    ({"model": "unapproved vision"}, "bad_request"),
    ({"url": "https://untrusted.example.test"}, "bad_request"),
])
def test_vision_and_arbitrary_provider_fields_fail_before_connect(host, extra, code):
    events, connect, _ = transact(host, b"", message={"type": host.TEXT_STREAM, "prompt": "测试", **extra})
    connect.assert_not_called()
    assert events == [host.error_event(code)]


def test_default_route_only_uses_private_unix_socket_and_initialize(host, tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    mocked_stat = Mock()
    dpath = tmp_path / "ming-ai"
    path = dpath / "sca.sock"
    mocked_stat.side_effect = lambda target: SimpleNamespace(st_uid=os.getuid(), st_mode={
        tmp_path: stat.S_IFDIR | 0o700,
        dpath: stat.S_IFDIR | 0o700,
        path: stat.S_IFSOCK | 0o600,
    }[target])
    monkeypatch.setattr(Path, "lstat", lambda self: mocked_stat(self))
    monkeypatch.setattr(host.os.path, "lexists", lambda _: False)
    interface = Mock()
    activate = Mock(return_value=interface)
    monkeypatch.setitem(sys.modules, "dbus", SimpleNamespace(SessionBus=Mock(), Interface=activate))
    connection, model = host.chat_connection(host.StreamGuard(None))
    assert isinstance(connection, host.BrokerConnection) and connection.path == path and model == "auto"
    interface.InitializeSCA.assert_called_once_with(timeout=8)
    assert [call[0] for call in interface.mock_calls] == ["InitializeSCA"]
    loopback = Mock(side_effect=AssertionError("must not fall back"))
    monkeypatch.setattr(host, "LoopbackConnection", loopback)
    monkeypatch.setattr(Path, "lstat", lambda _: SimpleNamespace(st_uid=os.getuid(), st_mode=stat.S_IFDIR | 0o755))
    with pytest.raises(host.ChatError, match="service_unavailable"):
        host.chat_connection(host.StreamGuard(None))
    loopback.assert_not_called()


@pytest.mark.parametrize("port", ["", "-1", "0", "http://example.test", "65536"])
def test_explicit_malformed_loopback_config_does_not_use_broker(host, monkeypatch, port):
    monkeypatch.setenv("MING_AI_LOCAL_MODEL_PORT", port)
    broker = Mock(side_effect=AssertionError("no provider fallback"))
    monkeypatch.setattr(host, "broker_path", broker)
    with pytest.raises(host.ChatError, match="local_config"):
        host.chat_connection(host.StreamGuard(None))
    broker.assert_not_called()


def test_actual_framed_process_aborts_a_pending_loopback_request(host):
    import http.server
    requested = threading.Event()
    released = threading.Event()
    records = []
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            records.append((self.path, dict(self.headers),
                            json.loads(self.rfile.read(int(self.headers["Content-Length"])))))
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            self.wfile.write(event("开始"))
            self.wfile.flush()
            requested.set()
            released.wait(5)

        def log_message(self, *_):
            pass

    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        proc = subprocess.Popen(
            [sys.executable, HOST, "--ndjson"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            env={**os.environ, "MING_AI_LOCAL_MODEL_PORT": str(server.server_port), "MING_AI_LOCAL_MODEL_NAME": "fixture",
                 "MING_SILICONFLOW_KEY": "synthetic-secret-must-not-egress"},
        )
        try:
            proc.stdin.write(frame({"type": host.TEXT_STREAM, "prompt": "局部 QA"}))
            proc.stdin.flush()
            assert requested.wait(5)
            assert json.loads(proc.stdout.readline()) == {"type": "delta", "seq": 1, "text": "开始"}
            proc.stdin.close()
            assert proc.wait(timeout=4) == 0  # Server is still blocked, no DONE/timeout response.
            assert proc.stdout.read() == b"" and proc.stderr.read() == b""
            assert len(records) == 1
            path, headers, payload = records[0]
            assert path == "/v1/chat/completions"
            assert "Authorization" not in headers
            assert payload["model"] == "fixture"
        finally:
            released.set()
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=3)
            server.shutdown()
            worker.join(timeout=2)


def test_actual_sca_broker_with_synthetic_upstream_and_logout(host, tmp_path):
    aiohttp = pytest.importorskip("aiohttp")
    from aiohttp import web

    sys.path.insert(0, str(HOST.parents[3] / "system/ming-ai"))
    try:
        from ming_sca import MODEL_API, ScaBroker
    finally:
        sys.path.pop(0)

    token = "fixture." + base64.urlsafe_b64encode(
        json.dumps({"exp": time.time() + 60}).encode()).decode().rstrip("=") + ".signature"
    class Keyring:
        entry = {"token": token, "username": "synthetic-local-account"}
        async def lookup(self):
            return self.entry
        async def clear(self):
            self.entry = None

    async def exercise():
        upstream_calls = []
        local_calls = []
        async def request_upstream_handler(request):
            upstream_calls.append((request.path, request.headers.get("Authorization"), await request.json()))
            return web.Response(body=event("Scallion 合成答复") + b"data: [DONE]\n", content_type="text/event-stream")

        async def listen(handler):
            server = web.ServerRunner(web.Server(handler, handler_cancellation=True))
            await server.setup()
            site = web.TCPSite(server, "127.0.0.1", 0)
            await site.start()
            return server, server.addresses[0][1]

        upstream, up_port = await listen(request_upstream_handler)
        broker = ScaBroker(tmp_path, keyring=Keyring(), request_upstream=lambda client, method, path, **options:
                           client.request(method, f"http://127.0.0.1:{up_port}{path}", **options))
        broker.client = aiohttp.ClientSession()

        async def inspect_and_route(request):
            local_calls.append((request.path, request.headers.get("Authorization")))
            return await broker.handle(request)

        # Test-only TCP wrapper for the exact broker handler. Production
        # chat_connection uses private AF_UNIX; no TCP broker option is introduced.
        local, port = await listen(inspect_and_route)
        base_url = "http://127.0.0.1:" + str(port)

        def browser_turn():
            events = []
            host.stream({"type": host.TEXT_STREAM, "prompt": "选中的测试网页文字"}, None, events.append,
                        connect=lambda guard: (host.LoopbackConnection(port, guard), "auto"))
            return events

        try:
            events = await asyncio.to_thread(browser_turn)
            assert events[-1]["type"] == "done"
            assert events[0]["text"] == "Scallion 合成答复"
            async with aiohttp.ClientSession() as local_client:
                async with local_client.post(base_url + "/logout") as response:
                    assert response.status == 200
                    assert await response.json() == {"loggedIn": False}
            assert await asyncio.to_thread(browser_turn) == [host.error_event("auth")]
            assert [item[0] for item in local_calls] == ["/v1/chat/completions", "/logout", "/v1/chat/completions"]
            assert all(auth is None for _, auth in local_calls)
            assert len(upstream_calls) == 1
            path, authorization, body = upstream_calls[0]
            assert path == MODEL_API + "/chat/completions" and authorization == "Bearer " + token
            assert body["messages"] == [{"role": "user", "content": "选中的测试网页文字"}]
            assert "fixture." not in repr(events)
        finally:
            await local.cleanup()
            await broker.close()
            await upstream.cleanup()

    asyncio.run(exercise())
