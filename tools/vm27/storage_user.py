"""Four cold boots of the installed, disposable vm27 storage guest only."""
import hashlib
import importlib.util
import io
import json
import subprocess
import time
import tempfile
import os
import re
from pathlib import Path
import pwd
import stat
import sys


HOME = Path("/home/mingtester")
DATA = HOME / ".ming-qa-storage"
EXTRA = Path("/mnt/extra/Library")
PORTABLE = Path("/mnt/portable/Library")
RETURNED = Path("/mnt/rejoined/Library")
CUT = Path("/mnt/cut/Library")
LIB = Path("/usr/local/lib/ming-os")
ORIGINAL = "MingQA-资料.txt"
COPY = "MingQA-资料 (副本).txt"
RETRY = DATA / "MingQA-重试.txt"
PAYLOAD = bytes(range(256)) * 8192 + b"ming-qa-storage"
DIGEST = hashlib.sha256(PAYLOAD).hexdigest()
PERSONAL = HOME / "MingQA-保留文稿.zip"
CRASH = HOME / "MingQA-中断后再试.zip"
RECEIVED = "MingQA-接收.zip"
EXISTING = b"previous content"


def check(ok):
    if not ok:
        raise RuntimeError


def rejected(error, action, *args):
    try:
        action(*args)
    except error as exc:
        return exc
    raise RuntimeError


def identify():
    check(sys.flags.isolated and sys.dont_write_bytecode)
    check(os.getuid() == os.geteuid() >= 1000 and pwd.getpwuid(os.getuid()).pw_name == "mingtester")
    check(Path.home() == HOME and HOME.resolve(strict=True) == HOME and HOME.stat().st_uid == os.getuid())
    check(Path("/sys/class/dmi/id/product_name").read_text().strip() == "MingQAStorage")
    check(Path("/sys/class/dmi/id/sys_vendor").read_text().strip() == "QEMU")
    check({item.name for item in Path("/sys/class/net").iterdir()} == {"lo"})
    check(not Path("/run/live/medium").exists() and "boot=live" not in Path("/proc/cmdline").read_text())
    build = json.loads(Path("/etc/ming-os-build.json").read_bytes())
    fixture = Path("/usr/lib/ming-os/qa-fixture.json")
    check(fixture.resolve(strict=True) == fixture and fixture.is_file()
          and fixture.stat().st_uid == 0 and not fixture.stat().st_mode & 0o022)
    fixed = json.loads(fixture.read_bytes())
    check(build["build_id"] == fixed["build"] and build["profile"] == "release-candidate" and build["release_eligible"] is True
          and build["version"] == fixed["version"] == ("27.0.1" if HOME.name == "ming" else "27.0.0")
          and build["source_commit"] == fixed["commit"] and build["architecture"] == "amd64"
          and re.fullmatch("[0-9a-f]{40}",build["source_commit"])
          and re.fullmatch(build["version"].replace(".", "")+"-release-"+build["source_commit"][:12]+r"-[0-9]{8}T[0-9]{6}Z",build["build_id"]))
    for folder in (HOME / ".config/ming-os", DATA):
        check(folder.resolve() == folder)
    os.umask(0o077)


def installed():
    spec = importlib.util.spec_from_file_location("storage", LIB / "ming-storage27.py")
    storage = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = storage
    spec.loader.exec_module(storage)
    sys.path.insert(0, str(LIB / "ming-backup"))
    import backup_engine
    check(Path(backup_engine.__file__) == LIB / "ming-backup/backup_engine.py")
    return storage, backup_engine


def check_mounts(storage, phase):
    table = storage.mounts()
    expected = {"joined": (EXTRA, PORTABLE), "cut": (CUT,), "absent": (), "returned": (RETURNED,)}[phase]
    devices = {HOME.stat().st_dev, Path("/").stat().st_dev}
    for folder in (EXTRA, PORTABLE, RETURNED, CUT):
        if folder not in expected:
            check(folder.parent not in table and not folder.exists())
            continue
        number, root, kind, options = table[folder.parent]
        check(kind == "ext4" and root == "/" and "rw" in options)
        info = folder.stat()
        check(folder.resolve(strict=True) == folder and folder.is_dir() and folder not in table)
        check(info.st_uid == os.getuid() and stat.S_IMODE(info.st_mode) == 0o700)
        check(os.access(folder, os.R_OK | os.W_OK | os.X_OK) and info.st_dev not in devices)
        devices.add(info.st_dev)
        check(number == f"{os.major(info.st_dev)}:{os.minor(info.st_dev)}")
        node = (Path("/sys/dev/block") / number).resolve(strict=True)
        check(any(part.startswith("usb") for part in node.parts) == (folder == PORTABLE))
        check((storage.fixed_disk(number) is None) == (folder == PORTABLE))


