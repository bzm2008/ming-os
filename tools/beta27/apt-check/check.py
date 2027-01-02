"""Exercise the shipping catalog provider and real APT, never Polkit or a user account."""
import hashlib
import json
import os
from pathlib import Path
import re
import runpy
import subprocess
import sys

OUT = Path("/tmp/ming-apt-check")
ASSETS = Path(__file__).resolve().parents[3] / "assets"
REMOVABLE = {"libreoffice", "vlc", "obs-studio", "gimp", "inkscape", "git"}
OPTIONAL = "steam-installer"


def run(*args, timeout=60, check=True, cwd=None):
    return subprocess.run(args, cwd=cwd, check=check, universal_newlines=True, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, stdin=subprocess.DEVNULL, timeout=timeout)


def require(condition, code):
    if not condition:
        raise ValueError(code)


def download(target, archive):
    metadata = run("apt-cache", "show", target).stdout
    digest = re.search(r"^SHA256: ([a-f0-9]{64})$", metadata, re.M)
    size = re.search(r"^Size: (\d+)$", metadata, re.M)
    require(digest and size, "missing_signed_metadata")
    archive.mkdir()
    # Use the same bounded retry policy as the shipping store control.
    # APT still verifies the dependency metadata and all acquired files.
    apt = ["apt-get", "-o", "Acquire::Retries=3", "-o", f"Dir::Cache::archives={archive}/", "-y",
           "--no-install-recommends", "--no-remove"]
    run(*apt, "--download-only", "--reinstall", "install", target, timeout=900)
    package = target.split("=")[0]
    deb, = archive.glob(f"{package}_*.deb")
    with deb.open("rb") as stream:
        actual = hashlib.file_digest(stream, "sha256").hexdigest()
    require(actual == digest[1] and deb.stat().st_size == int(size[1]), "archive_mismatch")
    return apt, {"status": "verified", "sha256": actual, "bytes": deb.stat().st_size,
                 "archives": len(list(archive.glob("*.deb")))}


def launch(package, tmp):
    user = "probe-" + package
    home = Path("/home") / user
    require(not home.exists(), "home_exists")
    run("useradd", "-m", "-U", "-s", "/usr/sbin/nologin", user)
    run("install", "-d", "-m700", "-o", user, "-g", user, home / "runtime")
    prefix = ["runuser", "-u", user, "--", "env", "-i", "PATH=/usr/bin:/bin",
              "LANG=C.UTF-8", f"USER={user}", f"HOME={home}", f"XDG_RUNTIME_DIR={home}/runtime"]
    if package in {"git", "python3"}:
        result = run(*prefix, package, "--version", cwd=home)
        require(result.stdout.startswith("git version " if package == "git" else "Python 3."),
                "version_command_failed")
        return {"status": "cli_ok", "version": result.stdout.strip(), "main_window": None}
    result = run(*prefix, "GITHUB_ACTIONS=true", "MING_APT_DISPOSABLE=1", "NO_AT_BRIDGE=1",
                 "xvfb-run", "-a", "-s", "-screen 0 1440x900x24 -nolisten tcp",
                 "dbus-run-session", "--", "python3", "-IB", tmp / "window.py", package,
                 timeout=90, cwd=home)
    line, = [line for line in result.stdout.splitlines() if line.startswith("MING_WINDOW ")]
    return json.loads(line.split(" ", 1)[1])


def uninstall(provider, control, item, before):
    name = item["app_id"]
    if name not in REMOVABLE or item["protected"] or control._is_protected(name):
        return {"status": "protected"}
    plan = run("apt-get", "-s", "--no-auto-remove", "remove", name).stdout
    removals = re.findall(r"^Remv (\S+)", plan, re.M)
    if removals != [name] or re.search(r"^(Inst|Purg|Conf) ", plan, re.M):
        return {"status": "blocked", "removals": removals}
    if before["installed"]:
        return {"status": "simulated_only_preinstalled"}
    run("apt-get", "-y", "--no-auto-remove", "remove", name, timeout=300)
    require(not provider.installed_state(name)["installed"], "still_installed")
    return {"status": "removed"}


