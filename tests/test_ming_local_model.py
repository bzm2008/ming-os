"""No credentials, no real webpages: exercise both transports against loopback."""
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import queue
import threading

import pytest

from test_ming_ai_dbus import AI
from test_papyrus_workbench import WorkbenchError
from workbench import office_chat_bridge as office
from workbench import sca


@contextmanager
def endpoint(replies):
    requests = []
    replies = iter(replies)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            requests.append((self.path, self.headers.get("Authorization"), payload))
            status, content = next(replies)
            if status == 200 and payload.get("stream"):
                data = ("data: " + json.dumps({"choices": [{"delta": {"content": content}}]}) +
                        "\n\ndata: [DONE]\n\n").encode()
            else:
                data = json.dumps({"choices": [{"message": {"content": content}}]}).encode()
            self.send_response(status)
            if status == 307:
                self.send_header("Location", "/must-not-follow")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    try:
        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    except PermissionError:
        pytest.skip("Test runner has no permission to bind a loopback listener")
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    try:
        yield str(server.server_port), requests
    finally:
        server.shutdown()
        worker.join(timeout=2)
        server.server_close()


def test_browser_loopback_chat_stream_and_vision_fail_closed(monkeypatch):
    monkeypatch.setenv("MING_SILICONFLOW_KEY", "never-send-this")
    monkeypatch.setenv("http_proxy", "http://127.0.0.1:1")
    monkeypatch.setenv("MING_AI_LOCAL_MODEL_NAME", "test-model")
    with endpoint([(200, "文本问答"), (200, "流式摘要"), (307, "no")]) as (port, sent):
        monkeypatch.setenv("MING_AI_LOCAL_MODEL_PORT", port)
        service = AI.MingAI()
        assert service.chat("问答", {"model": "must-not-override"}) == "文本问答"
        events = queue.Queue()
        service.stream("摘要", {}, lambda *ev: events.put(ev))
        assert events.get(timeout=5)[2:] == (1, "流式摘要")
        assert events.get(timeout=5)[0] == "StreamDone"
        service.stream("看图", {"image_data_url": "data:example"}, lambda *ev: events.put(ev))
        assert events.get(timeout=5)[2] == "local_text_only"
        with pytest.raises(AI.AIError, match="HTTP 307"):
            service.chat("重定向", {})
        assert len(sent) == 3
        assert all(path == "/v1/chat/completions" and auth is None and req["model"] == "test-model"
                   for path, auth, req in sent)


def test_browser_empty_invalid_port_does_not_request_key_or_network(monkeypatch):
    monkeypatch.setenv("MING_AI_LOCAL_MODEL_PORT", "")
    service = AI.MingAI(opener=lambda *a, **k: pytest.fail("must not use network"))
    monkeypatch.setattr(service, "_api_key", lambda: pytest.fail("must not read key"))
    with pytest.raises(AI.AIError, match="local_config"):
        service.chat("测试", {})


def test_papyrus_local_draft_reaches_model_and_no_redirect(monkeypatch):
    content = json.dumps({"action": "create", "kind": "docx", "title": "测试稿",
                          "data": {"blocks": [{"style": "paragraph", "text": "本地生成"}]}, "reply": "已生成"})
    with endpoint([(200, content), (307, "no")]) as (port, sent):
        monkeypatch.setenv("PAPYRUS_LOCAL_MODEL_PORT", port)
        monkeypatch.setenv("PAPYRUS_LOCAL_MODEL_NAME", "test-model")
        result = sca.decide("生成一份文字草稿")
        assert result["data"]["blocks"][0]["text"] == "本地生成"
        with pytest.raises(WorkbenchError, match="HTTP 307"):
            sca.decide("生成一份文字草稿")
        with pytest.raises(WorkbenchError, match="只支持"):
            sca.desktop_ai_request("GET", "/account", {})
        assert len(sent) == 2
        assert all(path == "/v1/chat/completions" and auth is None and req["model"] == "test-model"
                   for path, auth, req in sent)


def test_papyrus_office_retries_echo_without_writing(monkeypatch):
    monkeypatch.delenv("PAPYRUS_MODEL_TOKEN", raising=False)
    with endpoint([(200, "选中文字：周末春日市集。"), (200, "春日市集本周启幕")]) as (port, sent):
        plan = office.local_plan(int(port), "word", "改成短标题", "周末春日市集")
        assert plan["value"] == "春日市集本周启幕"
        assert plan["action"] == "wordRewrite" and "尚未写入" in plan["reply"]
        assert len(sent) == 2 and all(auth is None for _, auth, _ in sent)
        assert sent[0][2]["seed"] != sent[1][2]["seed"]


def test_papyrus_office_rejects_repeated_echo(monkeypatch):
    with endpoint([(200, "  周末春日市集。 "), (200, "改写结果：周末春日市集！")]) as (port, sent):
        with pytest.raises(ValueError, match="文档未修改"):
            office.local_plan(int(port), "word", "更简洁", "周末春日市集")
        assert len(sent) == 2
