"""AppImage placement proof for the marked, NIC-free disposable storage VM.

The host compiles the project's own extraction test runtime. Only two
synthetic AppImages and this probe enter the already installed guest. This
does not exercise an upstream FUSE runtime or verify a third-party publisher.
"""
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import runpy
import stat
import subprocess
import sys
import tempfile
import time

QA = Path("/usr/lib/ming-os")
LIB = Path("/usr/local/lib/ming-os")
HOME = Path("/home/mingtester")
WORK = HOME / ".ming-qa-storage"
PROBE = QA / "storage-app-probe.py"
IMAGES = tuple(QA / f"storage-version{i}.AppImage" for i in (1, 2))
MOUNTS = {"joined": "extra", "cut": "cut", "returned": "rejoined"}
STATE = WORK / "appimage-cut.json"
PREFERENCES = WORK / "appimage-user-state"
INSTALLER = "/usr/local/bin/ming-appimage-installer"
APPSTATE = b"owned by the disposable test account\n"
NOEXEC = getattr(os, "ST_NOEXEC", 8)


def check(condition):
    if not condition:
        raise RuntimeError("unexpected storage application state")


def fixture_files(work):
    """Return an isolated guest file map. Never install, execute or mount on the host."""
    check(os.environ.get("CI") == os.environ.get("GITHUB_ACTIONS") == "true"
          and work.parent == Path("/tmp") and work.resolve(strict=True) == work
          and re.fullmatch("ming27-[a-z0-9_]{8}", work.name)
          and work.is_dir() and work.stat().st_uid == os.geteuid() and not work.stat().st_mode & 0o077)
    source = Path(__file__).resolve().parents[1] / "qa/appimage27"
    helpers = runpy.run_path(str(source / "guest.py"))
    env = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C.UTF-8"}
    files = {str(PROBE): Path(__file__).read_bytes()}
    with tempfile.TemporaryDirectory(dir=work) as scratch:
        root = Path(scratch)
        runtime = root / "runtime"
        helpers["execute"](["cc", "-O2", "-Wall", "-Wextra", source / "runtime.c", "-o", runtime], env)
        for number, path in enumerate(IMAGES, 1):
            image = helpers["build_fixture"](root, runtime, f"version{number}", env)
            data = image.read_bytes()
            check(4096 < len(data) < 1024**2 and data[8:11] == b"AI\x02")
            files[str(path)] = data
    check(files[str(IMAGES[0])] != files[str(IMAGES[1])])
    return files


def digest(path):
    check(path.resolve(strict=True) == path and path.is_file() and path.stat().st_size < 1024**2)
    return hashlib.sha256(path.read_bytes()).hexdigest()


