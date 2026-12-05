from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
import json
from pathlib import Path
import pytest

ROOT = Path(__file__).resolve().parents[1]
browser = ROOT / "apps/ming-browser"
loader = SourceFileLoader("ruoheng_host", str(browser / "native-host/ming-browser-host"))
host = module_from_spec(spec_from_loader(loader.name, loader))
loader.exec_module(host)


def test_sources_and_no_automatic_upload():
    sources = {
        "answer": "请核对来源",
        "results": [
            {"title": "安全", "url": "https://debian.org/doc/", "content": "阅读更多"},
            {"title": "恶意地址", "url": "javascript:alert(1)", "content": "不打开"},
            {"title": "不发凭据", "url": "https://name:secret@example.com", "content": "禁止"},
        ],
    }
    def search(query):
        assert query == "Debian 文档"
        return sources
    assert host.handle_search({"type":"search","query":" Debian 文档 "}, search) == {
        "ok": True, "answer": "请核对来源",
        "results": [{"title": "安全", "url": "https://debian.org/doc/", "snippet": "阅读更多"}],
    }
    for item in [{"type":"search","query":"a\x00b"}, {"type":"search","query":"测试","image":"secret"},
                 {"type":"search","query":"x"*501}]:
        assert host.handle_search(item, lambda _: pytest.fail("no send"))["error"] == "bad_request"


def test_search_requires_private_socket(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    tmp_path.chmod(0o755)
    result = host.handle_search({"type":"search","query":"你好"})
    assert result == {"ok":False,"error":"service_unavailable"}


def test_broker_call_has_one_explicit_query(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_RUNTIME_DIR",str(tmp_path))
    (tmp_path/"ming-ai").mkdir()
    (tmp_path/"ming-ai"/"sca.sock").touch()
    monkeypatch.setattr(host, "private_path", lambda *_: None)
    class FakeConnection:
        def __init__(self,path): assert path == tmp_path/"ming-ai"/"sca.sock"
        def request(self,method,path,body,headers):
            assert method == "POST" and path == "/search"
            assert json.loads(body) == {"query":"必应中国","topic":"general","depth":"basic"}
        def getresponse(self): return self
        def __enter__(self): return self
        def __exit__(self, *_): pass
        status = 200
        def read(self,count): return b'{"results":[],"answer":"not displayed without sources"}'
        def close(self): pass
    monkeypatch.setattr(host, "BrokerConnection", FakeConnection)
    assert host.handle_search({"type":"search","query":"必应中国"}) == {"ok":True,"results":[],"answer":""}


def test_ruoheng_default_and_brand_entry():
    policy = json.loads((browser/"firefox-policy.json").read_text())["policies"]["SearchEngines"]
    assert policy["Default"]=="必应中国" and policy["Add"][1]["Name"]=="百度"
    manifest = json.loads((browser/"extension/manifest.json").read_text())
    assert manifest["name"]=="若蘅" and manifest["browser_action"]["default_area"]=="navbar"
    page = (browser/"extension/start/index.html").read_text()
    assert "https://cn.bing.com/search" in page and "打开若蘅助手" in page
