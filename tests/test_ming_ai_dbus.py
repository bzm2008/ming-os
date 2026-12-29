import ast
import importlib.machinery
import importlib.util
import io
import json
import queue
import socket
import threading
import urllib.error
import uuid
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
LOADER = importlib.machinery.SourceFileLoader("ming_ai", str(ROOT / "system/ming-ai/ming-ai"))
SPEC = importlib.util.spec_from_loader(LOADER.name, LOADER)
AI = importlib.util.module_from_spec(SPEC)
LOADER.exec_module(AI)


@pytest.fixture(autouse=True)
def isolated_credentials(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("MING_SILICONFLOW_KEY", raising=False)
    monkeypatch.delenv("MING_AI_QUOTA_LIMIT", raising=False)


class Response:
    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self):
        return json.dumps({"choices": [{"message": {"content": "mock reply"}}]}).encode()


def test_chat_uses_configured_key_and_returns_response(tmp_path):
    config = tmp_path / "config.json"
    config.write_text(json.dumps({"siliconflow": {"key": "test-key"}}))
    seen = {}

    def opener(request, timeout):
        seen["authorization"] = request.get_header("Authorization")
        seen["payload"] = json.loads(request.data)
        return Response()

    service = AI.MingAI(str(config), quota_limit=2, opener=opener)
    assert service.chat("hello", {}) == "mock reply"
    assert seen["authorization"] == "Bearer test-key"
    assert seen["payload"]["model"] == AI.DEFAULT_MODEL
    assert service.quota() == (1, 2)
    assert service.status() == (True, "")


def test_chat_reports_offline_and_quota(tmp_path):
    config = tmp_path / "config.json"
    config.write_text('{"siliconflow":"key"}')
    service = AI.MingAI(str(config), quota_limit=1,
                        opener=lambda *args, **kwargs: (_ for _ in ()).throw(OSError("offline")))
    with pytest.raises(RuntimeError, match=r"^code:offline: .*网络不可用"):
        service.chat("hello", {})
    assert service.status()[0] is False


def test_key_resolution_prefers_environment(tmp_path, monkeypatch):
    config = tmp_path / "config.json"
    config.write_text('{"siliconflow":{"key":"config-key"}}')
    monkeypatch.setenv("MING_SILICONFLOW_KEY", "environment-key")
    assert AI.MingAI(str(config))._api_key() == "environment-key"


def test_key_resolution_reads_private_secrets_file(tmp_path, monkeypatch):
    home = tmp_path / "home"
    secrets = home / ".config/ming/secrets.env"
    secrets.parent.mkdir(parents=True)
    secrets.write_text("MING_SILICONFLOW_KEY=secrets-key\n")
    secrets.chmod(0o600)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("MING_SILICONFLOW_KEY", raising=False)
    assert AI.MingAI(str(tmp_path / "missing.json"))._api_key() == "secrets-key"


def test_key_resolution_reads_config_key(tmp_path, monkeypatch):
    config = tmp_path / "config.json"
    config.write_text(json.dumps({"siliconflow": {"key": "config-key"}}))
    monkeypatch.delenv("MING_SILICONFLOW_KEY", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path / "empty-home"))
    assert AI.MingAI(str(config))._api_key() == "config-key"


def test_unresolved_key_reference_has_actionable_error(tmp_path, monkeypatch):
    config = tmp_path / "config.json"
    config.write_text(json.dumps({"siliconflow": {"key_ref": "siliconflow"}}))
    monkeypatch.delenv("MING_SILICONFLOW_KEY", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path / "empty-home"))
    try:
        AI.MingAI(str(config))._api_key()
    except RuntimeError as error:
        assert "key_ref" in str(error)
        assert "secrets.env" in str(error)
    else:
        raise AssertionError("unresolved key_ref must fail explicitly")


def test_dbus_contract_is_declared():
    source = (ROOT / "system/ming-ai/ming-ai").read_text()
    assert 'in_signature="sa{sv}"' in source
    assert 'out_signature="bs"' in source


class StreamResponse(io.BytesIO):
    status = 200

    def read(self, *args):
        raise AssertionError("Stream must only use readline")


def test_stream_dbus_contract():
    source = ast.parse(Path(LOADER.path).read_text())
    functions = {method.name: method for method in ast.walk(source) if isinstance(method, ast.FunctionDef)}
    for name, decorator, signatures in [
        ("Stream", "method", {"in_signature": "sa{sv}", "out_signature": "s", "sender_keyword": "sender"}),
        ("StreamDelta", "signal", {"signature": "sus"}),
        ("StreamDone", "signal", {"signature": "suu"}),
        ("StreamError", "signal", {"signature": "sss"}),
    ]:
        declaration, = functions[name].decorator_list
        assert declaration.func.attr == decorator
        assert {kw.arg: ast.literal_eval(kw.value) for kw in declaration.keywords} == signatures


