#!/usr/bin/python3 -IB
"""Promote only a healthy, confirmed OTA slot to the Ming OS boot screen.

A release reached through an old active updater inherits its shared GRUB
menu; do not touch that menu while the update/rollback is pending. Preserve
every non-target entry and the GRUB environment, use same-filesystem atomic
replacements, and keep verified old copies. Unknown menus remain unchanged.
"""
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import stat
import subprocess
import tempfile

LEGACY="quiet loglevel=3 systemd.show_status=false"
NORMAL="quiet splash systemd.show_status=auto"
TEXT="nosplash systemd.show_status=true"
LABEL="Ming OS 高级启动"
UUID=re.compile(r'[0-9a-fA-F][0-9a-fA-F-]{3,127}')
ENTRY=re.compile(r"(?ms)^(?P<indent>[ \t]+)menuentry '(?P<title>Ming OS slot [AB](?: - Show startup messages)?)'[^\n]*\{\n.*?^(?P=indent)}\n")


def require(ok,reason):
    if not ok:
        raise ValueError(reason)


def verify_entry(entry,slot,uuid,boot):
    kernel=[line.split() for line in entry.splitlines() if line.strip().startswith("linux ")]
    initrd=[line.split() for line in entry.splitlines() if line.strip().startswith("initrd ")]
    search=[line.split() for line in entry.splitlines() if line.strip().startswith("search ")]
    require(len(kernel)==len(initrd)==len(search)==1 and
            kernel[0][:4]==["linux",f"/ming-slots/{slot}/vmlinuz",f"root=UUID={uuid}","ro"] and
            initrd[0]==["initrd",f"/ming-slots/{slot}/initrd.img"] and
            search[0]==["search","--no-floppy","--fs-uuid","--set=root",boot],
            "shared menu slot kernel, root, boot or initrd differs")
    return set(kernel[0][4:])


def rewrite(text,target,uuids,boot):
    require(target in ('A','B') and set(uuids)=={'A','B'} and
            all(UUID.fullmatch(v) for v in [*uuids.values(),boot]) and len({*uuids.values(),boot})==3,
            "invalid slot identities")
    starts=list(re.finditer(r"(?m)^submenu 'Ming OS 高级启动'[^\n]*\{\n",text))
    require(len(starts)==1,"unrecognized advanced menu")
    begin=starts[0].end()
    end=re.search(r'(?m)^}\n',text[begin:])
    require(end is not None,"advanced menu terminator missing")
    stop=begin+end.start()
    menu=text[begin:stop]
    entries={}
    for match in ENTRY.finditer(menu):
        title=match.group('title')
        require(title not in entries,"ambiguous slot entry")
        entries[title]=match
    active=f"Ming OS slot {target}"
    diagnostic=active+" - Show startup messages"
    for slot in ('A','B'):
        title=f"Ming OS slot {slot}"
        require(title in entries and text.count(f"menuentry '{title}'")==1,"missing unique slot label")
        verify_entry(entries[title].group(),slot,uuids[slot],boot)
        optional=title+" - Show startup messages"
        if optional in entries:
            flags=verify_entry(entries[optional].group(),slot,uuids[slot],boot)
            require(text.count(f"menuentry '{optional}'")==1 and
                    {'nosplash','systemd.show_status=true'}<=flags and not {'quiet','splash'} & flags,
                    "unrecognized text diagnostics")
    match=entries[active]
    old=match.group()
    flags=verify_entry(old,target,uuids[target],boot)
    require('nosplash' not in flags,"target is intentionally configured with no splash")
    if old.count(LEGACY)==1 and 'splash' not in flags:
        new=old.replace(LEGACY,NORMAL)
    else:
        require(old.count(NORMAL)==1 and {'quiet','splash','systemd.show_status=auto'}<=flags,
                "unknown target boot options")
        new=old
    menu=menu[:match.start()]+new+menu[match.end():]
    if diagnostic not in entries:
        require(text.count(f"menuentry '{diagnostic}'")==0,"ambiguous diagnostic title")
        recovery=(new.replace(f"menuentry '{active}'",f"menuentry '{diagnostic}'")
                  .replace(NORMAL,TEXT).replace(" rd.udev.log_level=3","")
                  .replace(" vt.global_cursor_default=0",""))
        flags=verify_entry(recovery,target,uuids[target],boot)
        require({'nosplash','systemd.show_status=true'}<=flags and not {'quiet','splash'} & flags,
                "invalid generated diagnostics")
        menu += recovery
    # The old top-level Ming entry may still point at the previous root.
    # Only promote it when its exact kernel/root/boot tuple is the target.
    prefix=text[:begin]
    primary=list(re.finditer(r"(?ms)^menuentry 'Ming OS'[^\n]*\{\n.*?^}\n",prefix))
    require(len(primary)<=1,"ambiguous primary Ming entry")
    if primary:
        item=primary[0]
        value=item.group()
        if f"root=UUID={uuids[target]} " in value:
            flags=verify_entry(value,target,uuids[target],boot)
            require("nosplash" not in flags,"primary intentionally configured with no splash")
            if value.count(LEGACY)==1 and 'splash' not in flags:
                updated=value.replace(LEGACY,NORMAL)
            else:
                require(value.count(NORMAL)==1 and {'quiet','splash','systemd.show_status=auto'}<=flags,
                        "unknown primary menu boot options")
                updated=value
            prefix=prefix[:item.start()]+updated+prefix[item.end():]
    # Deliberately do not rewrite previous root, classic fallback or other
    # installed OS entries; only the confirmed saved slot is promoted.
    return prefix+menu+text[stop:]


