#!/usr/bin/env python3
"""One vendor DEB in a new Debian 13 CI container. Never run on a workstation."""
import argparse
import json
import os
import pathlib
import pwd
import runpy
import shutil
import subprocess
import sys
import tempfile


HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parents[2]
APPS = ("wechat", "qq", "tencent-meeting")


def require(condition, code):
    if not condition:
        raise RuntimeError(code)


def fixture(*command, timeout=20):
    return subprocess.run(["runuser", "-u", "vendorfixture", "--", "env", "-i", *command],
                          check=True, timeout=timeout, stdout=subprocess.PIPE, stdin=subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL, universal_newlines=True, cwd="/tmp").stdout.strip()


def prepare():
    require(os.geteuid() == 0 and pathlib.Path("/.dockerenv").exists()
            and not pathlib.Path("/usr/bin/ming-shell").exists()
            and not pathlib.Path("/usr/share/ming-os/store/catalog").exists()
            and pathlib.Path("/etc/debian_version").read_text().strip().split(".")[0] == "13"
            and subprocess.check_output(["dpkg", "--print-architecture"]).strip() == b"amd64",
            "fresh_debian13_amd64_docker_required")
    user = pwd.getpwnam("vendorfixture")
    require(1000 <= user.pw_uid < 60000 and user.pw_dir == "/home/vendorfixture",
            "use_fresh_vendorfixture_account")
    runtime = pathlib.Path("/run/user") / str(user.pw_uid)
    runtime.mkdir(mode=0o700, parents=True, exist_ok=False)
    os.chown(runtime, user.pw_uid, user.pw_gid)
    env = ["PATH=/usr/local/bin:/usr/bin:/bin", "LANG=C.UTF-8", "HOME=" + user.pw_dir,
           "USER=vendorfixture", "LOGNAME=vendorfixture", "XDG_RUNTIME_DIR=" + str(runtime)]
    return user, env


def transaction(control, app, user, env, action, report):
    key = fixture(*env, action)
    with control._claim_request(user.pw_uid, key):
        reply = control._execute_request(user.pw_uid, user, action, key)
    failed = reply.get("refresh_failed", [])
    report[action] = {"state": reply["state"], "readback": reply["installed_state"],
                      "refresh_failed": failed}
    # The base Debian container has neither Ming Shell nor legacy launchers.
    require(reply["ok"] and reply["state"] in ("succeeded", "refresh_warning")
            and set(failed) <= {"desktop_shell", "dock_launchers"}
            and reply["installed_state"]["installed"] == (action == "install"),
            "transaction_failed_" + action)


def exercise(app, user, env, stage, report, write):
    for source in (HERE / "fixture_user.py", HERE / "check_session.py",
                   ROOT / "assets/ming-store.py", ROOT / "assets/ming-store-core.py"):
        shutil.copyfile(source, stage / source.name)
        (stage / source.name).chmod(0o644)
    (stage / "ming-store-catalog").mkdir(mode=0o755)
    catalog = stage / "ming-store-catalog/vendor-official.json"
    shutil.copyfile(ROOT / "assets/ming-store-catalog/vendor-official.json", catalog)
    catalog.chmod(0o644)
    stage.chmod(0o755)
    control = runpy.run_path(str(ROOT / "assets/ming-store-control.py"))["StoreControl"](
        catalog_root=catalog.parent)
    item = control.core.VendorOfficialProvider(catalog.parent).resolve(app)
    pkg = item["package_name"]
    report.update(package=pkg, version=item["version"], sha256=item["sha256"])
    require(not control._installed(pkg)["installed"], "already_installed")
    driver = ["/usr/bin/python3", "-IB", str(stage / "fixture_user.py"), app]
    try:
        transaction(control, app, user, env + driver, "install", report)
        write()
        raw = fixture(*env, "xvfb-run", "-a", "-s", "-screen 0 1366x768x24 -nolisten tcp",
                      "dbus-run-session", "--", *driver, "exercise", timeout=205)
        report["session"] = json.loads(raw.splitlines()[-1])
        write()
    finally:
        if control._installed(pkg)["installed"]:
            transaction(control, app, user, env + driver, "remove", report)
            report["desktop_removed"] = not (
                pathlib.Path("/usr/share/applications") / item["desktop_ids"][0]).exists()
            report["dpkg_clean"] = not subprocess.check_output(["dpkg", "--audit"], timeout=15).strip()
            write()
    require(report.get("desktop_removed") and report.get("dpkg_clean"), "incomplete_remove")
    require(report["session"]["ok"], "launch_cycle_failed")
    report["normal_exit_verified"] = all(report["session"][phase]["normal_exit"]
                                         for phase in ("first", "reopened"))
    report["launch_and_remove_verified"] = True
    require(report["normal_exit_verified"], "normal_exit_unverified")
    report["ok"] = True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--allow-disposable-install", action="store_true", required=True)
    parser.add_argument("--app", required=True, choices=APPS)
    parser.add_argument("--output", required=True, type=pathlib.Path)
    args = parser.parse_args()
    user, env = prepare()
    # Do not propagate CI credentials, proxy credentials or account variables
    # to apt, maintainer scripts, the X server or the application.
    os.environ.clear()
    os.environ.update(PATH="/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
                      HOME="/root", LANG="C.UTF-8", DEBIAN_FRONTEND="noninteractive")
    report = dict(schema="ming.store.vendor-disposable.v1", app=args.app, ok=False,
                  scope="Debian 13 Docker / Xvfb, Store post-authorization boundary",
                  real_login_tested=False, agreement_accepted=False, polkit_tested=False)
    args.output.parent.mkdir(parents=True, exist_ok=True)

    def write():
        args.output.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n")

    try:
        write()
        with tempfile.TemporaryDirectory(prefix="vendor27-", dir="/tmp") as directory:
            exercise(args.app, user, env, pathlib.Path(directory), report, write)
    except Exception as exc:
        report["error"] = getattr(exc, "state", type(exc).__name__)
        if type(exc) is RuntimeError:
            report["error"] = str(exc)
        elif isinstance(exc, subprocess.CalledProcessError):
            report["returncode"] = exc.returncode
    write()
    print(json.dumps(report, sort_keys=True))
    return int(not report["ok"])


if __name__ == "__main__":
    sys.exit(main())
