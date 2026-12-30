"""Exercise the real private staging and directory ACL helpers in a throwaway offline lab.

No publisher files, activation data, existing profiles, package changes or
transient services are used here. The end-to-end path has a separate KVM test.
"""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
from unittest.mock import patch


def need(ok):
    if not ok:
        raise RuntimeError("offline office scope")


def main():
    need(__debug__ and sys.platform=="linux" and sys.flags.isolated and sys.dont_write_bytecode
         and os.getuid()==os.geteuid()==0 and Path("/.dockerenv").is_file()
         and os.environ.get("MING_APT27_DISPOSABLE")=="1" and os.getcwd()=="/code"
         and not os.environ.get("PKEXEC_UID") and set(os.listdir("/sys/class/net"))=={"lo"}
         and Path("/.ming-apt27-throwaway").read_bytes()==b"empty-container\n")
    mod=importlib.util.spec_from_file_location("office_scope","/code/assets/ming_wps_maintenance.py")
    api=importlib.util.module_from_spec(mod)
    mod.loader.exec_module(api)
    sample=b"synthetic non-executable payload\n"
    h=hashlib.sha256(sample).hexdigest()
    plan=dict(primary=dict(name=api.PACKAGE,version=api.VERSION,architecture="amd64",sha256=h,
                            archive_bytes=len(sample)),ok=True,dependencies=[],download_bytes=0,needs_network=False,digest=h)
    with tempfile.TemporaryDirectory(prefix="ming-install-",dir="/var/tmp") as tmp:
        path=Path(tmp)/"reviewed.deb"
        path.write_bytes(sample)
        path.chmod(0o600)
        with patch.object(api,"SIZE",len(sample)),patch.object(api,"DEB_SHA",h):
            with api.staged_install(str(path),"1001",plan) as command:
                need(command[-4]=="--install-reviewed" and command[-2:]==("1001",h))
                source=api.install_args(*command[-3:])
                need(source.read_bytes()==sample and source.resolve(strict=True)==source
                     and source.parent.parent==Path("/var/cache")
                     and "--property=ReadOnlyPaths="+str(source.parent) in command)
            need(not os.path.lexists(source.parent))
    with tempfile.TemporaryDirectory(prefix="ming-guard-",dir="/var/tmp") as tmp:
        # Only this empty temporary directory is assigned a restrictive ACL.
        root=Path(tmp)
        folder=root/"boundary"
        folder.mkdir(mode=0o700)
        target=folder/"synthetic"
        target.write_bytes(sample)
        target.chmod(0o644)
        before=target.stat()
        with patch.object(api,"STATE",folder):
            api.restricted_access("1001")
            need(api._state_dir().st_mode & 0o007==0)
            root.chmod(0o711)
            # Negative user 1002 has no account, groups or capabilities.
            for uid,expected in ((1001,0),(1002,1)):
                result=subprocess.run(["/usr/bin/test","-r",str(target)],user=uid,group=uid,extra_groups=[],
                                      stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,
                                      stderr=subprocess.DEVNULL,timeout=8,check=False)
                need(result.returncode==expected)
        after=target.stat()
        need(before.st_mode==after.st_mode and before.st_ino==after.st_ino
             and before.st_ctime_ns==after.st_ctime_ns and target.read_bytes()==sample)
    print(json.dumps(dict(verified=True,simulation_only=True,registered_account_read=True,
                          other_uid_denied=True,inner_file_unchanged=True,staging_clean=True,
                          wps_installed=False,service_started=False,network=False)))


if __name__=="__main__":
    main()
