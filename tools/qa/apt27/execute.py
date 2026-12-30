"""Run a real post-authorization transaction in a disposable, root-owned, offline container."""
import hashlib
import json
import os
from pathlib import Path
import runpy
import re
import stat
import subprocess
import sys
import tempfile


def check(cond, where):
    if not cond:
        raise RuntimeError(where)


def output(*args):
    return subprocess.check_output(args, timeout=30, universal_newlines=True).strip()


def main():
    check(Path("/.dockerenv").is_file() and Path.cwd() == Path("/code")
          and os.environ.get("MING_APT27_DISPOSABLE") == "1" and os.geteuid() == 0
          and not os.environ.get("PKEXEC_UID") and set(os.listdir("/sys/class/net"))=={"lo"}
          and Path("/.ming-apt27-throwaway").read_bytes()==b"empty-container\n", "requires disposable container")
    sys.path.insert(0,"/code/assets")
    import ming_install_review as policy
    import ming_apt_plan as apt
    installer = runpy.run_path("/code/assets/ming-package-installer.py",run_name="package_qa")["PackageInstaller"]()
    name="ming-demo-graphical27"
    check(not output("dpkg","--audit") and not Path("/usr/bin/hello").exists(),"not a clean fixture")
    with tempfile.TemporaryDirectory(prefix="local apt ") as tmp:
        root = Path(tmp)
        tree=root/"pkg"
        control=tree/"DEBIAN/control"
        control.parent.mkdir(parents=True)
        control.write_text("Package: "+name+"\nVersion: 2.1\nArchitecture: all\n"
                           "Maintainer: QA <test@example.invalid>\nInstalled-Size: 8\n"
                           "Depends: hello\nDescription: Synthetic application\n")
        desktop=tree/"usr/share/applications/ming-demo-graphical27.desktop"
        desktop.parent.mkdir(parents=True)
        desktop.write_text("[Desktop Entry]\nType=Application\nName=Fixture\nExec=/usr/bin/hello\n")
        archive=root/"依赖测试 文件.deb"
        output("dpkg-deb","--build",str(tree),str(archive))
        first=apt.preview(archive,name,"2.1",local=True)
        check(first.get("ok") and not first["needs_network"] and len(first["dependencies"])==1 and
              first["dependencies"][0]["name"]=="hello" and first["dependencies"][0]["cached"],"offline closure")
        before=hashlib.sha256(Path("/var/lib/dpkg/status").read_bytes()).digest()
        try:
            policy.review(str(archive),name,"2.1",local=True,expected="0"*64)
            raise RuntimeError("stale approval accepted")
        except policy.Refused as error:
            check(error.code=="candidate_changed","wrong rejection")
        check(hashlib.sha256(Path("/var/lib/dpkg/status").read_bytes()).digest()==before,"dpkg changed on rejection")
        check(policy.review(str(archive),name,"2.1",local=True,expected=policy.approval(first))==first,"review")
        stages=runpy.run_path("/code/tools/qa/apt27/staging.py")["verify"](archive,first)
        check(stages and hashlib.sha256(Path("/var/lib/dpkg/status").read_bytes()).digest()==before,
              "staging changed packages")
        # Capture only the synthetic container's failure category. Never run
        # this instrumentation in an installed guest or retain raw output.
        original_call=installer._call
        def traced(command, timeout):
            result=original_call(command,timeout)
            if result[0] and command[0]=="apt-get":
                err=(result[1]+result[2]).lower()
                categories=("unmet dependencies","download","order","media swap","unauthenticated",
                            "not allowed","archive","not installable","space","unable","unsupported",
                            "not found","not available","fetch","no installation candidate","permission",
                            "couldn't be accessed","failed","unknown","internal error","file name",
                            "error processing","operation not permitted","hash sum","dpkg")
                print("synthetic APT", result[0], [k for k in categories if k in err],file=sys.stderr)
                print("synthetic APT failure only", [re.sub(r"(?:https?://|/).*","...",line)[:140]
                      for line in err.splitlines() if line.startswith("e:")][:4],file=sys.stderr)
            return result
        installer._call=traced
        journal = Path("/var/log/ming-package-installer.log")
        check(not os.path.lexists(journal), "fresh log expected")
        old_mask = os.umask(0o002)
        try:
            reply = installer.install(str(archive))
        finally:
            os.umask(old_mask)
        info = journal.lstat()
        print("Local transaction",reply["state"],reply["error_code"],flush=True,file=sys.stderr)
        check(reply["installed"] and reply["launch_ready"] and reply["package"]==name
              and reply["version"]=="2.1", "not installed")
        check(stat.S_ISREG(info.st_mode) and stat.S_IMODE(info.st_mode) == 0o600
              and info.st_nlink == 1 and info.st_uid == 0 and journal.resolve() == journal,
              "privileged log not private")
        # This Debian-only container has no Ming shell or legacy refresh helper.
        # Require its actual warning verbatim, not an unconditional success line.
        # The installed KVM separately requires a fully refreshed desktop.
        refresh = reply["refresh"]
        check(set(refresh) == {"desktop_database","icon_cache","desktop_state"}
              and refresh["desktop_state"] is False and not Path("/usr/bin/ming-shell").exists()
              and reply["state"] == "installed_with_refresh_warning"
              and reply["error_code"] == "E_DESKTOP_REFRESH_FAILED", "unexpected shell result")
        missing = [key for key,value in refresh.items() if value is False]
        expected = "desktop refresh failed for " + name + ": " + ", ".join(missing)
        check(re.fullmatch(rb"\[\d{4}-\d\d-\d\d \d\d:\d\d:\d\d\] " + re.escape(expected.encode()) + rb"\n",
                           journal.read_bytes()), "wrong or duplicate installer entry")
        for pkg in (name,"hello"):
            check(output("dpkg-query","-W","-f=${db:Status-Status}",pkg)=="installed","package readback")
        check(output("/usr/bin/hello","--version").startswith("hello (GNU Hello)") and
              "hello" in output("apt-mark","showauto").splitlines() and
              not output("dpkg","--audit"),"runtime")
        print(json.dumps(dict(passed=True,dependency="hello",version=first["dependencies"][0]["version"],
                              cold_cache=False,stale_refused=True,apt_mark_auto=True,network="none",owner_staging=stages,
                              release_target=False,gui_tested=False,pkexec_tested=False,
                              dpkg_audit_clean=True,private_install_journal=True,initial_umask="0002",unavailable_refresh=missing,install_result=reply["state"])))


if __name__=="__main__":
    main()