def call(*args, accepted=False):
    result = subprocess.run([INSTALLER, *map(str, args)], timeout=20, stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    check(result.returncode == (0 if accepted else 2) and len(result.stdout) < 65536)
    record = json.loads(result.stdout)
    check(record["ok"] is accepted)
    return record


def launched(desktop, stage, number):
    marker = WORK / ("launch-" + stage)
    check(not os.path.lexists(marker))
    subprocess.run(["/usr/bin/gio", "launch", desktop], env=dict(os.environ, MING_QA_RESULT=str(marker)),
                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                   timeout=22, check=True)
    deadline = time.monotonic() + 12
    while time.monotonic() < deadline:
        if marker.is_file() and marker.read_text().splitlines() in (
                [f"version{number}", "direct"], [f"version{number}", "extract-and-run"]):
            return
        time.sleep(.1)
    raise RuntimeError("desktop fixture did not start")


def guard(phase):
    check(phase in (*MOUNTS, "absent") and sys.flags.isolated and sys.dont_write_bytecode)
    check(Path("/sys/class/dmi/id/product_name").read_text().strip() == "MingQAStorage"
          and Path("/sys/class/dmi/id/sys_vendor").read_text().strip() == "QEMU"
          and set(os.listdir("/sys/class/net")) == {"lo"} and not Path("/run/live/medium").exists()
          and Path("/etc/ming-ota-slot").read_text().strip() == "A")
    check(os.getuid() == os.geteuid() >= 1000 and pwd.getpwuid(os.getuid()).pw_name == "mingtester"
          and Path.home() == HOME and WORK.resolve(strict=True) == WORK and WORK.stat().st_uid == os.getuid())
    for file in (*IMAGES, PROBE, QA / "qa-fixture.json", LIB / "ming_appimage_storage.py"):
        check(file.resolve(strict=True) == file and file.is_file() and file.stat().st_uid == 0
              and not file.stat().st_mode & 0o022)
    fixture = json.loads((QA / "qa-fixture.json").read_bytes())
    receipt = json.loads(Path("/etc/ming-os-build.json").read_bytes())
    check(receipt["build_id"] == fixture["build"] and receipt["profile"] == "release-candidate"
          and receipt["version"] == fixture["version"] == ("27.0.1" if HOME.name == "ming" else "27.0.0")
          and receipt["source_commit"] == fixture["commit"] and receipt["architecture"] == "amd64")
    uuid = fixture["data"]
    check(re.fullmatch("[a-f0-9-]{36}", uuid))
    link = Path("/dev/disk/by-uuid") / uuid
    if phase == "absent":
        check(not link.exists())
        return None
    root = Path("/mnt") / MOUNTS[phase] / "Library"
    check(root.resolve(strict=True) == root and root.stat().st_uid == os.getuid()
          and root.stat().st_dev not in (HOME.stat().st_dev, Path("/").stat().st_dev)
          and link.is_block_device() and link.stat().st_rdev == root.stat().st_dev)
    flags = os.statvfs(root).f_flag
    check(flags & os.ST_NOSUID and flags & getattr(os, "ST_NODEV", 4)
          and bool(flags & NOEXEC) == (phase == "joined"))
    source = link.resolve(strict=True)
    check(re.fullmatch("/dev/(sd|vd)[a-z]+", str(source)))
    mounted = subprocess.check_output(["/usr/bin/findmnt", "-rn", "--target", str(root),
                                      "-o", "SOURCE,FSTYPE,TARGET"], universal_newlines=True, timeout=4)
    check(mounted.strip().split() == [str(source), "ext4", str(root.parent)])
    return root, uuid, str(source)


def mount_measurement(root, uid, source):
    return dict(app_home_dev=HOME.stat().st_dev, app_disk_dev=root.stat().st_dev,
                app_uuid_sha256=hashlib.sha256(uid.encode()).hexdigest(),
                app_source_sha256=hashlib.sha256(source.encode()).hexdigest())


def available(root):
    fs = os.statvfs(root)
    return fs.f_bavail * (fs.f_frsize or fs.f_bsize)


def watermark_probe(root, preview, app_id):
    # On this private ext4 test volume only, reserve unwritten extents on
    # an anonymous file. Keep the 10% margin. No zero fill, existing file
    # change, physical device operation or persistent allocation.
    fs = os.statvfs(root)
    block = fs.f_frsize or fs.f_bsize
    reserve = max(512 * 1024**2, (fs.f_blocks - fs.f_bfree + fs.f_bavail) * block // 10)
    length = available(root) - reserve
    check(0 < length < 24 * 1024**3)
    with tempfile.TemporaryFile(dir=root) as stream:
        fd = stream.fileno()
        subprocess.run(["/usr/bin/fallocate", "--length", str(length), f"/proc/self/fd/{fd}"],
                       check=True, timeout=18, pass_fds=(fd,), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        check(available(root) <= reserve)
        if HOME.name == "ming":
            import ming_storage_routes as routes
            for purpose in ("cache", "packages", "applications", "downloads"):
                check(routes.route(HOME, purpose) is None)
            # A failed allocation is measured separately from policy refusal.
            # Request more than the entire guest filesystem's free space;
            # never write zeroes, use a real device, or persist a filler.
            stats = os.fstatvfs(fd)
            check(os.fstat(fd).st_dev == root.stat().st_dev and os.fstat(fd).st_nlink == 0)
            unavailable = length + (stats.f_bfree + 1024) * block
            refused = subprocess.run(["/usr/bin/fallocate", "--length", str(unavailable), f"/proc/self/fd/{fd}"],
                                     timeout=18, pass_fds=(fd,), stdout=subprocess.DEVNULL,
                                     stderr=subprocess.PIPE, env={"LC_ALL":"C"})
            check(refused.returncode != 0 and b"No space left on device" in refused.stderr)
        result = call("upgrade", "--sha256", preview.digest, "--placement", preview.placement,
                      "--", app_id, preview.file)
        check(result["state"] == "storage_unavailable")
    check(available(root) > reserve)


def installed(pkg, root, uuid, source, app_id):
    check(not STATE.exists() and not PREFERENCES.exists())
    first = pkg.inspect(IMAGES[0])
    check(first.route == "appimage" and first.digest == app_id and bool(first.placement))
    folder = root / ".ming-appimages" / app_id
    check(first.install_directory == str(folder) and not folder.exists())
    check(call("install", "--sha256", app_id, "--", IMAGES[0])["state"] == "confirmation_required")
    check(not folder.exists())
    system_fs = os.statvfs("/")
    home_fs = os.statvfs(HOME)
    before = available(root)
    initial = pkg.install_appimage(first)
    target, desktop = Path(initial["installed_file"]), Path(initial["desktop_file"])
    check(initial["publisher_verified"] is False and target.parent == folder
          and target.stat().st_dev == root.stat().st_dev and digest(target) == app_id
          and stat.S_IMODE(target.stat().st_mode) == 0o500 and desktop.stat().st_dev == HOME.stat().st_dev)
    check(not list((HOME / ".local/opt/appimages/managed"/app_id).glob("*.AppImage")))
    with PREFERENCES.open("xb") as stream:
        stream.write(APPSTATE)
    launched(desktop, "installed", 1)
    second = pkg.inspect(IMAGES[1], replacing=app_id)
    watermark_probe(root, second, app_id)
    launched(desktop, "after-refusal", 1)
    upgraded = pkg.install_appimage(second, app_id)
    replacement = Path(upgraded["installed_file"])
    check(upgraded["app_id"] == app_id and upgraded["previous_sha256"] == app_id
          and replacement.parent == folder and digest(replacement) == digest(IMAGES[1])
          and digest(target) == app_id)
    launched(desktop, "upgraded", 2)
    os.sync()
    growth = before - available(root)
    payload_blocks = sum(p.stat().st_blocks * 512 for p in (target, replacement))
    check(growth >= payload_blocks > 0)
    with (WORK / "appimage-mount.json").open("x") as stream:
        json.dump(dict(source=source, uuid=uuid, mount=str(root.parent), device=root.stat().st_dev,
                       installed=str(target), upgraded=str(replacement)), stream)
        stream.flush()
        os.fsync(stream.fileno())
    result = dict(mount_measurement(root, uuid, source),
                  app_system_bytes=system_fs.f_blocks * system_fs.f_frsize,
                  app_home_bytes=home_fs.f_blocks * home_fs.f_frsize,
                  app_no_home_copy=True, app_bytes_allocated=payload_blocks,
                  app_free_delta=growth, app_watermark_refused=True, app_confirmed=True,
                  app_v1_sha256=app_id, app_v2_sha256=digest(replacement), app_upgraded=True)
    if HOME.name == "ming":
        result["app_enospc_observed"] = True
    with STATE.open("x") as stream:
        json.dump(result, stream)
        stream.flush()
        os.fsync(stream.fileno())
    os.sync()
    return result


def exercise(phase):
    measured = guard(phase)
    sys.path[:0] = [str(LIB/"ming-compat"), str(LIB)]
    import packages as pkg
    check(Path(pkg.__file__) == LIB/"ming-compat/packages.py")
    app_id = digest(IMAGES[0])
    if phase == "joined":
        result = call("inspect", "--", IMAGES[0])
        check(result["state"] == "storage_unavailable")
        return {"app_noexec_refused": True}
    if phase == "cut":
        return installed(pkg, *measured, app_id)
    check(STATE.is_file() and not STATE.is_symlink() and STATE.stat().st_size < 1024)
    prior = json.loads(STATE.read_bytes())
    check(prior["app_v1_sha256"] == app_id and prior["app_v2_sha256"] == digest(IMAGES[1]))
    record = HOME/".local/opt/appimages/managed"/app_id/"metadata.json"
    desktop = HOME/".local/share/applications"/("ming-appimage-" + app_id + ".desktop")
    check(PREFERENCES.read_bytes() == APPSTATE and desktop.is_file())
    if phase == "absent":
        before = digest(record)
        for args in (("run", app_id), ("remove", app_id),
                     ("upgrade", "--sha256", app_id, "--", app_id, IMAGES[0])):
            check(call(*args)["state"] == "storage_changed")
        check(digest(record) == before and desktop.is_file() and not Path("/mnt/cut/Library").exists())
        return {"app_offline_refused": True}
    root, uuid, source = measured
    check(prior["app_uuid_sha256"] == mount_measurement(root, uuid, source)["app_uuid_sha256"])
    folder = root / ".ming-appimages" / app_id
    newest = folder / (prior["app_v2_sha256"] + ".AppImage")
    check(digest(newest) == prior["app_v2_sha256"] and newest.stat().st_dev == root.stat().st_dev)
    launched(desktop, "reconnected", 2)
    restored = call("rollback", "--sha256", app_id, "--", app_id, accepted=True)
    check(restored["sha256"] == app_id and Path(restored["installed_file"]).parent == folder)
    launched(desktop, "rolled-back", 1)
    before = available(root)
    check(call("remove", app_id, accepted=True)["state"] == "removed")
    os.sync()
    check(not desktop.exists() and not record.exists() and not list(folder.glob("*.AppImage"))
          and PREFERENCES.read_bytes() == APPSTATE and digest(IMAGES[0]) == app_id
          and digest(IMAGES[1]) == prior["app_v2_sha256"])
    released = available(root) - before
    deadline = time.monotonic() + 5
    while released < prior["app_bytes_allocated"] and time.monotonic() < deadline:
        time.sleep(.2)
        released = available(root) - before
    check(released >= prior["app_bytes_allocated"])
    return dict(prior, app_after_dev=root.stat().st_dev, app_reconnected=True,
                app_rollback=True, app_uninstall=True, app_bytes_released=released,
                app_preferences_preserved=True)