def inventory(storage, folder=None, offline=0):
    current = storage.discover(HOME)
    check(not current.invalid and current.offline == offline)
    check(len(current.personal) == int(bool(folder or offline)))
    roots = [HOME] + ([folder] if folder else [])
    check([r.path for r in current.roots] == roots)
    # The installer normally gives /home its own ext4 filesystem. A home
    # sharing the system filesystem must not add any writable capacity.
    if HOME.stat().st_dev == Path("/").stat().st_dev:
        roots.remove(HOME)
    check([r.path for r in current.eligible] == roots)
    check(len({r.device for r in current.eligible}) == len(roots))
    total = 0
    for path in roots:
        fs = os.statvfs(path)
        total += (fs.f_blocks - fs.f_bfree + max(0, fs.f_bavail)) * (fs.f_frsize or fs.f_bsize)
    check(current.total == total and current.available == sum(r.available for r in current.eligible))
    if current.personal:
        (uuid, name), = current.personal
        check(name == EXTRA.name)
        device = Path("/dev/disk/by-uuid") / uuid
        if folder:
            check(device.is_block_device() and device.stat().st_rdev == folder.stat().st_dev)
        else:
            check(not device.exists())
    return current


def write_new(path, content):
    with path.open("xb") as stream:
        stream.write(content)


def verified(path):
    check(path.resolve(strict=True) == path and path.is_file() and path.stat().st_size == len(PAYLOAD))
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    check(digest == DIGEST)
    return digest


class Token:
    def raise_if_cancelled(self):
        pass


def pending_record(storage):
    record = storage.read_copy_record(DATA)
    check(record.pending and record.source == RETRY and record.target.name == RETRY.name)
    check(record.target.parent in (HOME, EXTRA) and not record.target.exists())
    return record


def interrupt_copy(storage):
    # Exit the writer between chunks, bypassing Python cleanup. The real
    # journal must survive process exit and the following two cold boots.
    plan = storage.preview_copy(RETRY.as_uri())
    check(plan.name == RETRY.name and plan.root.path in (HOME, EXTRA))

    def stop(done, total):
        if 0 < done < total:
            os._exit(73)

    pid = os.fork()
    if not pid:
        try:
            storage.commit_copy(plan, DATA, Token(), stop)
        finally:
            os._exit(74)
    check(os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]) == 73)
    check(pending_record(storage).target == plan.target)
    check(not list(plan.root.path.glob(".ming-copy-*")))


def cli(mode):
    data = json.loads(subprocess.check_output(["/usr/local/bin/ming-storage-plan", mode], timeout=18))
    check(data["schema"] == 1)
    return data


