"""Isolated v1 tar inputs and Settings callbacks. No devices, updater or key store."""
import ast
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import tarfile
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from test_offline_update_bundle import generated_cli, load_bundle

ROOT = Path(__file__).resolve().parents[1]
SETTINGS = ROOT / "assets/ming-settings.py"
BASE = "27.0.3"
NEXT = "27.0.3.1"
PAYLOAD = b"synthetic non-bootable payload"


def fixture(tmp_path, *, payload_first=False, signer=None, alternate=False, **overrides):
    manifest = dict(schema="ming.update.bundle.v1", base_version=BASE, version=NEXT,
                    build_id="27031-lab-abcdef012345-20270101T010101Z", update_type="major",
                    payload="test.iso", payload_size=len(PAYLOAD),
                    payload_sha256=hashlib.sha256(PAYLOAD).hexdigest(),
                    trusted_comment="Ming OS OTA isolated test")
    manifest.update(overrides)
    manifest["signature"] = signer(manifest) if signer else "placeholder, never used as real signature"
    path = tmp_path / ("另一个.ming-ota" if alternate else "离线 更新.ming-ota")
    entries = [("manifest.json", json.dumps(manifest).encode()), ("test.iso", PAYLOAD)]
    with tarfile.open(path, "w") as archive:
        for name, value in (reversed(entries) if payload_first else entries):
            member = tarfile.TarInfo(name)
            member.size = len(value)
            archive.addfile(member, io.BytesIO(value))
    return path


@pytest.mark.parametrize("payload_first", (True, False))
def test_whole_envelope_and_single_copy(tmp_path, monkeypatch, payload_first):
    tool = load_bundle()
    path = fixture(tmp_path, payload_first=payload_first)
    path.chmod(0o444)
    original = path.read_bytes()
    scan = tool.scan_bundle(path, BASE, staging=tmp_path)
    assert scan["signature_verified"] is False
    assert scan["bundle_sha256"] == hashlib.sha256(original).hexdigest()
    assert scan["staging_required_bytes"] == len(PAYLOAD) + 256 * 1024 ** 2
    assert scan["staging_device"] == scan["source_device"] == tmp_path.stat().st_dev
    target = tmp_path / ".offline-12345678.iso"
    target.touch(mode=0o600)
    args = dict(target=target, staging=tmp_path, expected=scan["bundle_sha256"])
    assert tool.scan_bundle(path, BASE, **args)["reason"] == "missing_confirmation"
    assert tool.scan_bundle(path, BASE, key="absent", **args)["reason"] == "signature_invalid"
    assert not target.read_bytes()
    # This test isolates only the file/capacity algorithm. Real detached
    # signatures run below, using a freshly generated key on a Linux host.
    monkeypatch.setattr(tool, "_verify", lambda *_: True)
    result = tool.scan_bundle(path, BASE, key="test", **args)
    assert result["ok"] and result["bundle_sha256"] == scan["bundle_sha256"]
    assert target.read_bytes() == PAYLOAD and path.read_bytes() == original
    assert set(tmp_path.iterdir()) == {target, path}


def test_space_rejection_swap_and_detach(tmp_path, monkeypatch):
    tool = load_bundle()
    path = fixture(tmp_path)
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    target = tmp_path / "private.iso"
    target.touch(mode=0o600)
    args = dict(key="test", target=target, staging=tmp_path, expected=digest)
    monkeypatch.setattr(tool, "_verify", lambda *_: True)
    with monkeypatch.context() as m:
        m.setattr(tool.os, "statvfs", lambda _: SimpleNamespace(f_bavail=tool.RESERVE, f_frsize=1))
        assert tool.scan_bundle(path, BASE, staging=tmp_path)["space_ok"] is False
        assert tool.scan_bundle(path, BASE, **args)["reason"] == "insufficient_space"
        assert target.stat().st_size == 0
    other = fixture(tmp_path, alternate=True, notes="different signed envelope, same ISO")
    assert tool.scan_bundle(other, BASE, **args)["reason"] == "bundle_changed"
    sizes = iter([4096, None])
    monkeypatch.setattr(tool, "_block_size", lambda _: next(sizes))
    assert tool.scan_bundle(path, BASE)["reason"] == "media_removed"


def test_mutation_during_verification_and_bad_architecture(tmp_path, monkeypatch):
    tool = load_bundle()
    assert tool.scan_bundle(fixture(tmp_path, architecture="arm64"), BASE)["reason"] == "invalid_manifest"
    path = fixture(tmp_path)
    def swap(*_):
        fixture(tmp_path, alternate=True).replace(path)
        return True
    monkeypatch.setattr(tool, "_verify", swap)
    assert tool.scan_bundle(path, BASE, key="test")["reason"] == "bundle_changed"
    assert tool.scan_bundle(tmp_path / "ordinary.iso", BASE)["reason"] == "not_bundle"
    with path.open("ab") as stream:
        stream.write(b"unexpected appended bytes")
    assert tool.scan_bundle(path, BASE)["reason"] == "unsafe_archive"


