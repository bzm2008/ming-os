"""One run inside the pinned 26.4.5 Preview disposable overlay only."""
import hashlib
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
import threading
import time
import traceback

VERSION = "26.4.5-preview.1"
COMMIT = "e6c822a4c3d22cc04e50b9d8caba402d70862846"
LAB = Path("/var/lib/ming-legacy-clock-lab")
HELPER = "/usr/local/sbin/ming-time-sync"
DISPATCH = "/etc/NetworkManager/dispatcher.d/90-ming-time-sync"
DEVICE = "/usr/local/bin/ming-device-control"
SETTINGS = "/usr/local/bin/ming-settings"
TASKBAR = "/usr/local/bin/ming-taskbar"
PINS = {
    TASKBAR: "2aa85d627d4e7858cd54bc9cbe5257936bea5df022030bd54f4db1125e1acf76",
    HELPER: "e7d1cd1a2be4a83a5d12af2c03440216259a98466d0aa0b88e73b5c24b977dd7",
    DISPATCH: "35b35b87df72fe506ffca4a7fc920478f50420d0a9b63e5775bc6be81888e227",
    DEVICE: "e8a318355e61170b7bf562c8d71b21b0b508c484fcab56ae1e8506baeb8fb6ab",
    SETTINGS: "a82cada31611a2fd2fd101765e11e53237f73f7df1d52860778b32eb02a541a7",
}
SERVICE = "systemd-timesyncd.service"
ENV = {"LANG": "C.UTF-8", "PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "DEBIAN_FRONTEND": "noninteractive"}


def check(value):
    if not value:
        raise RuntimeError("unexpected legacy fixture or measurement")


def identity(build, version, slot):
    check(version == build["version"] == VERSION and slot == "A"
          and build["source_commit"] == COMMIT and build["iso_sha256"] is None
          and re.fullmatch(r"2645-preview1-" + COMMIT[:12] + r"-\d{8}T\d{6}Z", build["build_id"]))


def run(*args, timeout=15, ok=True):
    result = subprocess.run(args, cwd="/", env=ENV, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL, text=True, timeout=timeout, check=ok)
    return result.stdout.strip() if ok else result.returncode


def guard():
    dmi = Path("/sys/class/dmi/id")
    check((dmi / "sys_vendor").read_text().strip() == "QEMU"
          and (dmi / "product_name").read_text().strip() == "MingQALegacyClock"
          and not Path("/run/live/medium").exists()
          and set(os.listdir("/sys/class/net")) in ({"lo"}, {"lo", "clocklab0"})
          and re.fullmatch(r"/dev/vda\d+", run("findmnt", "-nro", "SOURCE", "-T", "/")))
    identity(json.loads(Path("/etc/ming-os-build.json").read_bytes()),
             Path("/etc/ming-version").read_text().strip(), Path("/etc/ming-ota-slot").read_text().strip())


def prop(name):
    return run("timedatectl", "show", "-p", name, "--value")


def status():
    return json.loads(run("runuser", "-u", "nobody", "--", HELPER, "status", "--json"))


def user_select(automatic):
    # Only the test driver simulates a user's explicit choice.
    run("timedatectl", "set-ntp", "true" if automatic else "false")
    for _ in range(25):
        if prop("NTP") == ("yes" if automatic else "no"):
            return
        time.sleep(.2)
    raise RuntimeError("cannot confirm automatic time selection")


def experiment(report, ntp):
    zone = prop("Timezone")
    initial = status()
    # "systemctl show" can return a nonzero status for an absent unit.
    absent = not (Path("/usr/lib/systemd/system") / SERVICE).is_file()
    if absent:
        check(not os.path.lexists(Path("/etc/systemd/system") / SERVICE)
              and not os.path.lexists(Path("/run/systemd/system") / SERVICE))
    report.update(provider_missing=absent, can_ntp=prop("CanNTP") == "yes",
                  initial_automatic=prop("NTP") == "yes", offline=initial["network"] == "offline")
    check(report["offline"] and bool(zone) and report["can_ntp"] != absent)
    # Original helper + original dispatcher, with the only reachable peer silent.
    report["phase"] = "before"
    if not absent:
        user_select(False)
    run("nmcli", "connection", "add", "type", "dummy", "ifname", "clocklab0", "con-name", "legacy-lab",
        "ipv4.method", "manual", "ipv4.addresses", ntp.ADDRESS + "/24", "ipv6.method", "disabled",
        "connection.autoconnect", "no")
    run("nmcli", "connection", "up", "legacy-lab", timeout=30)
    run("nm-online", "-q", "-t", "10")
    guard()
    time.sleep(3)
    report["legacy_reenabled"] = prop("NTP") == "yes"
    report["legacy_synced"] = status()["synchronized"]
    if absent:
        run("flock", "-w", "15", "/run/ming-time-sync.lock", "true", timeout=18)
        report["legacy_retry_failed"] = run(HELPER, "sync", ok=False, timeout=35) != 0
        check(report["legacy_retry_failed"])
    else:
        check(report["legacy_reenabled"])
    run("nmcli", "connection", "down", "legacy-lab")
    # Do not replace either helper until any original event has returned.
    run("flock", "-w", "65", "/run/ming-time-sync.lock", "true", timeout=70)
    report["phase"] = "install"
    for target, source in ((HELPER, "adapter.py"), (DISPATCH, "network")):
        run("install", "-m", "755", str(LAB / source), target)
    if absent:
        check(status()["state"] == "failed")
        # Explicit opt-in in this disposable fixture only. No provider installation
        # in the event handler, no action on disabled, masked or foreign providers.
        deb = str(LAB / "provider.deb")
        check(run("dpkg-deb", "-f", deb, "Package") == "systemd-timesyncd"
              and run("dpkg-deb", "-f", deb, "Architecture") == "amd64")
        report["provider_same_version"] = (run("dpkg-deb", "-f", deb, "Version")
                                           == run("dpkg-query", "-W", "-f=${Version}", "systemd"))
        # dpkg enforces the Debian package dependencies. Never force a mismatch.
        run("dpkg", "-i", deb, timeout=60)
        run("systemctl", "daemon-reload")
        run("systemctl", "restart", "systemd-timedated")
    check(prop("CanNTP") == "yes")
    report["phase"] = "manual"
    user_select(False)
    run("nmcli", "connection", "up", "legacy-lab", timeout=30)
    run(DISPATCH, "clocklab0", "up")
    run("systemctl", "start", "ming-clock-check.service")
    current = status()
    check(current["state"] == "failed" and current["network"] == "online"
          and not current["automatic"] and "手动" in current["error"]
          and run(HELPER, "sync", ok=False) == 1 and prop("NTP") == "no")
    report["manual_preserved"] = True
    run("nmcli", "connection", "down", "legacy-lab")
    report["phase"] = "offline"
    user_select(True)
    start = time.monotonic()
    run(HELPER, "event")
    report["offline_ms"] = int((time.monotonic() - start) * 1000)
    check(report["offline_ms"] < 5000 and status()["state"] == "waiting_network")
    report["phase"] = "reconnect"
    run("nmcli", "connection", "up", "legacy-lab", timeout=30)
    guard()
    seen, done = [], threading.Event()
    # Advance the synthetic test source. Only timesyncd adjusts this guest.
    baseline, start = time.time() + 90, time.monotonic()
    now = lambda: baseline + (time.monotonic() - start)
    report["initial_error_s"] = round(abs(now() - time.time()), 3)
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.bind((ntp.ADDRESS, 123))
        thread = threading.Thread(target=ntp.serve, args=(sock, now, done, seen), daemon=True)
        thread.start()
        try:
            while time.monotonic() - start < 60:
                sample = status()
                if sample["synchronized"] and seen:
                    break
                time.sleep(.5)
            report.update(seconds=round(time.monotonic() - start, 2), received=len(seen),
                          final_error_s=round(abs(now() - time.time()), 3),
                          zone_preserved=prop("Timezone") == zone,
                          source_local=sample["source"] == ntp.ADDRESS)
            check(sample["state"] == "synced" and sample["synchronized"] and seen
                  and report["initial_error_s"] > 85 and report["final_error_s"] <= 2
                  and report["seconds"] <= 60 and report["source_local"] and report["zone_preserved"])
        finally:
            done.set()
            thread.join(2)
    report["phase"] = "complete"
    report["passed"] = True


def main():
    check(os.geteuid() == 0 and Path(__file__) == LAB / "guest.py")
    guard()
    check(set(os.listdir("/sys/class/net")) == {"lo"} and not (LAB / "result.json").exists())
    sys.path.insert(0, str(LAB))
    import time_guest
    report = {"passed": False, "phase": "identity"}
    try:
        check(all(hashlib.sha256(Path(p).read_bytes()).hexdigest() == h for p, h in PINS.items()))
        experiment(report, time_guest)
    except Exception as exc:
        if isinstance(exc, (subprocess.CalledProcessError, subprocess.TimeoutExpired)):
            report["command"] = Path(exc.cmd[0]).name
            report["exit_code"] = getattr(exc, "returncode", -1)
        report.update(exception=type(exc).__name__,
                      lines=[f.lineno for f in traceback.extract_tb(exc.__traceback__) if f.filename == __file__])
    (LAB / "result.json").write_text(json.dumps(report))
    os.sync()
    run("systemctl", "--no-block", "poweroff")


if __name__ == "__main__":
    main()