def check_app(provider, control, tmp, report):
    name = report["app_id"]
    item, = [app for app in provider.search(name) if app["app_id"] == name]
    report["catalog"] = {k: item[k] for k in ("source_id", "name", "package_name", "protected",
                                             "desktop_ids", "enabled", "license")}
    require(item["package_name"] == name and item["enabled"] and item["install_method"] == "apt",
            "catalog_mismatch")
    report["stage"] = "candidate"
    policy = run("apt-cache", "policy", name).stdout
    report["policy"] = policy.strip()
    resolved = provider.resolve(name)
    target = resolved["apt_target"]
    report["candidate"] = resolved["resolved_version"]
    require(target == f"{name}={report['candidate']}", "candidate_mismatch")
    before = report["before"] = provider.installed_state(name)
    report["stage"] = "dependencies"
    plan = run("apt-get", "-s", "--no-remove", "--no-install-recommends", "install", target,
               check=False)
    ok = plan.returncode == 0 and not re.search(r"^Remv ", plan.stdout, re.M)
    report["dependencies"] = {"ok": ok, "changes": len(re.findall(r"^Inst ", plan.stdout, re.M)),
                              "foreign_arch": run("dpkg", "--print-foreign-architectures").stdout.split()}
    if not ok:
        report["dependencies"]["reason"] = (plan.stdout + plan.stderr)[-1100:]
    if name == OPTIONAL:
        report.update(status="optional_available" if ok else "optional_dependencies_unmet",
                      passed=None, stage="complete")
        return
    require(ok, "unsatisfied_dependencies")
    report["stage"] = "download"
    apt, report["download"] = download(target, tmp / name)
    report["stage"] = "install"
    if not before["installed"] or before["version"] != report["candidate"]:
        run(*apt, "--no-download", "install", target, timeout=900)
    state = provider.installed_state(name)
    report["install"] = dict(state, status="readback_failed")
    require(state["installed"] and state["version"] == report["candidate"]
            and state["architecture"] in ("amd64", "all"), "version_or_arch_mismatch")
    report["install"]["status"] = "already_installed" if before == state else "installed"
    report["stage"] = "launch"
    try:
        report["launch"] = launch(name, tmp)
    finally:
        report["stage"] = "uninstall"
        report["uninstall"] = uninstall(provider, control, item, before)
        require(not run("dpkg", "--audit").stdout.strip(), "dpkg_inconsistent")
        report["stage"] = "launch"
    require(report["launch"]["status"] in {"main_window", "cli_ok"}, "launch_unconfirmed")
    report["stage"] = "uninstall"
    require(report["uninstall"]["status"] != "blocked", "removal_unsafe")
    report.update(status="passed", passed=True, stage="complete")


def main(names):
    require(os.geteuid() == 0 and os.environ.get("GITHUB_ACTIONS") == "true"
            and os.environ.get("MING_APT_DISPOSABLE") == "1" and Path("/.dockerenv").is_file()
            and Path("/etc/debian_version").read_text().split(".")[0].strip() == "13"
            and names and set(names) <= REMOVABLE | {"python3", "firefox-esr", OPTIONAL},
            "requires_disposable_debian13")
    tmp = Path(os.environ["APT_CONFIG"]).parent
    control = runpy.run_path(str(ASSETS / "ming-store-control.py"))["StoreControl"]()
    provider = control.core.DebianAptProvider(ASSETS / "ming-store-catalog", appstream_paths=[])
    failed = False
    for name in names:
        print("Checking", name)
        report = {"app_id": name, "status": "failed", "stage": "catalog", "passed": False,
                  **{key: {"status": "not_run"} for key in ("download", "install", "launch", "uninstall")}}
        try:
            check_app(provider, control, tmp, report)
        except Exception as error:
            report["error"] = str(error)[:500]
            if isinstance(error, subprocess.CalledProcessError):
                report["detail"] = (error.stderr or error.stdout or "")[-900:]
            if name == OPTIONAL and report["stage"] == "candidate" and "Candidate: (none)" in report.get("policy", ""):
                report.update(status="optional_unavailable", passed=None)
            else:
                failed = True
        (OUT / f"{name}.json").write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n")
        print(name, report["status"], report["stage"], report["launch"]["status"])
    return int(failed)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
