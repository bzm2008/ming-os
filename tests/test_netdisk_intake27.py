"""Exercise the public metadata intake with synthetic responses only."""
from email.message import Message
import io
import json
from pathlib import Path
import runpy
from types import SimpleNamespace
from unittest.mock import Mock

import pytest


HERE = Path(__file__).resolve().parents[1] / "tools/qa"
lib = runpy.run_path(str(HERE / "brands27/netdisk_public.py"))
SOURCE = lib["ORIGIN"]
NEXT = "https://public.antpcdn.com:19001/file?short-session=not-for-report"


def test_source_is_exactly_the_browser_observation():
    rows = json.loads((HERE/"daily27/upgrades.json").read_bytes())["apps"]
    target, = [r["current"] for r in rows if r["app_id"] == "baidunetdisk"]
    assert SOURCE == target["final_url_without_query"]
    assert target["bytes"] == lib["SIZE"]
    checked = lib["destination"]
    assert checked(SOURCE, False).port is None
    assert checked(NEXT, True).port == 19001
    for url in (NEXT, SOURCE+"?redirect=abc", SOURCE.replace("8.11.2","8.10.5")):
        with pytest.raises(ValueError):
            checked(url, False)
    for url in (SOURCE, NEXT+"#bad", NEXT+"\n", NEXT.replace("https:","http:"),
                NEXT.replace("19001","443"), NEXT.replace("public.","alias@public."),
                NEXT.replace("public.","public.sub."),NEXT.replace(".com:",".com.example:"),
                NEXT.replace("file","/a"), NEXT.replace("file","../a")):
        with pytest.raises(ValueError):
            checked(url, True)
    for address in ("127.0.0.1", "169.254.100.1", "224.0.0.1", "192.168.0.1", "10.0.0.1", "::1"):
        assert not lib["routable"](address)


def test_only_a_stalled_connect_can_use_one_other_resolved_address(monkeypatch):
    socket = lib["socket"]
    dummy = object()
    addresses = ["1.1.1.1","1.1.1.1","1.0.0.1","9.9.9.9"]
    call = Mock(side_effect=[TimeoutError(), dummy])
    monkeypatch.setattr(socket,"create_connection",call)
    assert lib["connect"](addresses,443) is dummy
    assert [c.args[0] for c in call.call_args_list] == [("1.1.1.1",443),("1.0.0.1",443)]
    call = Mock(side_effect=TimeoutError())
    monkeypatch.setattr(socket,"create_connection",call)
    with pytest.raises(TimeoutError):
        lib["connect"](addresses,443)
    assert call.call_count == 2
    call = Mock(side_effect=PermissionError())
    monkeypatch.setattr(socket,"create_connection",call)
    with pytest.raises(PermissionError):
        lib["connect"](addresses,443)
    assert call.call_count == 1


def response(code, body=b"", locations=()):
    remote = io.BytesIO(body)
    headers = Message()
    for address in locations:
        headers["Location"] = address
    headers["Content-Length"] = str(len(body))
    return Mock(), SimpleNamespace(headers=headers, status=code, read=remote.read, close=remote.close,
                                   getheader=headers.get)


@pytest.fixture
def trial(tmp_path, monkeypatch):
    root = tmp_path.resolve()
    (root/"packet").mkdir()
    dest = root/"packet/official.deb"
    monkeypatch.setenv("RUNNER_ENVIRONMENT","github-hosted")
    monkeypatch.setenv("GITHUB_REPOSITORY","bzm2008/ming-os")
    monkeypatch.setenv("GITHUB_REF","refs/heads/codex/ming-os-27-release")
    monkeypatch.setenv("RUNNER_TEMP",str(root))
    monkeypatch.setattr(lib["os"],"getuid",lambda:1000)
    ctx = lib["retrieve"].__globals__
    payload = b"!<arch>\ndebian-binary  synthetic only"
    monkeypatch.setitem(ctx,"SIZE",len(payload))
    def attempt(streams):
        req = Mock(side_effect=streams)
        monkeypatch.setitem(ctx,"request",req)
        report = {}
        try:
            lib["retrieve"](dest,report)
        finally:
            assert "short-session" not in json.dumps(report)
            assert report["release_hold"] and report["static_only"] and not report["store_direct_install"]
            assert req.call_count <= 2
        return report
    return dest,payload,attempt


def test_one_publisher_delegation_not_installer_authority(trial):
    dest,data,attempt = trial
    report=attempt([response(302,locations=(NEXT,)),response(200,data)])
    assert report["delegated"] and dest.read_bytes()==data and not report["new_application_count"]


def test_no_reconnect_when_rejected_or_object_changed(trial):
    dest,data,attempt = trial
    for sequence in ([response(302,locations=(NEXT,NEXT))],
                     [response(302,locations=(NEXT,)),response(302,locations=(NEXT,))],
                     [response(403)],[response(206,data)],
                     [response(200,data[:-1])],[response(200,b"x"*len(data))]):
        with pytest.raises(ValueError):
            attempt(sequence)
        assert not dest.exists()