def topology(phase):
    report = cli("inventory")
    check(not any(key in json.dumps(report) for key in ("uuid", "serial", "label")))
    volumes = report["volumes"]
    if phase == "absent":
        check(not any(v["filesystem"] in ("ntfs", "exfat", "vfat") for v in volumes if v["can_mount"]))
        return {}
    disks = {d["path"]: d for d in report["disks"]}
    ntfs, = [v for v in volumes if v["filesystem"] == "ntfs" and disks[v["disk"]]["transport"] == "usb"]
    legacy, = [v for v in volumes if v["filesystem"] == "exfat"]
    check(disks[ntfs["disk"]]["partition_table"] == "gpt" and disks[ntfs["disk"]]["transport"] == "usb")
    check(disks[legacy["disk"]]["partition_table"] == "mbr" and disks[legacy["disk"]]["transport"] == "nvme")
    check(legacy["can_mount"] and ntfs["can_mount"])
    check(any(v["state"] == "unknown" and v["size"] == 48*1024**2 for v in volumes))
    protected = [v for v in volumes if v["disk"] == ntfs["disk"] and not v["can_mount"]]
    check({v["state"] for v in protected} == {"system", "recovery", "pool"})
    check(any(v["filesystem"] == "vfat" and v["can_mount"] for v in volumes))
    if phase == "returned":
        check(any(d["transport"] in ("sata", "ata") for d in disks.values()))
    extended = {}
    if disks[legacy["disk"]]["size"] == 216*1024**2:
        sections = {v["path"]: v for v in volumes if v["disk"] == legacy["disk"]}
        check(len(sections) == 4)
        for number in (2, 3):
            candidate = sections[legacy["disk"] + "p" + str(number)]
            check(candidate["filesystem"] == "ntfs" and candidate["can_mount"]
                  and candidate["state"] == "available" and not candidate["mountpoint"]
                  and "未确认" in candidate["reason"] and "只读" in candidate["reason"])
        locked = sections[legacy["disk"] + "p4"]
        check(locked["filesystem"] == "bitlocker" and locked["state"] == "encrypted"
              and not locked["mountpoint"] and not locked["can_mount"])
        extended = dict(two_ntfs_variants=True, bitlocker_signature_blocked=True)
    return dict(**extended, gpt_usb=True, mbr_nvme=True, sata=phase == "returned", blank_seen=True,
                efi_recovery_pool_excluded=True, ntfs_fat_exfat=True)


def managed(routes, root):
    choices = routes.targets(HOME)
    check(len(choices) == 1 and choices[0].root.path == root)
    return choices[0]


def automatic(routes):
    from ming_share import Session
    from lib.encoder import OutputFile, video_stats
    target = managed(routes, EXTRA)
    check(not cli("status")["enabled"])
    routes.configure(HOME, "prefer", target)
    check(cli("status")["paths"]["downloads"] == str(EXTRA / routes.FOLDERS["downloads"]))
    write_new(PERSONAL, PAYLOAD)
    write_new(CRASH, PAYLOAD)
    check(routes.route(HOME, "videos", target.root.available) is None)
    events = []
    os.sync()
    before = os.statvfs(EXTRA)
    copied = routes.migrate(HOME, PERSONAL, "downloads", target, lambda d, t: events.append((d, t)))
    check(copied == EXTRA / routes.FOLDERS["downloads"] / PERSONAL.name)
    check(events[-1][0] == events[-1][1] == len(PAYLOAD)*2 and verified(copied) == verified(PERSONAL))
    check(copied.stat().st_dev != PERSONAL.stat().st_dev and copied.stat().st_dev == EXTRA.stat().st_dev)
    session = Session()
    session.approve(session.pair("127.0.0.1", session.invite)["code"])
    key = session.offer(RECEIVED, len(PAYLOAD))
    with routes.lease(HOME, "downloads", len(PAYLOAD), target) as folder:
        guard = {"verify_location": folder.validate_transfer} if hasattr(folder, "validate_transfer") else {}
        session.accept(key, folder.path/RECEIVED, directory=folder.directory, **guard)
    session.upload(key, len(PAYLOAD), io.BytesIO(PAYLOAD).read)
    verified(copied.parent / RECEIVED)
    session.close()
    with OutputFile(DATA/"clip.mp4", overwrite=False, purpose="videos") as output:
        check(output.managed and output.managed.path.parent == EXTRA)
        subprocess.run(["/usr/bin/ffmpeg", "-v", "error", "-nostdin", "-y", "-f", "lavfi",
                        "-i", "testsrc2=size=64x64:rate=4", "-frames:v", "4", "-c:v", "mpeg4",
                        str(output.path)], check=True, pass_fds=output.fds, timeout=15)
        check(video_stats(output.path, pass_fds=output.fds)["nb_frames"] == "4")
        clip = output.publish()
    check(clip == EXTRA / routes.FOLDERS["videos"] / "clip.mp4" and not (DATA/"clip.mp4").exists())
    with routes.lease(HOME, "cache", len(PAYLOAD), target) as cache:
        write_new(cache.pinned/"cache.bin", PAYLOAD)
        verified(cache.path/"cache.bin")
    media_checks = {}
    if HOME.name == "ming":
        package, = Path("/usr/share/ming-os/packages").glob("ming-checksum_*_all.deb")
        check(package.is_file() and not package.is_symlink() and package.stat().st_uid == 0
              and 0 < package.stat().st_size < 8*1024**2)
        payload = package.read_bytes()
        with routes.lease(HOME, "packages", len(payload), target) as directory:
            write_new(directory.pinned/package.name, payload)
            cached = directory.path/package.name
            check(cached.stat().st_dev == EXTRA.stat().st_dev != package.stat().st_dev
                  and cached.read_bytes() == payload and cached.stat().st_blocks > 0)
            media_checks.update(package_copy_sha256=hashlib.sha256(payload).hexdigest(),
                                package_copy_blocks=cached.stat().st_blocks*512, system_package_unchanged=True)
    if hasattr(routes, "authorized"):
        check(routes.authorized(routes.policy(HOME), target))
        marker = EXTRA / routes.MARKER
        check(marker.stat().st_size == 64 and stat.S_IMODE(marker.stat().st_mode) == 0o600)
        media_checks["directory_bound"] = True
    if "scratch" in routes.FOLDERS:
        from lib.timeline import Clip, encode_segment, EXPORT_SETTINGS
        from PIL import Image
        sys.path.insert(0, str(LIB/"ming-tools"))
        import media
        photo = DATA / "source.png"
        Image.new("RGB", (64, 48), color=(24, 140, 108)).save(photo)
        proposal = media.photo_folder()
        check(proposal and proposal[0] == EXTRA / routes.FOLDERS["photos"])
        result = media.export(photo, media.Edit(), proposal[0] / "stored.png", proposal=proposal)
        check(result.stat().st_dev == EXTRA.stat().st_dev)
        with Image.open(result) as rendered:
            check(rendered.size == (64, 48) and rendered.getpixel((0, 0))[:3] == (24, 140, 108))
        with routes.lease(HOME, "scratch", 16*1024**2, target) as scratch:
            with tempfile.TemporaryDirectory(dir=scratch.pinned, prefix=".ming-edit-") as work:
                segment = Path(work) / "sample.mkv"
                encode_segment(clip, Clip(clip, 30, 0, 10), segment,
                               EXPORT_SETTINGS[".mp4"][1], False, scratch)
                check(segment.stat().st_dev == EXTRA.stat().st_dev and segment.stat().st_size > 0)
                media_checks["scratch_bytes"] = segment.stat().st_size
            check(not list(scratch.path.iterdir()))
        media_checks["photo_sha256"] = hashlib.sha256(result.read_bytes()).hexdigest()
    os.sync()
    after = os.statvfs(EXTRA)
    growth = (before.f_bavail-after.f_bavail)*after.f_frsize
    check(growth >= len(PAYLOAD)*2)
    return dict(**media_checks, extra_delta_bytes=growth, home_device=PERSONAL.stat().st_dev,
                target_device=copied.stat().st_dev, managed_path_verified=True, reserve_rejected=True,
                recorder_frames=4, received_sha256=verified(copied.parent/RECEIVED),
                cache_sha256=verified(EXTRA/routes.FOLDERS["cache"]/"cache.bin"))


