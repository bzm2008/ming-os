"""One failing synthetic DEB, strictly inside a new offline test container."""
import hashlib
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile


def check(ok, reason):
    if not ok:
        raise RuntimeError(reason)


def run(*args):
    result = subprocess.run(args, timeout=40, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, check=False, universal_newlines=True)
    check(result.returncode == 0, "fixture command")
    return result.stdout.strip()


def main():
    check(sys.flags.isolated and __debug__ and Path("/.dockerenv").is_file() and Path.cwd() == Path("/code")
          and os.environ.get("MING_APT27_DISPOSABLE") == "1" and os.geteuid() == 0
          and not os.environ.get("PKEXEC_UID") and set(os.listdir("/sys/class/net")) == {"lo"}
          and Path("/.ming-apt27-throwaway").read_bytes() == b"empty-container\n"
          and "VERSION_CODENAME=trixie" in Path("/etc/os-release").read_text(), "disposable trixie only")
    sys.path.insert(0, "/code/assets")
    import ming_apt_plan as preview
    care = runpy.run_path("/code/care/metrics.py")
    installer = runpy.run_path("/code/assets/ming-package-installer.py")["PackageInstaller"]()
    controller = runpy.run_path("/code/assets/ming-store-control.py")
    control = controller["StoreControl"]()
    packages = runpy.run_path("/code/assets/ming-store.py", run_name="store_probe")["_store_packages"]
    name = "ming-qa-clock-pending"
    ready = Path("/run/ming-qa-clock-ready")
    count = Path("/run/ming-qa-clock-count")
    remove_ok = Path("/run/ming-qa-clock-remove-allow")
    finish = Path("/run/ming-qa-clock-remove-count")
    config = Path("/etc/ming-qa-clock-pending.conf")
    db = Path("/var/lib/dpkg/status")
    check(not run("dpkg", "--audit") and name not in db.read_text()
          and not any(os.path.lexists(f) for f in (ready, count, remove_ok, finish, config)), "dirty test root")

    def state():
        return run("dpkg-query", "-W", "-f=${db:Status-Status}", name)

    with tempfile.TemporaryDirectory() as tmp:
        tree = Path(tmp) / "fixture"
        scripts = tree / "DEBIAN"
        scripts.mkdir(parents=True)
        (scripts / "control").write_text(
            "Package: ming-qa-clock-pending\nVersion: 2.1\nArchitecture: all\nInstalled-Size: 8\n"
            "Maintainer: QA <test@example.invalid>\nDescription: Isolated synthetic package\n")
        (scripts / "conffiles").write_text(str(config) + "\n")
        conf = tree / config.relative_to("/")
        conf.parent.mkdir()
        conf.write_bytes(b"fixture\n")
        post = scripts / "postinst"
        post.write_text("#!/bin/sh\nset -eu\nprintf x >> /run/ming-qa-clock-count\n"
                        "test -f /run/ming-qa-clock-ready || exit 27\n")
        post.chmod(0o755)
        removal = scripts / "postrm"
        removal.write_text("#!/bin/sh\nset -eu\nprintf r >> /run/ming-qa-clock-remove-count\n"
                           "test -f /run/ming-qa-clock-remove-allow || exit 28\n")
        removal.chmod(0o755)
        obj = Path(tmp) / "local.deb"
        run("dpkg-deb", "--build", str(tree), str(obj))
        check(preview.preview(str(obj), name, "2.1", local=True)["ok"], "preview")
        reply = installer.install(str(obj))
        check(not reply["ok"] and not reply["installed"] and reply["state"] == "configuration_pending"
              and reply["error_code"] == "E_PACKAGE_PENDING" and not reply["dependency_repair_attempted"],
              "pending classification")
        check(state() == "half-configured" and count.read_bytes() == b"x", "actual half configuration")
        pending = control._installed(name)
        check(pending["pending"] and not pending["installed"], "readback")
        before = hashlib.sha256(db.read_bytes()).hexdigest()
        check(name + "（配置中断）" in care["audit"]()[0], "health check")
        listing = packages()
        check(listing is not None and name not in listing
              and listing.pending[name]["state"] == "configuration_pending"
              and "配置中断" in listing.pending[name]["notice"], "pending Store readback")
        deny = preview.preview(str(obj), name, "2.1", local=True)
        check(not deny["ok"] and deny["code"] == "dpkg_broken" and count.read_bytes() == b"x"
              and hashlib.sha256(db.read_bytes()).hexdigest() == before, "implicit reconfiguration")
        try:
            control._verify_removed(name)
            raise AssertionError("partial package was reported removed")
        except controller["StoreControlError"] as exc:
            check(exc.state == "readback_failed", "removal check")
        # Harness-only repair of this one self-authored object, no product auto-repair.
        with ready.open("xb") as marker:
            marker.write(b"fixture\n")
        run("dpkg", "--configure", name)
        check(count.read_bytes() == b"xx" and not run("dpkg", "--audit")
              and control._installed(name)["installed"], "single fixture repair")
        listing = packages()
        check(listing is not None and listing[name]["installed"] and name not in listing.pending,
              "configured Store readback")
        config.write_bytes(b"preserve-this-adjustment\n")
        # Reproduce an interrupted postrm with no third-party code or user files.
        failed = subprocess.run(("dpkg", "--remove", name), timeout=40, stdin=subprocess.DEVNULL,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
        check(failed.returncode == 1 and finish.read_bytes() == b"r" and state() == "half-installed",
              "expected failed synthetic post-removal")
        before = hashlib.sha256(db.read_bytes()).hexdigest()
        check(name + "（卸载中断）" in care["audit"]()[0], "interrupted removal health check")
        listing = packages()
        check(listing is not None and name not in listing and "卸载中断" in listing.pending[name]["notice"]
              and control._installed(name)["pending"], "interrupted removal Store readback")
        try:
            control._verify_removed(name)
            raise AssertionError("postrm failure was reported removed")
        except controller["StoreControlError"] as exc:
            check(exc.state == "readback_failed", "interrupted removal check")
        deny = preview.preview(str(obj), name, "2.1", local=True)
        check(not deny["ok"] and deny["code"] == "dpkg_broken" and finish.read_bytes() == b"r"
              and count.read_bytes() == b"xx" and config.read_bytes() == b"preserve-this-adjustment\n"
              and hashlib.sha256(db.read_bytes()).hexdigest() == before, "implicit retry after postrm")
        # Only the harness supplies this marker, for its own single synthetic DEB.
        with remove_ok.open("xb") as marker:
            marker.write(b"approved\n")
        run("dpkg", "--remove", name)
        check(finish.read_bytes() == b"rr" and count.read_bytes() == b"xx", "one explicit removal retry")
        check(state() == "config-files" and not control._verify_removed(name)["installed"]
              and "pending" not in control._installed(name)
              and config.read_bytes() == b"preserve-this-adjustment\n" and not run("dpkg", "--audit"),
              "configuration preservation")
        listing = packages()
        check(listing is not None and name not in listing and name not in listing.pending,
              "config-files Store readback")
        print(json.dumps(dict(passed=True, synthetic=True, production=False, network="none",
                              store_observations=["pending", "installed", "removal-pending", "config-preserved"],
                              interrupted_removal_status="half-installed", removal_retry_blocked=True,
                              removal_health_identified=True, explicit_removal_count=2, automatic_retries=0,
                              gui_repair_tested=False, attempted_before_explicit_repair=1,
                              initial_status="half-configured", retry_rejected=True,
                              health_identified=True, read_only_check=True, explicit_fixture_recovery=True,
                              final_status="config-files", config_preserved=True, dpkg_audit_clean=True)))


if __name__ == "__main__":
    main()