def test_stream_returns_before_io_and_preserves_chat(monkeypatch):
    monkeypatch.setenv("MING_SILICONFLOW_KEY", "mock-key")
    entered = threading.Event()
    release = threading.Event()
    signals = queue.Queue()

    def opener(request, timeout):
        payload = json.loads(request.data)
        if payload.get("stream"):
            assert request.get_header("Accept") == "text/event-stream"
            assert request.get_header("Authorization") == "Bearer mock-key"
            entered.set()
            assert release.wait(3)
            return StreamResponse(
                b': heartbeat\r\n\r\ndata: {"choices":[{"delta":{"role":"assistant"}}]}\r\n\r\n'
                b'data: {"choices":[{"delta":{"content":"one"}}]}\n\n'
                b'data: {"choices":[\ndata: {"delta":{"content":" \\u660e\\ud83c\\udf19"}}]}\n\n'
                b'data: {"choices":[]}\n\ndata: [DONE]\n\ndata: [DONE]\n\n'
            )
        assert "stream" not in payload
        return Response()

    service = AI.MingAI(quota_limit=2, opener=opener)
    stream_id = service.stream("stream please", {}, lambda *event: signals.put(event))
    try:
        assert uuid.UUID(hex=stream_id).hex == stream_id
        assert entered.wait(3)
        assert signals.empty()
        service._last_activity -= 600
        assert not service.idle()
        assert service.chat("plain please", {}) == "mock reply"
    finally:
        release.set()
    assert [signals.get(timeout=3) for _index in range(3)] == [
        ("StreamDelta", stream_id, 1, "one"), ("StreamDelta", stream_id, 2, " 明🌙"),
        ("StreamDone", stream_id, 2, 6),
    ]
    assert signals.empty()
    assert service.quota() == (0, 2)
    assert not service.idle()
    service._last_activity -= 600
    assert service.idle()


def test_stream_limit(monkeypatch):
    monkeypatch.setenv("MING_SILICONFLOW_KEY", "mock-key")
    release = threading.Event()
    signals = queue.Queue()

    def opener(request, timeout):
        assert release.wait(3)
        return StreamResponse(b"data: [DONE]\n\n")

    service = AI.MingAI(quota_limit=0, opener=opener)
    emit = lambda *event: signals.put(event)
    try:
        ids = {service.stream("hello", {}, emit) for _index in range(4)}
        assert len(ids) == 4
        with pytest.raises(RuntimeError, match="4 条"):
            service.stream("overflow", {}, emit)
    finally:
        release.set()
    assert {signals.get(timeout=3) for _index in ids} == {("StreamDone", stream_id, 0, 0) for stream_id in ids}
    assert signals.empty()


def test_missing_stream_key_emits_before_reply(tmp_path):
    events = []
    service = AI.MingAI(tmp_path / "missing.json", opener=lambda *args, **kwargs: pytest.fail("unexpected HTTP"))
    stream_id = service.stream("hello", {}, lambda *event: events.append(event))
    assert events == [("StreamError", stream_id, "auth", "未找到 SiliconCloud API 密钥")]


@pytest.mark.parametrize(("failure", "code", "message"), [
    (urllib.error.URLError(socket.gaierror("dns")), "offline", "网络不可用"),
    (urllib.error.URLError(ConnectionRefusedError()), "offline", "网络不可用"),
    (urllib.error.URLError(TimeoutError()), "timeout", "超时"),
    (401, "auth", "HTTP 401"),
    (403, "auth", "HTTP 403"),
    (urllib.error.HTTPError("https://example.invalid", 429, "rate limited", None, None), "quota", "HTTP 429"),
    (422, "bad_request", "HTTP 422"),
    (202, "server", "HTTP 202"),
    (503, "server", "HTTP 503"),
    (b"data: {bad}\n\n", "server", "格式无效"),
])
def test_stream_failure_has_exactly_one_terminal_signal(monkeypatch, failure, code, message):
    monkeypatch.setenv("MING_SILICONFLOW_KEY", "mock-key")
    signals = queue.Queue()

    def opener(request, timeout):
        if isinstance(failure, Exception):
            raise failure
        response = StreamResponse(failure if isinstance(failure, bytes) else b"")
        if isinstance(failure, int):
            response.status = failure
        return response

    service = AI.MingAI(quota_limit=1, opener=opener)
    stream_id = service.stream("hello", {}, lambda *event: signals.put(event))
    event = signals.get(timeout=3)
    assert event[:3] == ("StreamError", stream_id, code)
    assert message in event[3]
    assert signals.empty()
    assert service.quota() == (1, 1)


