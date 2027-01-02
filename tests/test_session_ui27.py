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


def usb_vm(tmp_path):
    usb = tmp_path / "wallpaper.iso"
    usb.write_bytes(b"fixture")
    vm = SimpleNamespace(work=tmp_path, disk=tmp_path / "guest", report={"usb_sha256": host.sha(usb.read_bytes())},
                         present=True, visible=True, node=True, ro=True, calls=[], releases=[], auto=False)

    def dispatch(name, **args):
        vm.calls.append(name)
        if name == "query-block":
            state = {str(vm.disk): False}
            if vm.visible:
                state[str(usb)] = vm.ro
            return [dict(inserted=dict(file=k, ro=v)) for k, v in state.items()]
        if name == "device_del":
            assert args == {"id": "paperusb"} and vm.present
            vm.present = vm.visible = False
            vm.node = not vm.auto
            return
        if name == "qom-list":
            return [{"name": "paperusb"}] if vm.present else []
        if name == "query-named-block-nodes":
            return [{"node-name": "wall", "file": str(usb), "ro": vm.ro, "drv": "raw"}] if vm.node else []
        if name == "blockdev-del":
            assert args == {"node-name": "wall"} and not vm.present and not vm.visible
            if vm.releases:
                message = vm.releases.pop(0)
                if "not found" in message:
                    vm.node = False
                raise RuntimeError({"class": "GenericError", "desc": message})
            vm.node = False
            return
        raise AssertionError(name)

    vm.call = dispatch
    return vm


def test_readonly_usb_unplug_requires_the_right_device(tmp_path):
    vm = usb_vm(tmp_path)
    vm.ro = False
    with patch.object(host, "save"), pytest.raises(RuntimeError):
        host.eject_usb(vm)
    assert vm.calls == ["query-block"]
    assert not vm.report.get("usb_detached")


@pytest.mark.parametrize("auto,responses,attempts", [
    (False, [], 1), (True, [], 0), (False, ["Node is in use", "still busy"], 3),
    (False, ["node not found"], 1)])
def test_usb_cleanup_observes_final_state_before_success(tmp_path, auto, responses, attempts):
    vm = usb_vm(tmp_path)
    vm.auto, vm.releases = auto, list(responses)
    with patch.object(host, "sleep"), patch.object(host, "save"):
        host.eject_usb(vm)
    assert vm.report["usb_detached"] and not vm.present and not vm.visible and not vm.node
    assert vm.calls.count("device_del") == 1 and vm.calls.count("blockdev-del") == attempts
    assert vm.report["usb_cleanup"]["attempts"] == attempts
    assert vm.report["usb_cleanup"]["operation"] == "released"


def test_usb_node_identity_and_stuck_backend_fail_closed(tmp_path):
    vm = usb_vm(tmp_path)
    call = vm.call
    vm.call = lambda name, **args: ([{"node-name": "wall", "file": "/unrelated", "ro": True, "drv": "raw"}]
                                    if name == "query-named-block-nodes" else call(name, **args))
    with patch.object(host, "save"), pytest.raises(RuntimeError):
        host.eject_usb(vm)
    assert "device_del" not in vm.calls and not vm.report.get("usb_detached")
    vm.call = call
    vm.releases = ["Node still in use"]
    with patch.object(host, "save"), patch.object(host, "sleep"), \
            patch.object(host, "monotonic", side_effect=[0, 1, 13]), pytest.raises(RuntimeError):
        host.eject_usb(vm)
    assert vm.node and not vm.report.get("usb_detached") and vm.calls.count("device_del") == 1


def test_qmp_failure_never_promotes_guest_success_or_leaks_monitor_text(tmp_path):
    vm = usb_vm(tmp_path)
    vm.releases = ["unknown error: /private-host-path"]
    vm.alive = Mock()
    (tmp_path / "ab.serial").write_bytes(b"MING_UI_eject!MING_UI_DONE!")
    with patch.object(host, "save"):
        assert host.observe(vm, "apply") is False
    assert vm.report["guest_unmount_ack"] and not vm.report.get("usb_detached")
    assert vm.report["usb_cleanup"]["failure"] == "qmp-error"
    assert "/private-host-path" not in str(vm.report)
    assert vm.calls.count("device_del") == 1 and vm.calls.count("blockdev-del") == 1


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
