#!/usr/bin/env python3
"""Test only the original, bundled fixture. No third-party Windows software."""
import hashlib
import json
import os
from pathlib import Path
import pwd
import subprocess
import sys
import time


TOOL = "/usr/local/bin/ming-wine-installer"
TITLE = "^Ming QA 27 Windows Sample$"
REPORT = {"ok": False, "scope": "synthetic x64 MSI and EXE, Debian 13, Xvfb", "step": "preflight"}


def run(*args, timeout=30, check=True):
    return subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
                          timeout=timeout, check=check, universal_newlines=True).stdout.strip()


def require(condition, reason):
    if not condition:
        raise RuntimeError(reason)


def manager(*args, timeout=40):
    reply = json.loads(run(TOOL, *args, timeout=timeout, check=False))
    REPORT["state"] = reply.get("state")
    if not reply.get("ok"):
        if reply.get("state") == "validation_failed":
            REPORT["validation"] = str(reply.get("error", ""))[:100]
        raise RuntimeError("manager_rejected")
    return reply


def visible():
    return run("xdotool", "search", "--onlyvisible", "--name", TITLE, check=False).splitlines()


def launch(desktop, phase):
    REPORT["step"] = phase
    require(not visible(), "already_visible")
    start = time.monotonic()
    run("gio", "launch", str(desktop))
    while not visible() and time.monotonic() - start < 45:
        time.sleep(.25)
    windows = visible()
    require(len(windows) == 1, "window_absent")
    REPORT[phase + "_ms"] = int((time.monotonic() - start) * 1000)
    time.sleep(4)
    require(visible() == windows, "unstable_window")
    run("wmctrl", "-i", "-c", hex(int(windows[0])))
    for _ in range(40):
        if not visible():
            break
        time.sleep(.25)
    require(not visible(), "window_did_not_close")


def test():
    require(os.getuid() >= 1000 and pwd.getpwuid(os.getuid()).pw_name == "vendorfixture"
            and Path("/.dockerenv").exists() and set(os.listdir("/sys/class/net")) == {"lo"}, "wrong_environment")
    root = Path.home()
    exe, msi = root / "MingSample.exe", root / "Ming Sample.msi"
    REPORT["wine"] = manager("runtime").get("version")
    identities = {}
    for kind, path in (("exe", exe), ("msi", msi)):
        REPORT["step"] = "inspect_" + kind
        probe = manager("inspect", str(path))
        require(probe["kind"] == kind and probe["architecture"] == "win64"
                and hashlib.sha256(path.read_bytes()).hexdigest() == probe["sha256"], "identity_mismatch")
        REPORT[kind + "_sha256"] = probe["sha256"]
        identities[kind] = probe["identity"]
    REPORT["step"] = "portable"
    portable = manager("portable", str(exe), "--reviewed", identities["exe"])
    direct = Path(portable["desktop_file"])
    portable_prefix = Path(portable["prefix"])
    require(portable["metadata"]["portable"] and not visible() and direct.is_file()
            and Path(portable["metadata"]["launch_target"]).read_bytes() == exe.read_bytes(),
            "portable_copy_or_unexpected_launch")
    launch(direct, "portable_first")
    launch(direct, "portable_reopened")
    REPORT["step"] = "portable_uninstall"
    manager("uninstall", portable["app_id"])
    require(not direct.exists() and not portable_prefix.exists() and exe.is_file(), "portable_remove")
    REPORT["portable_verified"] = True
    REPORT["step"] = "install"
    result = manager("install", str(msi), "--reviewed", identities["msi"], timeout=135)
    target, desktop = Path(result["metadata"]["launch_target"]), Path(result["desktop_file"])
    prefix = Path(result["prefix"])
    require(prefix != portable_prefix and target.is_file() and prefix in target.parents and desktop.is_file()
            and target.read_bytes() == exe.read_bytes(), "missing_entry_or_changed_program")
    REPORT["installed_exe_verified"] = True
    REPORT["private_prefix"] = prefix.stat().st_mode & 0o077 == 0
    require(REPORT["private_prefix"], "prefix_permissions")
    state = prefix / "drive_c" / "MingQA-state.txt"
    state.write_text("fixture only")
    launch(desktop, "first")
    launch(desktop, "reopened")
    REPORT["step"] = "uninstall"
    removed = manager("uninstall", result["app_id"], timeout=115)
    saved = Path(removed["recovery"]) / "prefix/drive_c/MingQA-state.txt"
    require(not desktop.exists() and not prefix.exists() and saved.read_text() == "fixture only"
            and not (root / ".wine").exists(), "cleanup_or_data_loss")
    REPORT.update(ok=True, step="complete", user_data_recoverable=True, default_prefix_untouched=True)


if __name__ == "__main__":
    wm = subprocess.Popen(["openbox"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        test()
    except (OSError, ValueError, KeyError, RuntimeError, subprocess.SubprocessError) as exc:
        REPORT["error"] = str(exc) if type(exc) is RuntimeError else type(exc).__name__
    finally:
        wm.terminate()
    print(json.dumps(REPORT, ensure_ascii=False))
    sys.exit(int(not REPORT["ok"]))
