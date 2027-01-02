#!/usr/bin/env python3
"""Private Xvfb proof of the Settings native chooser and unprivileged OTA verifier."""
import argparse
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[3]
SETTINGS = ROOT / "assets/ming-settings.py"
sys.path.insert(0, str(ROOT / "tests"))
from test_offline_update2703 import BASE, PAYLOAD, fixture, generated_cli, load_bundle


def require_isolation():
    assert os.getuid() != 0 and os.getuid() == os.geteuid(), "run as an ordinary fixture user"
    assert os.environ.get("MING_DISPOSABLE_X11") == "1"
    assert os.environ.get("DBUS_SESSION_BUS_ADDRESS"), "use an isolated dbus-run-session"
    assert re.fullmatch(r":\d+(?:\.\d+)?", os.environ.get("DISPLAY", "")), "use xvfb-run"
    number = os.environ["DISPLAY"].split(".")[0].encode()
    xvfb = False
    for path in Path("/proc").glob("[0-9]*/cmdline"):
        try:
            arguments = path.read_bytes().split(b"\0")
        except OSError:
            continue
        if arguments and arguments[0].endswith(b"Xvfb") and number in arguments:
            xvfb = True
            break
    assert xvfb, "the display must belong to Xvfb"
    interfaces = {line.split(":", 1)[0].strip() for line in Path("/proc/net/dev").read_text().splitlines()[2:]}
    assert interfaces <= {"lo"}, "run in a network namespace containing only loopback"
    for tool in ("minisign", "jq", "bash", "import", "genisoimage"):
        assert shutil.which(tool), "missing dependency: " + tool


def sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def build_fixtures(private):
    secret, public = private / "test.key", private / "test.pub"
    canonical, detached = private / "canonical.json", private / "detached.minisig"
    subprocess.run(["minisign", "-G", "-W", "-s", secret, "-p", public], check=True, timeout=10)

    def sign(manifest):
        canonical.write_bytes(subprocess.check_output(["jq", "."], input=json.dumps(manifest).encode(), timeout=5))
        subprocess.run(["minisign", "-S", "-s", secret, "-m", canonical, "-x", detached,
                        "-t", manifest["trusted_comment"]], check=True, timeout=10)
        return detached.read_text()

    choices = private / "本地 更新目录"
    choices.mkdir()
    good = fixture(choices, signer=sign, notes="authentic")
    payload_bad = choices / "镜像 篡改.ming-ota"
    payload_bad.write_bytes(good.read_bytes().replace(PAYLOAD, b"X" + PAYLOAD[1:], 1))
    signature_bad = choices / "签名 篡改.ming-ota"
    signature_bad.write_bytes(good.read_bytes().replace(b"authentic", b"forged___", 1))
    assert all(sha256(path) != sha256(good) for path in (payload_bad, signature_bad))
    iso_contents = private / "iso-contents"
    iso_contents.mkdir()
    (iso_contents / "fixture.txt").write_text("Synthetic ISO; not bootable or installable.\n")
    ordinary = choices / "普通 镜像.iso"
    subprocess.run(["genisoimage", "-quiet", "-o", ordinary, iso_contents], check=True, timeout=15)
    disguised = choices / "普通 镜像.ming-ota"
    shutil.copyfile(ordinary, disguised)
    for path in choices.iterdir():
        path.chmod(0o444)
    return public, good, payload_bad, signature_bad, ordinary, disguised


def make_cli(private, public):
    # The actual generated CLI and bundle reader are used. Only the fixed
    # trust/version/staging locations are redirected; restrict the dispatcher
    # to its read-only scan path before the original program can run.
    version = private / "ming-version"
    version.write_text(BASE + "\n")
    staging = private / "staging"
    staging.mkdir()
    shell = generated_cli()
    replacements = {
        '"/etc/ming-update/ota-release.minisign.pub"': shlex.quote(str(public)),
        '"/usr/lib/ming-os/ming-ota-bundle.py"': shlex.quote(load_bundle().__file__),
        '"/var/lib/ming-update/ab-staging"': shlex.quote(str(staging)),
        "cat /etc/ming-version 2>/dev/null": "cat " + shlex.quote(str(version)) + " 2>/dev/null",
    }
    for old, new in replacements.items():
        assert shell.count(old) == 1, old
        shell = shell.replace(old, new, 1)
    guard = '[[ "$#" == 3 && "$1" == offline-scan && "$2" == --json ]] || exit 99\n'
    shell = shell.replace("set -euo pipefail\n", "set -euo pipefail\n" + guard, 1)
    cli = private / "scan-only-cli.sh"
    cli.write_text(shell)
    return cli, staging


