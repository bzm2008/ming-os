#!/usr/bin/env python3
"""Fetch for a private ephemeral rootfs, or exercise an offline KVM guest."""
import json
import os
import pathlib
import pwd
import runpy
import subprocess
import sys


HERE = pathlib.Path(__file__).resolve().parent
ASSETS = HERE.parents[2] / "assets"
DEB = pathlib.Path("/lab/qq.deb")
RESULT = pathlib.Path("/run/result.json")
LAB = runpy.run_path(str(HERE / "run_disposable.py"))
require = LAB["require"]


def fetch(item, core):
    require(pathlib.Path("/.dockerenv").is_file() and not DEB.exists(), "use_disposable_builder")
    downloader = core.SecureDownloader(
        opener=core.vendor_opener("qq"), max_bytes=item["download_size"], allowed_hosts={"qqdl.gtimg.cn"})
    result = downloader.download(item["download_url"], DEB, item["sha256"])
    require(result["ok"] and result["bytes"] == item["download_size"], "invalid_qq_deb")


def guest(item, control):
    require(os.getppid() == 1 and "ming.vendor27=qq" in pathlib.Path("/proc/cmdline").read_text().split()
            and {p.name for p in pathlib.Path("/sys/class/net").iterdir()} == {"lo"}
            and not pathlib.Path("/.dockerenv").exists(), "not_offline_kvm_fixture")
    user = pwd.getpwnam("vendorfixture")
    runtime = pathlib.Path("/run/user") / str(user.pw_uid)
    runtime.mkdir(parents=True, mode=0o700)
    os.chown(runtime, user.pw_uid, user.pw_gid)
    env = ["PATH=/usr/local/bin:/usr/bin:/bin", "LANG=C.UTF-8", "HOME=" + user.pw_dir,
           "USER=vendorfixture", "LOGNAME=vendorfixture", "XDG_RUNTIME_DIR=" + str(runtime)]
    driver = ["/usr/bin/python3", "-IB", str(HERE / "fixture_user.py"), "qq"]
    report = dict(schema="ming.store.vendor-kvm.v1", app="qq", ok=False, package=item["package_name"],
                  scope="offline Debian 13 KVM, checked DEB helper and Xvfb",
                  kernel=os.uname().release, network="none", user_unprivileged=user.pw_uid >= 1000,
                  polkit_tested=False, gtk_store_tested=False, real_login_tested=False,
                  version=item["version"], sha256=item["sha256"])

    def write():
        RESULT.write_text(json.dumps(report, sort_keys=True) + "\n")

    try:
        write()
        require(report["user_unprivileged"] and not control._installed(item["package_name"])["installed"],
                "bad_guest_identity")
        try:
            # Package bytes were fetched by the real Store downloader in the
            # disposable builder. The guest verifies the entire package again.
            key = LAB["fixture"](*env, *driver, "install")
            with control._claim_request(user.pw_uid, key):
                _, req = control._load_request(user.pw_uid, "install", key)
                require(req.provider == "vendor-official" and req.app_id == "qq"
                        and req.expected_version == item["version"], "wrong_request")
                report["install"] = control._install_checked_deb(
                    req, DEB, item["sha256"], item["package_name"], item["version"], "amd64")
            write()
            raw = LAB["fixture"](*env, "xvfb-run", "-a", "-s", "-screen 0 1366x768x24 -nolisten tcp",
                                 "dbus-run-session", "--", *driver, "exercise", timeout=205)
            report["session"] = json.loads(raw.splitlines()[-1])
            write()
        finally:
            if control._installed(item["package_name"])["installed"]:
                LAB["transaction"](control, "qq", user, env + driver, "remove", report)
                report["desktop_removed"] = not pathlib.Path("/usr/share/applications/qq.desktop").exists()
                report["dpkg_clean"] = not subprocess.check_output(["dpkg", "--audit"], timeout=15).strip()
                write()
        require(report.get("desktop_removed") and report.get("dpkg_clean"), "incomplete_remove")
        require(report["session"]["ok"], "launch_cycle_failed")
        phases = [report["session"][p] for p in ("first", "reopened")]
        report["normal_exit_verified"] = all(p["normal_exit"] for p in phases)
        report["renderer_restricted"] = all(p["renderer_restricted"] for p in phases)
        require(report["renderer_restricted"], "renderer_restrictions_unverified")
        require(report["normal_exit_verified"], "normal_exit_unverified")
        report["ok"] = True
    except Exception as exc:
        report["error"] = str(exc) if type(exc) is RuntimeError else getattr(exc, "state", type(exc).__name__)
    write()


if __name__ == "__main__":
    ctl = runpy.run_path(str(ASSETS / "ming-store-control.py"))["StoreControl"](
        catalog_root=ASSETS / "ming-store-catalog")
    qq = ctl.core.VendorOfficialProvider(ctl.catalog_root).resolve("qq")
    if sys.argv[1:] == ["fetch"]:
        fetch(qq, ctl.core)
    elif sys.argv[1:] == ["guest"]:
        guest(qq, ctl)
    else:
        raise SystemExit(2)
