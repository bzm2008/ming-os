"""Three cold boots of the installed, disposable vm27 storage guest only."""
import hashlib
import importlib.util
import json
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
LIB = Path("/usr/local/lib/ming-os")
ORIGINAL = "MingQA-资料.txt"
COPY = "MingQA-资料 (副本).txt"
RETRY = DATA / "MingQA-重试.txt"
PAYLOAD = bytes(range(256)) * 8192 + b"ming-qa-storage"
DIGEST = hashlib.sha256(PAYLOAD).hexdigest()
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
    check(build["build_id"] == fixed["build"] and build["profile"] == "beta-candidate" and build["release_eligible"] is True
          and build["version"] == "27.0.0-rc.3" and build["architecture"] == "amd64"
          and re.fullmatch("[0-9a-f]{40}",build["source_commit"])
          and re.fullmatch("2700-rc3-"+build["source_commit"][:12]+r"-[0-9]{8}T[0-9]{6}Z",build["build_id"]))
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
    expected = {"joined": (EXTRA, PORTABLE), "absent": (), "returned": (RETURNED,)}[phase]
    devices = {HOME.stat().st_dev, Path("/").stat().st_dev}
    for folder in (EXTRA, PORTABLE, RETURNED):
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


def joined(storage, backup):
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
    interrupt_copy(storage)
    return current, dict(usb_rejected=True, duplicate_rejected=True, cross_device=True,
                         kept_both=True, pending_after_exit=True, copy_sha256=record.digest,
                         source_sha256=verified(source), migrated_files=len(migration.entries),
                         backup_files=len(archive.entries))


def absent(storage, backup):
    current = inventory(storage, offline=1)
    pending = pending_record(storage)
    error = rejected(ValueError, storage.preview_copy, RETRY.as_uri())
    check("离线" in str(error) and not (HOME / RETRY.name).exists())
    check(pending_record(storage) == pending)
    return current, dict(offline_rejected=True, pending_preserved=True, source_sha256=verified(RETRY))


def returned(storage, backup):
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
    return current, dict(uuid_rejoined=True, recovery_verified=True, leave_preserved=True,
                         source_sha256=verified(RETRY), copy_sha256=verified(copy),
                         restored_sha256=verified(restored / "Documents" / ORIGINAL),
                         restored_files=len(restore.entries))


def main():
    phases = {"joined": joined, "absent": absent, "returned": returned}
    phase = sys.argv[1] if len(sys.argv) == 2 and sys.argv[1] in phases else "invalid"
    try:
        check(phase in phases)
        identify()
        storage, backup = installed()
        check_mounts(storage, phase)
        current, fields = phases[phase](storage, backup)
        result = dict(phase=phase, passed=True, eligible=len(current.eligible),
                      offline=current.offline, capacity_unique=True, **fields)
    except Exception as exc:
        # Report the failing guest check without disclosing exception values,
        # host paths, device identifiers or user data to the serial collector.
        line = 0
        trace = exc.__traceback__
        while trace:
            code = trace.tb_frame.f_code
            if code.co_filename == __file__ and code.co_name not in ("check", "rejected"):
                line = trace.tb_lineno
            trace = trace.tb_next
        print(json.dumps(dict(phase=phase, passed=False, failed_line=line), separators=(",", ":")))
        return 1
    print(json.dumps(result, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    sys.exit(main())
