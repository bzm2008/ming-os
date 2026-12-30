import json
from pathlib import Path
import runpy
import subprocess
import sys
from types import SimpleNamespace

import pytest

BROWSER = Path(__file__).resolve().parents[1] / "apps" / "ming-browser"
CTL = BROWSER / "ming-browserctl"
API = "os.ming.browser.v1"
CITATION = "os.ming.browser.citation.v1"


def run_ctl(operation, input_data=None):
    child = subprocess.run(
        [sys.executable, CTL, operation],
        input=json.dumps(input_data) if input_data is not None else "",
        capture_output=True, text=True, timeout=5,
    )
    assert not child.stderr
    return child.returncode, json.loads(child.stdout)


def test_capabilities_and_citation_for_sibling_apps():
    code, result = run_ctl("capabilities")
    assert code == 0 and result["schema"] == API and result["ok"]
    assert result["result"]["operations"]["open-link"]["approval"] == "desktop_dialog_every_time"
    assert result["result"]["operations"]["validate-citation"]["input"] == CITATION
    record = {
        "schema": CITATION, "source": {"url": "https://example.com/news", "title": "晨报"},
        "quote": {"text": "摘录第一段。", "truncated": False},
    }
    assert run_ctl("validate-citation", record) == (0, {"schema": API, "ok": True, "result": record})
    record["extra"] = {"javascript": "不应解析"}
    assert run_ctl("validate-citation", record) == (2, {"schema": API, "ok": False, "error": "invalid_citation"})


@pytest.mark.parametrize("operation, body, deferred", [
    ("capabilities", "", {"subprocess", "unicodedata", "urllib.parse"}),
    ("validate-citation",
     json.dumps({"schema": CITATION, "source": {"url": "https://example.com/", "title": "晨光"},
                 "quote": {"text": "仅在本地校验。", "truncated": False}}),
     {"subprocess", "unicodedata"}),
])
def test_local_operations_do_not_load_desktop_or_search_dependencies(operation, body, deferred):
    harness = """
import sys
path, operation, *deferred = sys.argv[1:]
sys.argv = [path, operation]
with open(path, 'rb') as source:
    command = compile(source.read(), path, 'exec')
entry = {'__name__': 'isolated_ctl'}
exec(command, entry)
assert entry['main']() == 0
assert not (set(deferred) & sys.modules.keys()), set(deferred) & sys.modules.keys()
"""
    child = subprocess.run(
        [sys.executable, "-I", "-S", "-c", harness, CTL, operation, *sorted(deferred)],
        input=body, capture_output=True, text=True, timeout=5,
    )
    assert child.returncode == 0, child.stderr
    assert json.loads(child.stdout)["ok"]


@pytest.mark.parametrize("url", [
    "file:///etc/passwd", "http://example.com", "https://localhost", "https://1.2.3.4", "https://[::1]/",
    "https://a.internal/", "https://good.com@bad.com/", "https://good.com:443/", "https://good.com/?secret=1",
    "https://good.com/#anchor", "https://good.com\\@bad.com", "https://good.com/\nbad", "https://good.com/<x>",
    "https://good.com/%0A\x00", "https://good.com./", "https://good.com/\u202e",
])
def test_open_disallows_ambiguous_or_out_of_scope_urls(url):
    assert run_ctl("open-link", {"schema": API, "url": url}) == (
        2, {"schema": API, "ok": False, "error": "invalid_url"})


def test_no_desktop_no_launch(monkeypatch):
    monkeypatch.delenv("DISPLAY", raising=False)
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    assert run_ctl("open-link", {"schema": API, "url": "https://example.com"})[1]["error"] == "no_desktop_session"


@pytest.mark.parametrize("answer, expected", [(0, None), (1, "user_declined"), (3, "approval_unavailable")])
def test_every_open_goes_through_native_dialog(monkeypatch, answer, expected):
    ns = runpy.run_path(str(CTL))
    monkeypatch.setenv("DISPLAY", ":98")
    observed = []
    monkeypatch.setattr(subprocess, "run", lambda argv, **kwargs: (
        observed.append(argv) or SimpleNamespace(returncode=answer)))
    monkeypatch.setattr(subprocess, "Popen", lambda argv, **kwargs: observed.append(argv))
    request = {"schema": API, "url": "https://example.com/文".replace("文", "%E6%96%87")}
    if expected:
        with pytest.raises(ns["RequestError"], match=expected):
            ns["open_link"](request)
    else:
        assert ns["open_link"](request) == {"launch_requested": True, "url": request["url"]}
    assert observed[0][0:4] == ["/usr/bin/zenity", "--question", "--no-markup", "--default-cancel"]
    assert observed[0][-1].endswith(request["url"])
    if expected:
        assert len(observed) == 1
    else:
        assert observed[1] == ["/usr/bin/firefox-esr", "--class", "ming-browser", "--new-tab", request["url"]]


def test_briefing_lists_exact_scope_and_launches_one_firefox_window_request(monkeypatch):
    ns = runpy.run_path(str(CTL))
    monkeypatch.setenv("DISPLAY", ":98")
    observed = []
    monkeypatch.setattr(subprocess, "run", lambda argv, **kwargs: (
        observed.append(("review", argv, kwargs)) or SimpleNamespace(returncode=0)))
    monkeypatch.setattr(subprocess, "Popen", lambda argv, **kwargs: observed.append(("launch", argv, kwargs)))
    urls = ["https://example.com/", "https://www.debian.org/releases/"]
    assert ns["open_briefing"]({"schema": API, "urls": ["https://Example.com", urls[1]]}) == {
        "launch_requested": True, "urls": urls,
    }
    assert [step[0] for step in observed] == ["review", "launch"]
    dialog = observed[0][1]
    assert "--no-markup" in dialog and "--default-cancel" in dialog
    assert dialog[-1].endswith(f"1. {urls[0]}\n\n2. {urls[1]}")
    assert observed[0][2]["timeout"] == 90
    assert observed[1][1] == ["/usr/bin/firefox-esr", "--class", "ming-browser",
                              "--url", urls[0], "--url", urls[1]]