def test_shared_writer_takes_lock_before_cleanup_or_mount():
    stage = (ROOT / "assets/ming-ota-ab-stage.sh").read_text()
    assert (stage.index("flock -n 9") < stage.index('.status == "confirmed"')
            < stage.index("trap cleanup EXIT") < stage.index("mount -o loop,ro"))
    assert 'trap \'exit 130\' INT TERM HUP' in stage
    cli = generated_cli()
    body = cli[cli.index("offline_bundle_stage()"):cli.index("offline_bundle_receipt()")]
    assert body.index("flock -n 8") < body.index("mktemp --suffix") < body.index("trap ") < body.index("--target")
    assert "--extract" not in body and 'rm -f -- "$offline_private_iso"' in body
    assert body.index("offline_bundle_verify_signature") < body.index("ming-ota-ab-stage --iso")
    assert body.index("ming-ota-ab-stage --iso") < body.index("offline_bundle_receipt")


def ui_fixture():
    methods = {"on_offline_choose", "on_offline_scan", "on_offline_stage", "offline_update_error"}
    code = [n for n in ast.walk(ast.parse(SETTINGS.read_text())) if isinstance(n, ast.FunctionDef) and n.name in methods]
    app = Mock(offline_generation=0, offline_cancel=None, offline_installing=False, offline_chooser=None)
    controls = dict(Gtk=Mock(), Adw=Mock(), run_hybrid_async=Mock(), run_capture_async=Mock(),
                    run_task_async=Mock(), offline_bundle_candidates=Mock(), json=json, re=re)
    exec(compile(ast.Module(body=code, type_ignores=[]), str(SETTINGS), "exec"), controls)
    for name in methods - {"offline_update_error"}:
        setattr(app, name, controls[name].__get__(app))
    return app, SimpleNamespace(**controls)


def test_settings_chooser_scan_cancel_reselect_and_explicit_confirmation(tmp_path):
    view, ui = ui_fixture()
    path = str(fixture(tmp_path))
    dialog = ui.Gtk.FileChooserNative.new.return_value
    view.on_offline_choose(None)
    assert view.offline_chooser is dialog
    view.on_offline_choose(None)
    ui.Gtk.FileChooserNative.new.assert_called_once()
    choose = dialog.connect.call_args.args[1]
    choose(dialog, ui.Gtk.ResponseType.CANCEL)
    assert view.offline_chooser is None
    ui.run_hybrid_async.assert_not_called()
    dialog.get_file.return_value.get_path.return_value = path
    view.on_offline_choose(None)
    dialog.connect.call_args.args[1](dialog, ui.Gtk.ResponseType.ACCEPT)
    scanner = ui.run_hybrid_async.call_args
    assert scanner.args[0] == ["/usr/local/bin/ming-update", "offline-scan", "--json", path]
    payload = load_bundle().scan_bundle(path, BASE, staging=tmp_path)
    payload.update(signature_verified=True, space_ok=True)
    view.on_offline_scan(None)
    ui.run_hybrid_async.return_value.assert_called_once()
    scanner.kwargs["on_line"](json.dumps(payload))
    scanner.kwargs["on_done"](0)
    assert not view.offline_bundle_path
    for state in (dict(signature_verified=False), dict(space_ok=False), dict(path="changed"), {}):
        view.on_offline_scan(None, path)
        scan = ui.run_hybrid_async.call_args
        scan.kwargs["on_line"](json.dumps(dict(payload, **state)))
        scan.kwargs["on_done"](0)
        assert bool(view.offline_bundle_path) == (not state)
    view.on_offline_stage(None)
    prompt = ui.Adw.MessageDialog.return_value
    prompt.set_default_response.assert_called_with("cancel")
    respond = prompt.connect.call_args.args[1]
    respond(prompt, "cancel")
    ui.run_capture_async.assert_not_called()
    view.on_offline_stage(None)
    respond = prompt.connect.call_args.args[1]
    respond(prompt, "install")
    respond(prompt, "install")
    ui.run_capture_async.assert_called_once()
    install = ui.run_capture_async.call_args
    assert install.args[0] == ["/usr/bin/pkexec", "/usr/local/bin/ming-update", "offline-stage", "--json",
                               path, "--sha256", payload["bundle_sha256"]]
    install.kwargs["on_done"](126, "", "")
    assert not view.offline_installing and not view.offline_bundle_path
    view.offline_reboot_button.set_sensitive.assert_not_called()