def cut(storage, backup):
    # The host removes guest power only after the source, pending journal
    # and the first data chunk exist. There is no system shutdown request.
    import ming_storage_routes as routes
    target = managed(routes, CUT)
    verified(CRASH)

    def interrupt(done, total):
        if done == 1024**2 and done < total//2:
            check(routes.policy(HOME)["transfer"]["pending"])
            print("MIDWRITE", flush=True)
            time.sleep(40)
            raise RuntimeError()

    routes.migrate(HOME, CRASH, "downloads", target, interrupt)
    raise RuntimeError()


def joined(storage, backup):
    import ming_storage_routes as routes
    inventory(storage)
    check(not os.path.lexists(HOME / ".config/ming-os/personal-storage.json"))
    DATA.mkdir()
    write_new(RETRY, PAYLOAD)
    docs = PORTABLE / "Documents"
    docs.mkdir()
    source = docs / ORIGINAL
    write_new(source, PAYLOAD)
    write_new(docs / "excluded.exe", b"inert test fixture")
    rejected(ValueError, storage.join_folder, HOME, PORTABLE)
    inventory(storage)
    storage.join_folder(HOME, EXTRA)
    rejected(ValueError, storage.join_folder, HOME, EXTRA)
    current = inventory(storage, EXTRA)
    collision = EXTRA / ORIGINAL
    write_new(collision, EXISTING)
    rejected(FileExistsError, storage.preview_copy, source.as_uri(), False)
    plan = storage.preview_copy(source.as_uri())
    check(plan.name == COPY and plan.root.path in (HOME, EXTRA) and not plan.target.exists())
    record = storage.commit_copy(plan, DATA, Token())
    check(not record.pending and record == storage.read_copy_record(DATA) and record.target == plan.target)
    check(record.target.stat().st_dev != source.stat().st_dev and record.digest == verified(record.target))
    check(collision.read_bytes() == EXISTING)
    migration = backup.preview("migrate", PORTABLE, EXTRA, groups=("Documents",))
    check(not migration.collision and len(migration.entries) == 1 and migration.skipped == 1)
    migrated = backup.execute(migration)
    verified(migrated / "Documents" / ORIGINAL)
    check(not (migrated / "Documents/excluded.exe").exists())
    archive = backup.preview("backup", migrated, DATA)
    check(len(archive.entries) == 1 and not archive.skipped and backup.execute(archive).is_file())
    measured = automatic(routes)
    measured.update(check_user_app("joined"))
    interrupt_copy(storage)
    return current, dict(**measured, usb_rejected=True, duplicate_rejected=True, cross_device=True,
                         kept_both=True, pending_after_exit=True, copy_sha256=record.digest,
                         source_sha256=verified(source), migrated_files=len(migration.entries),
                         backup_files=len(archive.entries))


