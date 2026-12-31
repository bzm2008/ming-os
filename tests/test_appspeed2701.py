"""No X server, browser, account, device or CI calls in this suite."""
import importlib.util
from pathlib import Path
import subprocess
import textwrap

from PIL import Image
import pytest

ROOT = Path(__file__).resolve().parents[1]
HERE = ROOT/"tools/qa/appspeed2701"
FLOW = ROOT/".github/workflows/ming-2701-appspeed.yml"
spec = importlib.util.spec_from_file_location("speed_protocol", HERE/"protocol.py")
p = importlib.util.module_from_spec(spec)
spec.loader.exec_module(p)


def test_closed_pages_require_client_pixels():
    page = p.fixture("one")
    assert p.TEXT.encode() in page and b"MingLoop-typed" in page
    assert all(name not in page for name in (b"http:", b"https:", b"fetch(", b"src=", b"form"))
    with pytest.raises(ValueError):
        p.fixture("other")
    for tag, rgb in p.COLORS.items():
        frame = Image.new("RGB", (900, 580), rgb)
        assert p.colored(frame, tag)
        assert not any(p.colored(frame, other) for other in p.COLORS if other != tag)
        frame.paste("white", (0, 250, 900, 580))
        assert not p.colored(frame, tag)


def observation():
    data = dict(stage="finished", passed=True, runs=[])
    rows = []
    for i in range(6):
        app, mode = p.APPS[i//3], p.MODES[i%3]
        actions = {key: [100] if key!="switch" else list(range(10)) for key in p.ACTIONS[app]}
        data["runs"].append(dict(app=app, mode=mode, started=10000*i, ended=10000*i+5000,
                                 actions=actions, changed_pixels=120, cleared_pixels=121, family_processes=4, cpu_ms=99))
        for offset in (200, 2400):
            metrics = dict(readable=2 if offset==200 else 3, processes=3, pss_kib=50000+i, uss_kib=10000+i)
            rows.append(dict(t_ms=i*10000+offset, groups={app: metrics},
                             browser_roles={}, mem_kib={"MemAvailable": 800000}))
    return data, rows


def test_insufficient_samples_are_explicit():
    data, rows = observation()
    report = p.summarize(data, rows)
    assert report["tea"]["first"]["partial_samples"] == 1
    assert report["tea"]["first"]["pss_kib"]["n"] == 1
    assert report["tea"]["ready"]["warm_ms"]["n"] == 2
    assert "p95" not in report["browser"]["page"]["warm_ms"]
    assert report["browser"]["switch"]["n"] == 30
    assert report["browser"]["switch"]["p95"] == 9
    assert report["browser"]["first"]["preallocated"] == [0,0]
    rows[1]["groups"]["browser"]["readable"] = 1
    with pytest.raises(ValueError):
        p.summarize(data, rows)


@pytest.mark.parametrize("error", ["badclock","missing","permissions","arbitrary","late","single","false","extra"])
def test_incomplete_or_freeform_export_fails(error):
    data, rows = observation()
    first = data["runs"][0]
    if error == "badclock":
        first["ended"] = first["started"]
    elif error == "missing":
        del first["actions"]["offline"]
    elif error == "permissions":
        data["runs"][4]["changed_pixels"] = 2
    elif error == "arbitrary":
        first["actions"]["home"] = ["not numeric"]
    elif error == "late":
        first["actions"]["tab"] = [123456789]
    elif error == "single":
        first["actions"]["switch"] = [1]
    elif error == "false":
        data["passed"] = 1
    elif error == "extra":
        data["title"] = "unknown"
    with pytest.raises(ValueError):
        p.summarize(data, rows)


def test_exact_workflow_scopes_and_no_product_launch_options():
    flow = FLOW.read_text()
    assert "branches: [codex/ming-os-27-0-1]" in flow
    assert "paths: ['tools/qa/appspeed2701/request']" in flow
    assert "52780378400" in flow and "174185e33d284719b9a2bc6b987758f1a06419c4bee7518f564769b6436a9da4" in flow
    assert ".head_sha==$sha" in flow and "ming-2701-iso.yml" in flow
    assert flow.count("memory: ") == 2 and "2048, firmware: bios" in flow and "4096, firmware: uefi" in flow
    assert "sudo unshare --net -- env -i" in flow and "persist-credentials: false" in flow
    assert all(word not in flow for word in ("needs.profiles", "secrets.", "contents: write", "workflow_dispatch"))
    for block in flow.split("run: |\n")[1:]:
        subprocess.run(["bash", "-n"], input=textwrap.dedent(block.split("\n      - ",1)[0]), universal_newlines=True, check=True)
    desktop = (HERE/"desktop.py").read_text()
    assert 'Gio.DesktopAppInfo.new' in desktop and 'entry.launch([], None)' in desktop
    assert "class Loopback(ThreadingHTTPServer):" in desktop
    assert 'Loopback(("127.0.0.1", 0)' in desktop and 'socket.if_nameindex() == [(1, "lo")]' in desktop
    tea = desktop.split("    def tea(self):",1)[1].split("    def close(self):",1)[0]
    assert '"Return"' not in tea and "check(copied(digits))" in tea and 'self.key("BackSpace")' in tea
    for name in ("desktop.py", "host.py"):
        compile((HERE/name).read_bytes(), name, "exec")


def test_retry_ordinal_leaves_all_pins_untouched():
    line = "compare 52930932591 " + "a"*40 + " " + "b"*64 + " 1860098048"
    assert p.split_request(line+"\n") == (line+"\n", None)
    for ordinal in ("01", "09", "10", "99"):
        assert p.split_request(line+" "+ordinal+"\n") == (line+"\n", ordinal)
    for suffix in (" 00\n", " 1\n", " 001\n", " 01 02\n", " 01", "\n\n", "  01\n", " 01\r\n"):
        with pytest.raises(ValueError):
            p.split_request(line+suffix)


def test_localized_refusal_needs_both_title_and_body(monkeypatch):
    image = Image.new("RGB", (1280, 724), "white")
    title = "页面加载出错 — Mozilla Firefox"
    assert not p.refusal_page(title, image)
    monkeypatch.setattr(p, "refusal_heading", lambda im: True)
    assert p.refusal_page(title, image)
    assert not p.refusal_page("MingLoop-two", image)
    for rgb in p.COLORS.values():
        assert not p.refusal_page(title, Image.new("RGB", image.size, rgb))


def test_verified_owner_samples_need_complete_process_accounting():
    data, rows = observation()
    family = {run["mode"]: [dict(t_ms=run["started"]+200, processes=5, readable=5,
              pss_kib=7111, uss_kib=4321, rss_kib=9999)] for run in data["runs"] if run["app"]=="tea"}
    valid = p.owner_family(data, family)
    assert p.summarize(data, rows, valid)["tea"]["first"]["pss_kib"]["median"] == 7111
    family["warm1"][0]["readable"]=4
    with pytest.raises(ValueError,match="no complete application"):
        p.summarize(data, rows, p.owner_family(data, family))
    family["first"][0]["t_ms"]=1
    with pytest.raises(ValueError):
        p.owner_family(data, family)