@pytest.mark.skipif(not all(shutil.which(a) for a in ("minisign", "jq", "bash")), reason="needs Minisign and jq")
def test_real_signed_cli_comment_and_private_file(tmp_path):
    tool = load_bundle()
    secret, key = tmp_path / "synthetic.key", tmp_path / "synthetic.pub"
    subprocess.run(["minisign", "-G", "-W", "-s", secret, "-p", key], check=True, timeout=10)
    def sign(manifest, comment=None):
        canonical = tmp_path / "canonical"
        canonical.write_bytes(subprocess.check_output(["jq", "."], input=json.dumps(manifest).encode(), timeout=5))
        sig = tmp_path / "detached"
        subprocess.run(["minisign", "-S", "-s", secret, "-m", canonical, "-x", sig,
                        "-t", comment or manifest["trusted_comment"]], check=True, timeout=10)
        return sig.read_text()
    path = fixture(tmp_path, signer=sign)
    shell = generated_cli().replace('"/etc/ming-update/ota-release.minisign.pub"', shlex.quote(str(key)))
    shell = shell.replace('"/usr/lib/ming-os/ming-ota-bundle.py"', shlex.quote(tool.__file__))
    shell = shell.replace('"/var/lib/ming-update/ab-staging"', shlex.quote(str(tmp_path)))
    shell = shell.replace('case "${1:-help}" in', 'current_version() { echo 27.0.3; }\ncase "${1:-help}" in')
    executable = tmp_path / "cli.sh"
    executable.write_text(shell)
    scan = json.loads(subprocess.check_output(["bash", executable, "offline-scan", "--json", path], timeout=10))
    assert scan["signature_verified"] and scan["ok"]
    target = tmp_path / "staging.iso"
    target.touch(mode=0o600)
    result = tool.scan_bundle(path, BASE, key=key, target=target, expected=scan["bundle_sha256"], staging=tmp_path)
    assert result["ok"] and target.read_bytes() == PAYLOAD
    wrong = fixture(tmp_path, alternate=True, signer=lambda m: sign(m, "Ming OS OTA another release"))
    assert tool.scan_bundle(wrong, BASE, key=key)["reason"] == "signature_invalid"


@pytest.mark.skipif(not os.environ.get("DISPLAY") or not importlib.util.find_spec("gi"),
                    reason="needs GTK4, Adw and a disposable display")
def test_native_update_page_cancel_and_retry(tmp_path, monkeypatch):
    """Real GTK controls and dialog. Fake file choice and updater, never elevate."""
    spec = importlib.util.spec_from_file_location("offline2703_native", SETTINGS)
    ui = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(ui)
    ui.Adw.init()
    app = ui.Adw.Application(application_id="os.ming.Tests.Offline2703", flags=ui.Gio.ApplicationFlags.NON_UNIQUE)
    assert app.register(None)
    requests = []
    def read(argv, timeout, on_done):
        if argv[0] == "/usr/bin/pkexec":
            requests.append((argv, on_done))
        else:
            assert argv[1] in ("status", "offline-status")
            on_done(0, "{}", "")
    monkeypatch.setattr(ui, "run_capture_async", read)
    monkeypatch.setattr(ui, "run", Mock(side_effect=AssertionError("unexpected command")))
    monkeypatch.setattr(ui, "run_hybrid_async", Mock())
    window = ui.MingSettings(app, "update")
    window.present()
    def pump():
        loop = ui.GLib.MainLoop()
        ui.GLib.timeout_add(100, loop.quit)
        loop.run()
    try:
        pump()
        assert window.offline_choose_button.get_sensitive() and not window.offline_stage_button.get_sensitive()
        path = fixture(tmp_path)
        window.on_offline_scan(None, str(path))
        assert window.offline_scan_button.get_label() == "取消验证"
        scan = ui.run_hybrid_async.call_args
        result = load_bundle().scan_bundle(path, BASE, staging=tmp_path)
        result.update(signature_verified=True, space_ok=True)
        scan.kwargs["on_line"](json.dumps(result))
        scan.kwargs["on_done"](0)
        assert window.offline_stage_button.get_sensitive()
        assert str(path) in window.offline_update_status.get_subtitle()
        for action in ("cancel", "install"):
            window.offline_stage_button.emit("clicked")
            pump()
            prompt = next(w for w in ui.Gtk.Window.list_toplevels()
                          if isinstance(w, ui.Adw.MessageDialog) and w.get_visible() and w.get_transient_for() == window)
            assert prompt.get_default_response() == "cancel"
            prompt.response(action)
            pump()
            assert len(requests) == int(action == "install")
        requests[0][1](0, json.dumps(dict(result, status="staged")), "")
        assert window.offline_reboot_button.get_sensitive() and not window.offline_stage_button.get_sensitive()
        assert len(requests) == 1
    finally:
        window.destroy()