def exercise(private, evidence, metrics):
    # Set all user storage to fresh paths before importing GTK or Settings.
    for key, suffix in (("HOME", "home"), ("XDG_CONFIG_HOME", "config"),
                        ("XDG_CACHE_HOME", "cache"), ("XDG_DATA_HOME", "data"),
                        ("XDG_STATE_HOME", "state"), ("XDG_RUNTIME_DIR", "runtime")):
        directory = private / suffix
        directory.mkdir(mode=0o700)
        os.environ[key] = str(directory)
    os.environ.update(GTK_USE_PORTAL="0", GSETTINGS_BACKEND="memory", GDK_BACKEND="x11")
    os.environ.pop("PKEXEC_UID", None)
    public, good, payload_bad, signature_bad, ordinary, disguised = build_fixtures(private)
    cli, staging = make_cli(private, public)
    choices = (good, payload_bad, signature_bad, ordinary, disguised)
    original = {path: sha256(path) for path in choices}
    metrics["fixture_base_version"] = BASE
    metrics["trust_public_sha256"] = sha256(public)
    metrics["uid"] = os.getuid()
    metrics["cases"] = []

    spec = importlib.util.spec_from_file_location("chooser2703_settings", SETTINGS)
    ui = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(ui)
    ui.Adw.init()
    app = ui.Adw.Application(application_id="os.ming.Tests.Chooser2703", flags=ui.Gio.ApplicationFlags.NON_UNIQUE)
    assert app.register(None)
    actual_runner = ui.run_hybrid_async
    scans = []
    unexpected = []

    def forbid(*args, **_kwargs):
        unexpected.append(repr(args)[:500])
        raise AssertionError("unexpected UI command")

    def read_status(argv, timeout, on_done):
        if argv not in (["ming-update", "status", "--json"], ["ming-update", "offline-status", "--json"]):
            return forbid(argv)
        # Idle status is synthetic. There is no installed OTA state or device.
        ui.GLib.idle_add(on_done, 0, "{}", "")

    def start_scan(argv, on_line, on_done):
        assert len(argv) == 4 and argv[:3] == ["/usr/local/bin/ming-update", "offline-scan", "--json"], argv
        assert Path(argv[3]) in choices and Path(argv[3]).parent == good.parent
        record = {"path": Path(argv[3]).name, "lines": []}
        scans.append(record)

        def line(message):
            record["lines"].append(message)
            on_line(message)

        def done(rc):
            record["rc"] = rc
            on_done(rc)

        return actual_runner(["bash", str(cli), *argv[1:]], on_line=line, on_done=done)

    ui.run_capture_async = read_status
    ui.run_hybrid_async = start_scan
    ui.run = ui.run_async = ui.run_task_async = forbid
    window = ui.MingSettings(app, "update")
    window.present()

    def pump_until(predicate, description, timeout=10):
        deadline = time.monotonic() + timeout
        context = ui.GLib.MainContext.default()
        while time.monotonic() < deadline:
            while context.pending():
                context.iteration(False)
            if predicate():
                return
            time.sleep(0.015)
        raise AssertionError("timeout: " + description)

    def settle():
        until = time.monotonic() + 0.25
        pump_until(lambda: time.monotonic() >= until, "render frame")

    def visible_dialog(kind):
        return next((w for w in ui.Gtk.Window.list_toplevels()
                     if isinstance(w, kind) and w.get_visible() and w.get_transient_for() == window), None)

    def capture(name):
        settle()
        subprocess.run(["import", "-window", "root", str(evidence / (name + ".png"))], check=True, timeout=10)

    def chooser():
        window.offline_choose_button.emit("clicked")
        assert window.offline_chooser and window.offline_chooser.get_visible()
        settle()
        metrics["visible_dialog_types"] = [type(x).__name__ for x in ui.Gtk.Window.list_toplevels() if x.get_visible()]
        pump_until(lambda: visible_dialog(ui.Gtk.FileChooserDialog), "mapped Gtk.FileChooserNative fallback")
        return visible_dialog(ui.Gtk.FileChooserDialog)

    def select(path, frame):
        number = len(scans)
        dialog = chooser()
        assert dialog.set_file(ui.Gio.File.new_for_path(str(path)))
        accept = dialog.get_widget_for_response(ui.Gtk.ResponseType.ACCEPT)
        pump_until(lambda: dialog.get_file() is not None
                   and dialog.get_file().get_path() == str(path)
                   and accept.get_sensitive(), "selected fixture in real chooser")
        capture(frame + "-chooser")
        accept.emit("clicked")
        pump_until(lambda: len(scans) == number + 1 and "rc" in scans[-1], "real CLI completed")
        pump_until(lambda: window.offline_choose_button.get_sensitive(), "Settings verified-state rendered")
        assert visible_dialog(ui.Gtk.FileChooserDialog) is None, "native chooser did not close"
        assert len(scans[-1]["lines"]) == 1, scans[-1]
        result = json.loads(scans[-1]["lines"][0])
        capture(frame + "-result")
        return scans[-1]["rc"], result

    try:
        settle()
        assert window.offline_choose_button.get_sensitive() and not window.offline_stage_button.get_sensitive()
        ancestor = window.offline_choose_button.get_parent()
        while ancestor is not None and not isinstance(ancestor, ui.Gtk.ScrolledWindow):
            ancestor = ancestor.get_parent()
        if ancestor is not None:
            vadjustment = ancestor.get_vadjustment()
            vadjustment.set_value(vadjustment.get_upper() - vadjustment.get_page_size())
            settle()
        dialog = chooser()
        dialog.get_widget_for_response(ui.Gtk.ResponseType.CANCEL).emit("clicked")
        pump_until(lambda: visible_dialog(ui.Gtk.FileChooserDialog) is None, "cancelled chooser closed")
        assert not scans and not window.offline_stage_button.get_sensitive()
        metrics["chooser_cancel_no_scan"] = True

        rc, result = select(good, "01-valid")
        assert rc == 0 and result["ok"] and result["signature_verified"] and result["space_ok"]
        assert result["bundle_sha256"] == original[good]
        assert window.offline_stage_button.get_sensitive()
        assert not window.offline_reboot_button.get_sensitive()
        assert window.offline_bundle_path == str(good)
        assert str(good) in window.offline_update_status.get_subtitle()
        metrics["cases"].append({"case": "signed_chooser", "scan_rc": rc, "signature_verified": True,
                                 "bundle_sha256": result["bundle_sha256"], "stage_button_enabled": True})

        window.offline_stage_button.emit("clicked")
        pump_until(lambda: visible_dialog(ui.Adw.MessageDialog), "actual installation confirmation")
        prompt = visible_dialog(ui.Adw.MessageDialog)
        assert prompt.get_default_response() == "cancel" and prompt.get_close_response() == "cancel"
        assert original[good][:16] in prompt.get_body()
        capture("02-confirmation")
        # Emitting a response directly does not run the close path in
        # AdwMessageDialog. Activate the actual visible cancel control.
        def descendants(node):
            yield node
            child = node.get_first_child()
            while child is not None:
                yield from descendants(child)
                child = child.get_next_sibling()
        cancel, = [button for button in descendants(prompt)
                   if isinstance(button, ui.Gtk.Button) and button.get_mapped()
                   and any(isinstance(label, ui.Gtk.Label) and label.get_text() == "取消"
                           for label in descendants(button))]
        assert cancel.get_sensitive()
        cancel.emit("clicked")
        pump_until(lambda: visible_dialog(ui.Adw.MessageDialog) is None, "cancelled confirmation closed")
        assert not unexpected and not window.offline_installing and window.offline_stage_button.get_sensitive()
        metrics["confirmation_cancel_no_privileged_request"] = True

        for frame, path, reason in (("03-payload-tampered", payload_bad, "payload_sha256_mismatch"),
                                     ("04-signature-tampered", signature_bad, "signature_invalid"),
                                     ("05-ordinary-iso-disguised", disguised, "scan_failed")):
            rc, result = select(path, frame)
            allowed_reasons = {reason, "unsafe_archive", "not_bundle"} if path == disguised else {reason}
            assert rc != 0 and not result["ok"] and result["reason"] in allowed_reasons, result
            assert not window.offline_stage_button.get_sensitive() and not window.offline_bundle_path
            metrics["cases"].append({"case": frame, "scan_rc": rc, "reason": result["reason"],
                                     "stage_button_enabled": False})

        # The actual chooser filters *.ming-ota. Verify the ordinary ISO with
        # its genuine extension through the same read-only CLI too.
        process = subprocess.run(["bash", cli, "offline-scan", "--json", ordinary],
                                 text=True, capture_output=True, timeout=10)
        result = json.loads(process.stdout)
        assert process.returncode != 0 and not result["ok"] and result["reason"] == "not_bundle", result
        metrics["cases"].append({"case": "ordinary_iso_direct_cli", "scan_rc": process.returncode,
                                 "reason": result["reason"]})
        assert not unexpected and all(sha256(path) == original[path] for path in choices)
        assert not list(staging.iterdir())
        metrics.update({"scan_requests": len(scans), "unexpected_ui_commands": unexpected,
                        "source_bytes_preserved": True, "empty_staging": True,
                        "privileged_install_attempts": 0, "passed": True})
    except BaseException:
        metrics.update({"scan_requests": len(scans), "unexpected_ui_commands": unexpected})
        capture("failure")
        raise
    finally:
        window.destroy()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("evidence", type=Path)
    args = parser.parse_args()
    require_isolation()
    evidence = args.evidence.resolve()
    evidence.mkdir(parents=True, exist_ok=True)
    assert not list(evidence.iterdir()), "evidence directory must be empty"
    metrics = {"passed": False, "scope": "real source GTK native chooser + generated unprivileged CLI; no installation"}
    try:
        with tempfile.TemporaryDirectory(prefix="ming-chooser2703-") as directory:
            exercise(Path(directory), evidence, metrics)
    finally:
        (evidence / "result.json").write_text(json.dumps(metrics, ensure_ascii=False, indent=2) + "\n")


if __name__ == "__main__":
    main()