def test_stream_validates_prompt_and_local_quota(monkeypatch):
    monkeypatch.setenv("MING_SILICONFLOW_KEY", "mock-key")
    service = AI.MingAI(quota_limit=1, opener=lambda *args, **kwargs: Response())
    assert service.chat("hello", {}) == "mock reply"
    events = []

    for prompt, code, error_type in [(" ", "bad_request", ValueError), ("hello", "quota", RuntimeError)]:
        stream_id = service.stream(prompt, {}, lambda *event: events.append(event))
        event, = events
        assert event[:3] == ("StreamError", stream_id, code)
        assert event[3]
        events.clear()
        with pytest.raises(error_type, match=rf"^code:{code}: "):
            service.chat(prompt, {})


def sse_delta(text):
    return ("data: " + json.dumps({"choices": [{"delta": {"content": text}}]}) + "\n\n").encode()


def test_concurrent_streams_keep_independent_counts(monkeypatch):
    monkeypatch.setenv("MING_SILICONFLOW_KEY", "mock-key")
    barrier = threading.Barrier(2)
    signals = queue.Queue()
    deltas = {"first": ["甲", "乙"], "second": ["🌙ab"]}

    def opener(request, timeout):
        prompt = json.loads(request.data)["messages"][0]["content"]
        barrier.wait(timeout=3)
        return StreamResponse(b"".join(map(sse_delta, deltas[prompt])) + b"data: [DONE]\n\n")

    service = AI.MingAI(opener=opener)
    streams = {prompt: service.stream(prompt, {}, lambda *event: signals.put(event)) for prompt in deltas}
    events = [signals.get(timeout=3) for _index in range(5)]
    for prompt, stream_id in streams.items():
        parts = deltas[prompt]
        expected = [("StreamDelta", stream_id, seq, part) for seq, part in enumerate(parts, 1)]
        expected.append(("StreamDone", stream_id, len(parts), sum(map(len, parts))))
        assert [event for event in events if event[1] == stream_id] == expected
    assert signals.empty()


@pytest.mark.parametrize(("read_failure", "code"), [
    (None, "server"), (TimeoutError("read timed out"), "timeout"),
    (ConnectionResetError("disconnected"), "offline"),
])
def test_interrupted_stream_keeps_sequence_and_next_stream_restarts(monkeypatch, read_failure, code):
    monkeypatch.setenv("MING_SILICONFLOW_KEY", "mock-key")
    signals = queue.Queue()

    class InterruptedResponse(StreamResponse):
        def readline(self, size):
            line = super().readline(size)
            if not line and read_failure is not None:
                raise read_failure
            return line

    responses = iter([
        InterruptedResponse(sse_delta("one") + sse_delta("two")),
        StreamResponse(sse_delta("new") + b"data: [DONE]\n\n"),
    ])
    service = AI.MingAI(opener=lambda request, timeout: next(responses))
    first_id = service.stream("first", {}, lambda *event: signals.put(event))
    assert signals.get(timeout=3) == ("StreamDelta", first_id, 1, "one")
    assert signals.get(timeout=3) == ("StreamDelta", first_id, 2, "two")
    assert signals.get(timeout=3)[:3] == ("StreamError", first_id, code)
    second_id = service.stream("second", {}, lambda *event: signals.put(event))
    assert second_id != first_id
    assert signals.get(timeout=3) == ("StreamDelta", second_id, 1, "new")
    assert signals.get(timeout=3) == ("StreamDone", second_id, 1, 3)
    assert signals.empty()


def test_chat_http_auth_error_keeps_exception_shape(monkeypatch):
    monkeypatch.setenv("MING_SILICONFLOW_KEY", "mock-key")

    def opener(request, timeout):
        raise urllib.error.HTTPError("https://example.invalid", 403, "forbidden", None, None)

    service = AI.MingAI(opener=opener)
    with pytest.raises(RuntimeError, match=r"^code:auth: .*HTTP 403"):
        service.chat("hello", {})
    assert service.status() == (False, "SiliconCloud 请求失败（HTTP 403）")