def read_safe(path,limit=1024*1024):
    path=Path(path)
    parent=path.parent
    info=parent.lstat()
    require(parent.resolve()==parent and stat.S_ISDIR(info.st_mode) and info.st_uid==0 and
            not info.st_mode & 0o022,"unsafe root-owned parent")
    fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW)
    with os.fdopen(fd,"rb") as stream:
        info=os.fstat(stream.fileno())
        require(stat.S_ISREG(info.st_mode) and info.st_uid==0 and info.st_nlink==1 and
                not info.st_mode & 0o022 and info.st_size <= limit,
                "unsafe root-owned boot state file")
        return stream.read(limit+1),stat.S_IMODE(info.st_mode)


def sync_dir(path):
    fd=os.open(path,os.O_RDONLY|os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def stage(path, data, mode):
    fd,name=tempfile.mkstemp(prefix=".ming-splash-stage-",dir=path.parent)
    dest=Path(name)
    try:
        with os.fdopen(fd,'wb') as out:
            out.write(data)
            os.fchmod(out.fileno(),mode)
            out.flush()
            os.fsync(out.fileno())
    except BaseException:
        dest.unlink(missing_ok=True)
        raise
    return dest


def backup(path,old):
    digest=hashlib.sha256(old).hexdigest()
    dest=path.parent/f".ming-splash-backup-{path.name}-{digest}"
    if dest.exists() or dest.is_symlink():
        require(read_safe(dest)[0]==old,"boot menu backup differs")
        return dest
    # Do not place an executable copy in /etc/grub.d.
    temp=stage(path,old,0o600)
    try:
        os.link(temp,dest)
    finally:
        temp.unlink(missing_ok=True)
    sync_dir(path.parent)
    require(read_safe(dest)[0]==old,"boot menu backup could not be reread")
    return dest


def command(*args):
    return subprocess.check_output(args,stderr=subprocess.STDOUT,timeout=10)


def current():
    transaction=json.loads(read_safe(Path("/home/.ming-ota/ab-transaction.json"))[0])
    if transaction.get("status")!="confirmed":
        return None
    build=json.loads(read_safe(Path("/etc/ming-os-build.json"))[0])
    status=json.loads(command("/usr/local/sbin/ming-ota-ab","status"))
    target=transaction.get("target_slot")
    if not (target in ("A","B") and transaction.get("boot_target")==target==status.get("active_slot")
            and transaction.get("previous_slot")==status.get("inactive_slot") and status.get("ready") is True
            and transaction.get("build_id")==build.get("build_id") and transaction.get("version")==build.get("version")
            and build.get("version")=="27.0.0" and build.get("profile")=="release-candidate"):
        return None
    canonical=f"{LABEL}>Ming OS slot {target}"
    if transaction.get("target_entry") not in (canonical,f"Ming OS slot {target}"):
        return None
    env=command("/usr/bin/grub-editenv","list").decode().splitlines()
    if (env.count(f"saved_entry={canonical}")!=1 or any(line.startswith("next_entry=") and
                                                          line!="next_entry=" for line in env)):
        return None
    require(read_safe(Path("/etc/plymouth/plymouthd.conf"))[0].find(b"Theme=ming-os")>=0,
            "Ming boot screen theme is absent")
    uuids={status["active_slot"]:status["active"]["uuid"],status["inactive_slot"]:status["inactive"]["uuid"]}
    return target,uuids,status["boot"]["uuid"]


def verify_file(candidate,path):
    if path.name=="grub.cfg":
        subprocess.run(['/usr/bin/grub-script-check',str(candidate)],check=True,timeout=10)
    else:
        # Validate the extracted GRUB payload without executing any shell
        # from an old slot. Only the ordinary known heredoc is eligible.
        subprocess.run(['/bin/sh','-n',str(candidate)],check=True,timeout=10)
        wrapper=re.fullmatch(rb"#!/bin/sh\nset -e\n\n?cat <<'EOF'\n(.+)\nEOF\n",candidate.read_bytes(),re.S)
        require(wrapper is not None,"unknown slot GRUB generator")
        body=stage(path,wrapper.group(1)+b"\n",0o600)
        try:
            subprocess.run(['/usr/bin/grub-script-check',str(body)],check=True,timeout=10)
        finally:
            body.unlink(missing_ok=True)


def migrate(target,uuids,boot,paths=None):
    if paths is None:
        paths=[Path('/etc/grub.d/09_ming_os'),Path('/boot/grub/grub.cfg')]
    changes=[]
    done=[]
    try:
        for path in paths:
            old,mode=read_safe(path)
            edited=rewrite(old.decode('utf-8'),target,uuids,boot).encode('utf-8')
            if old==edited:
                continue
            candidate=stage(path,edited,mode)
            changes.append((path,old,mode,candidate,edited))
            verify_file(candidate,path)
            backup(path,old)
        # Recheck the actual transaction and GRUB environment right before
        # any rename. Never set saved_entry, next_entry or alter boot files.
        require(current()==(target,uuids,boot),"confirmed target changed")
        for path,old,mode,candidate,edited in changes:
            require(current()==(target,uuids,boot),"confirmed target changed during migration")
            require(read_safe(path)==(old,mode),"boot menu changed concurrently")
            os.replace(candidate,path)
            done.append((path,old,mode,edited))
            sync_dir(path.parent)
            require(read_safe(path)==(edited,mode),"boot menu readback differs")
        require(current()==(target,uuids,boot),"confirmed target changed after migration")
    except BaseException:
        # A write failure cannot replace either known valid original with
        # unverified bytes. If another process changed it, leave it alone.
        failed_restore=False
        for path,old,mode,edited in reversed(done):
            try:
                if read_safe(path)==(edited,mode):
                    previous=stage(path,old,mode)
                    try:
                        os.replace(previous,path)
                        sync_dir(path.parent)
                        require(read_safe(path)==(old,mode),"original boot menu readback differs")
                    finally:
                        previous.unlink(missing_ok=True)
                else:
                    failed_restore=True  # another writer has changed this one
            except OSError:
                failed_restore=True
            except ValueError:
                failed_restore=True
        if failed_restore:
            print("Ming boot menu changed or could not be restored; verified backups were retained.",flush=True)
        raise
    finally:
        for path,old,mode,candidate,edited in changes:
            candidate.unlink(missing_ok=True)


def interrupted(signum, frame):
    raise InterruptedError("Ming boot menu migration interrupted")


if __name__=="__main__":
    signal.signal(signal.SIGTERM,interrupted)
    try:
        if os.geteuid()!=0 or Path("/run/live/medium").exists():
            raise ValueError("installed root only")
        # Share the normal beta staging lock, without altering its ownership
        # or permission rules. An in-progress stage wins over this optional UI.
        fd=os.open("/run/ming-beta-stage.lock",os.O_WRONLY|os.O_NOFOLLOW|os.O_CREAT,0o600)
        with os.fdopen(fd,"wb") as lock:
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            result=current()
            if result:
                migrate(*result)
    except (OSError,ValueError,KeyError,subprocess.SubprocessError):
        print("Ming boot menu remains unchanged or retains its verified backup; skipping optional splash migration.",flush=True)
        raise SystemExit(1)
