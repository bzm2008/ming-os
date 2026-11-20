import ast
import importlib.machinery
import importlib.util
import io
import json
import queue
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
    try:
        service.chat("hello", {})
    except RuntimeError as error:
        assert "网络不可用" in str(error)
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
        ("Stream", "method", {"in_signature": "sa{sv}", "out_signature": "s"}),
        ("StreamDelta", "signal", {"signature": "ss"}),
        ("StreamDone", "signal", {"signature": "s"}),
        ("StreamError", "signal", {"signature": "ss"}),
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
                b'data: {"choices":[\ndata: {"delta":{"content":" two"}}]}\n\n'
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
        ("StreamDelta", stream_id, "one"), ("StreamDelta", stream_id, " two"), ("StreamDone", stream_id),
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
    assert {signals.get(timeout=3) for _index in ids} == {("StreamDone", stream_id) for stream_id in ids}
    assert signals.empty()


def test_missing_stream_key_emits_before_reply(tmp_path):
    events = []
    service = AI.MingAI(tmp_path / "missing.json", opener=lambda *args, **kwargs: pytest.fail("unexpected HTTP"))
    stream_id = service.stream("hello", {}, lambda *event: events.append(event))
    assert events == [("StreamError", stream_id, "未找到 SiliconCloud API 密钥")]


@pytest.mark.parametrize(("failure", "message"), [
    (OSError("offline"), "网络不可用"),
    (urllib.error.HTTPError("https://example.invalid", 429, "rate limited", None, None), "HTTP 429"),
    (202, "HTTP 202"),
    (b"data: {bad}\n\n", "格式无效"),
    (b'data: {"choices":[{"delta":{"content":"partial"}}]}\n\n', "传输中断"),
])
def test_stream_failure_has_exactly_one_terminal_signal(monkeypatch, failure, message):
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
    if isinstance(failure, bytes) and b"partial" in failure:
        assert event == ("StreamDelta", stream_id, "partial")
        event = signals.get(timeout=3)
    assert event[:2] == ("StreamError", stream_id)
    assert message in event[2]
    assert signals.empty()
    assert service.quota() == (1, 1)