@pytest.mark.parametrize("raw,error", [
    (["https://example.com"], "invalid_url_list"),
    (["https://example.com", "https://example.com/"], "invalid_url_list"),
    (["https://example.com"] * 5, "invalid_url_list"),
    (["https://example.com", "https://example.org/" + "z" * 257], "invalid_url_list"),
    (["https://example.com", None], "invalid_url_list"),
    (["https://example.com", "https://example.org/?token=fixture"], "invalid_url"),
    (["https://example.com", "https://example.org/x|about:blank"], "invalid_url"),
    (["https://example.com", "https://example.org/#section"], "invalid_url"),
    (["https://example.com", "https://192.0.2.1/"], "invalid_url"),
    (["https://example.com", "file:///non-web-fixture"], "invalid_url"),
])
def test_briefing_rejects_whole_invalid_request_before_review(raw, error):
    assert run_ctl("open-briefing", {"schema": API, "urls": raw}) == (
        2, {"schema": API, "ok": False, "error": error})


@pytest.mark.parametrize("verdict,error", [(1, "user_declined"), (3, "approval_unavailable"),
                                          ("timeout", "approval_unavailable"), ("no_desktop", "no_desktop_session")])
def test_briefing_cancel_or_failed_dialog_never_launches(monkeypatch, verdict, error):
    ns = runpy.run_path(str(CTL))
    if verdict == "no_desktop":
        monkeypatch.delenv("DISPLAY", raising=False)
        monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    else:
        monkeypatch.setenv("DISPLAY", ":98")

    def dialog(*argv, **kwargs):
        assert verdict != "no_desktop"
        if verdict == "timeout":
            raise subprocess.TimeoutExpired(argv[0], 90)
        return SimpleNamespace(returncode=verdict)

    monkeypatch.setattr(subprocess, "run", dialog)
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **kw: pytest.fail("must not open any page"))
    with pytest.raises(ns["RequestError"], match=error):
        ns["open_briefing"]({"schema": API, "urls": ["https://example.com/", "https://example.org/"]})


def test_search_uses_default_provider_and_passes_an_approved_query_as_one_arg(monkeypatch):
    capabilities = run_ctl("capabilities")[1]["result"]["operations"]["search-web"]
    assert capabilities["destination"] == "firefox_default_search_engine"
    assert capabilities["returns_results"] is False
    ns = runpy.run_path(str(CTL))
    monkeypatch.setenv("DISPLAY", ":98")
    called = []
    monkeypatch.setattr(subprocess, "run", lambda argv, **kwargs: (
        called.append(("review", argv, kwargs)) or SimpleNamespace(returncode=0)))
    monkeypatch.setattr(subprocess, "Popen", lambda argv, **kwargs: called.append(("launch", argv, kwargs)))
    query = '明荼 + Debian & "轻量" <公开资料>'
    assert ns["search_web"]({"schema": API, "query": " " + query + " "}) == {
        "search_requested": True, "destination": "firefox_default_search_engine",
    }
    assert [event[0] for event in called] == ["review", "launch"]
    dialog = called[0][1]
    assert "--no-markup" in dialog and "--default-cancel" in dialog
    assert "搜索词会发送给该搜索引擎" in dialog[-1] and dialog[-1].endswith("\n\n" + query)
    assert called[0][2]["timeout"] == 90
    assert called[1][1] == ["/usr/bin/firefox-esr", "--class", "ming-browser", "--search", query]
    assert called[1][2].get("shell", False) is False


@pytest.mark.parametrize("query", [
    None, [], "", "　 ", "字" * 257, " --private-window", "词\n其他内容",
    "搜索\x00词", "查\u202e找", "换\u2028行", "\ud800",
])
def test_search_rejects_invalid_queries_before_desktop_review(query):
    assert run_ctl("search-web", {"schema": API, "query": query}) == (
        2, {"schema": API, "ok": False, "error": "invalid_search_query"})


def test_search_does_not_accept_search_provider_override_or_missing_schema():
    for body in [{"query": "Ming OS"}, {"schema": API, "query": "Ming OS", "provider": "example.org"}]:
        assert run_ctl("search-web", body) == (2, {"schema": API, "ok": False, "error": "invalid_request"})


@pytest.mark.parametrize("verdict,error", [(1, "user_declined"), (3, "approval_unavailable"),
                                          ("timeout", "approval_unavailable"), ("no_desktop", "no_desktop_session")])
def test_search_stops_on_refusal_timeout_or_missing_desktop(monkeypatch, verdict, error):
    ns = runpy.run_path(str(CTL))
    if verdict == "no_desktop":
        monkeypatch.delenv("DISPLAY", raising=False)
        monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    else:
        monkeypatch.setenv("DISPLAY", ":98")

    def dialog(*argv, **kwargs):
        assert verdict != "no_desktop"
        if verdict == "timeout":
            raise subprocess.TimeoutExpired(argv[0], 90)
        return SimpleNamespace(returncode=verdict)

    monkeypatch.setattr(subprocess, "run", dialog)
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **kw: pytest.fail("must not run Firefox"))
    with pytest.raises(ns["RequestError"], match=error):
        ns["search_web"]({"schema": API, "query": "Ming OS"})