def absent(storage, backup):
    if HOME.name == "ming":
        import ming_storage_routes as routes
        for purpose in ("cache", "packages", "applications", "downloads"):
            try:
                with routes.lease(HOME, purpose, 1):
                    raise AssertionError("unexpected lease without media")
            except ValueError as exc:
                check(str(exc) == routes.UNAVAILABLE)
        for folder in (EXTRA, CUT, RETURNED):
            check(not os.path.lexists(folder))
    result = cli("status")
    check(result["pinned"] and result["pending"] and result["offline"] == 1)
    check(not any(result["paths"].values()))
    verified(CRASH)
    verified(PERSONAL)
    current = inventory(storage, offline=1)
    pending = pending_record(storage)
    error = rejected(ValueError, storage.preview_copy, RETRY.as_uri())
    check("离线" in str(error) and not (HOME / RETRY.name).exists())
    check(pending_record(storage) == pending)
    return current, dict(offline_policy_preserved=True, crash_journal_present=True, offline_rejected=True, pending_preserved=True, source_sha256=verified(RETRY))


def returned(storage, backup):
    import ming_storage_routes as routes
    target = managed(routes, RETURNED)
    here = RETURNED / routes.FOLDERS["downloads"]
    check(cli("status")["paths"]["downloads"] == str(here))
    check(not (here / CRASH.name).exists() and not list(here.glob(".ming-copy-*")))
    check(routes.policy(HOME)["transfer"]["pending"])
    verified(here / PERSONAL.name)
    verified(here / RECEIVED)
    if Path("/usr/lib/ming-os/storage-browser.py").is_file():
        download = RETURNED / routes.FOLDERS["browser"] / "StorageCheck.txt"
        check(download.resolve(strict=True) == download and download.stat().st_dev == RETURNED.stat().st_dev)
        check(download.read_bytes() == b"Ming OS 27, disposable Firefox storage fixture.\n" * 16384)
    verified(RETURNED / routes.FOLDERS["cache"] / "cache.bin")
    if HOME.name == "ming":
        source, = Path("/usr/share/ming-os/packages").glob("ming-checksum_*_all.deb")
        cached = RETURNED / routes.FOLDERS["packages"] / source.name
        check(cached.is_file() and not cached.is_symlink() and cached.read_bytes() == source.read_bytes()
              and source.stat().st_dev != cached.stat().st_dev == RETURNED.stat().st_dev)
    check((RETURNED / routes.FOLDERS["videos"] / "clip.mp4").stat().st_size > 0)
    routes.configure(HOME, "clear")
    actual = routes.migrate(HOME, CRASH, "downloads", target, lambda *_: None)
    check(actual == here / CRASH.name and verified(CRASH) == verified(actual))
    routes.configure(HOME, "disable")
    check(not cli("status")["enabled"] and routes.route(HOME, "downloads") is None)
    routes.configure(HOME, "enable")
    check(routes.route(HOME, "downloads").key == target.key)
    routes.configure(HOME, "revoke", target.uuid)
    check(not cli("status")["enabled"] and verified(actual) == verified(CRASH))
    current = inventory(storage, RETURNED)
    (uuid, name), = current.personal
    pending = pending_record(storage)
    plan = storage.preview_copy(RETRY.as_uri())
    check(plan.name == RETRY.name and plan.root.path in (HOME, RETURNED))
    rejected(storage.CopyUncertain, storage.commit_copy, plan, DATA, Token())
    check(pending_record(storage) == pending and not plan.target.exists())
    fresh = storage.preview_copy(RETRY.as_uri())
    recovered = storage.commit_copy(fresh, DATA, Token(), recover=pending)
    check(recovered == storage.read_copy_record(DATA) and not recovered.pending)
    check(recovered.target == fresh.target and recovered.digest == verified(recovered.target))
    archive, = DATA.glob("*.zip")
    old = RETURNED / "恢复的文件"
    old.mkdir()
    write_new(old / ORIGINAL, EXISTING)
    restore = backup.preview("restore", archive, RETURNED)
    check(len(restore.entries) == 1 and restore.collision and not restore.output.exists())
    restored = backup.execute(restore)
    check(restored.parent == RETURNED and restored != old and restored.is_dir())
    copy, = (root / COPY for root in (HOME, RETURNED) if (root / COPY).exists())
    verified(copy)
    check(storage.find_entry((RETURNED / ORIGINAL).as_uri(), current, False))
    storage.leave_folder(HOME, uuid, name)
    remaining = inventory(storage)
    check(storage.find_entry((RETURNED / ORIGINAL).as_uri(), remaining, False) is None)
    check((RETURNED / ORIGINAL).read_bytes() == (old / ORIGINAL).read_bytes() == EXISTING)
    verified(RETURNED / "来自 Windows/Documents" / ORIGINAL)
    verified(recovered.target)
    return current, dict(crash_recovered=True, pin_returned=True, revoked_preserved=True, uuid_rejoined=True, recovery_verified=True, leave_preserved=True,
                         source_sha256=verified(RETRY), copy_sha256=verified(copy),
                         restored_sha256=verified(restored / "Documents" / ORIGINAL),
                         restored_files=len(restore.entries))


