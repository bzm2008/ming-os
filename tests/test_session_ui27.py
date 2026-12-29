"""Contract tests only. Neither a display nor a guest is accessed."""
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import Mock, patch

from PIL import Image
import pytest

ROOT = Path(__file__).resolve().parents[1]
with patch.object(sys, "path", [str(ROOT / "tools/vm27"), *sys.path]):
    import session_probe as host
    import session_guest as guest


def report(phase="apply"):
    return dict(passed=True, steps=list(guest.APPLY if phase == "apply" else guest.RESTORE),
                icons=({name: host.sha(name.encode()) for name in host.APPLICATIONS} if phase == "apply" else {}),
                frames={name: host.sha(name.encode()) for name in guest.FRAMES[phase]}, copy="f"*64)


def test_run_binding_requires_a_single_digest_and_refuses_local_execution():
    commit, digest = "a"*40, "b"*64
    request = f"123456 {commit} {digest} 1940000000"
    assert host.pin(request + "\n") == ("123456", commit, digest, 1940000000)
    assert not host.ci_only()
    for item in ("", " " + request, request + " extra", request + "\n" + request,
                 request.replace(digest, "1"*63), request.replace(commit, "x"*40)):
        with pytest.raises(RuntimeError):
            host.pin(item)


def test_private_result_schema_rejects_gaps_extra_text_and_missing_images():
    for phase in ("apply", "restore"):
        valid = report(phase)
        assert host.validate(valid, phase) is valid
        for bad in (dict(valid, steps=valid["steps"][1:]), dict(valid, file="unexpected"),
                    dict(valid, copy="not a hash"), dict(valid, frames={}), dict(valid, passed=1),
                    dict(valid, icons={"bad": "2"*64}), dict(valid, failure="unreviewed error")):
            with pytest.raises(RuntimeError):
                host.validate(bad, phase)
    bad = report()
    del bad["icons"]["ming-files"]
    with pytest.raises(RuntimeError):
        host.validate(bad, "apply")
    failed = dict(passed=False, steps=["session"], icons={}, frames={}, line=30, failure="TimeoutError")
    assert host.validate(failed, "apply") is failed


def test_appearance_must_match_all_color_regions():
    image = Image.new("RGB", guest.SIZE, "#173132")
    assert not guest.synthetic(image)
    for point, color in zip(guest.PROBES, guest.COLORS):
        image.putpixel(point, color)
    assert guest.synthetic(image)
    image.putpixel(guest.PROBES[1], (91, 92, 93))
    assert not guest.synthetic(image)


def test_readonly_usb_unplug_requires_the_right_device(tmp_path):
    usb = tmp_path / "wallpaper.iso"
    usb.write_bytes(b"fixture")
    vm = SimpleNamespace(work=tmp_path, disk=tmp_path / "guest", report={"usb_sha256": host.sha(usb.read_bytes())})
    state = {str(vm.disk): False, str(usb): False}
    calls = []

    def dispatch(name, **args):
        calls.append(name)
        if name == "query-block":
            return [dict(inserted=dict(file=k, ro=v)) for k, v in state.items()]
        if name == "device_del":
            assert args == {"id": "paperusb"}
            state.pop(str(usb))
        if name == "qom-list":
            return []
        if name == "blockdev-del":
            assert args == {"node-name": "wall"}

    vm.call = dispatch
    with pytest.raises(RuntimeError):
        host.eject_usb(vm)
    assert calls == ["query-block"]
    state[str(usb)] = True
    with patch.object(host, "save"):
        host.eject_usb(vm)
    assert vm.report["usb_detached"] and state == {str(vm.disk): False}


def test_oobe_checks_only_the_state_byte_never_the_installation_identity():
    g = Mock()
    g.realpath.side_effect = lambda name: name
    g.filesize.return_value = 35
    with patch.object(host, "verify_oobe"):
        for state in (b"S", b"D"):
            g.pread.return_value = state
            assert host.oobe(g) == state
            g.pread.assert_called_with("/home/.ming-first-run/answer", 1, 0)
        g.pread.return_value = b"P"
        with pytest.raises(RuntimeError):
            host.oobe(g)


def test_ci_evidence_allowlist_and_no_synthetic_display():
    flow = (ROOT / ".github/workflows/ming-27-session-ui.yml").read_text()
    export = flow.split("          path: |")[-1]
    assert "session-results/verified-*.png" in export and "session-results/report.json" in export
    assert all(word not in export for word in ("private", "serial", "qcow2", "iso", "guest"))
    assert "unshare --net" in flow and "actions: read" in flow and "persist-credentials: false" in flow
    assert "xvfb" not in flow.lower() and "session-ui-request" in flow