def check_user_app(phase):
    import runpy
    probe = Path('/usr/lib/ming-os/storage-app-probe.py')
    if not probe.is_file():
        check(not (LIB / 'ming_appimage_storage.py').exists())
        return {}
    check(probe.resolve(strict=True) == probe and not probe.stat().st_uid and not probe.stat().st_mode & 0o022)
    return runpy.run_path(str(probe), run_name='ming_storage_app_qa')['exercise'](phase)


def main():
    phases = {"joined": joined, "cut": cut, "absent": absent, "returned": returned}
    phase = sys.argv[1] if len(sys.argv) == 2 and sys.argv[1] in phases else "invalid"
    try:
        check(phase in phases)
        identify()
        sys.path[:0] = [str(LIB), str(LIB/"ming-recorder"), str(LIB/"ming-share")]
        storage, backup = installed()
        devices = topology(phase)
        check_mounts(storage, phase)
        application = check_user_app(phase) if phase != "joined" else {}
        current, fields = phases[phase](storage, backup)
        fields.update(application)
        if HOME.name == "ming":
            if phase == "absent":
                fields.update(no_naked_mount_writes=True)
            if phase == "returned":
                fields.update(package_copy_rejoined=True)
        result = dict(phase=phase, passed=True, eligible=len(current.eligible),
                      offline=current.offline, capacity_unique=True, **devices, **fields)
    except Exception as exc:
        # Report the failing guest check without disclosing exception values,
        # host paths, device identifiers or user data to the serial collector.
        line = probe_line = 0
        trace = exc.__traceback__
        while trace:
            code = trace.tb_frame.f_code
            if code.co_filename == __file__ and code.co_name not in ("check", "rejected"):
                line = trace.tb_lineno
            if code.co_filename.endswith("/storage-app-probe.py") and code.co_name != "check":
                probe_line = trace.tb_lineno
            trace = trace.tb_next
        print(json.dumps(dict(phase=phase, passed=False, failed_line=line, probe_line=probe_line), separators=(",", ":")))
        return 1
    print(json.dumps(result, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    sys.exit(main())
