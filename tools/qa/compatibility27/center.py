"""Only in the offline package lab, with disposable HOME and original fixtures."""
from pathlib import Path
import os
import sys
import tempfile
import zipfile
import subprocess
import importlib.util
import json
import time

assert os.geteuid() and Path("/.dockerenv").exists() and set(os.listdir("/sys/class/net"))=={"lo"}
assert os.environ["HOME"]=="/home/packtester"
sys.path.insert(0,"/usr/local/lib/ming-os/ming-compat")
import packages as pkg

spec=importlib.util.spec_from_file_location("fixture","/opt/sample/guest.py")
maker=importlib.util.module_from_spec(spec)
spec.loader.exec_module(maker)

out=Path.home()/"evidence"
out.mkdir(mode=0o700)
report={"environment":"offline disposable Debian 13, x86-64, Xvfb", "passed":False,"checks":[]}

def mark(key):
    print("checked", key,flush=True)
    report["checks"].append(key)
    (out/"result.json").write_text(json.dumps(report))

def run(*argv):
    return subprocess.check_output(argv,timeout=35).decode().strip()

def show(shot, *file):
    window=subprocess.Popen([pkg.CENTER,*file],stdin=subprocess.DEVNULL)
    try:
        target=run("timeout","12","xdotool","search","--sync","--onlyvisible","--all","--pid",str(window.pid),"--name","^软件安装$").splitlines()[-1]
        time.sleep(1.6)
        assert window.poll() is None
        run("import","-window",target,str(out/(shot+".png")))
        mark(shot)
    finally:
        window.terminate()
        window.wait(timeout=3)

root=Path.home()/"sample"
root.mkdir(mode=0o700)
os.chdir(root)
runtime=root/"runtime"
run("cc","-O2","-Wall","-Wextra","-Werror","/opt/sample/runtime.c","-o",runtime)
image=maker.build_fixture(root,runtime,"1",os.environ.copy())
plan=pkg.inspect(image)
assert plan.route=="appimage" and not (Path.home()/".local/opt/appimages").exists()
mark("appimage")
folder=root/"demo/DEBIAN"
folder.mkdir(mode=0o755,parents=True)
folder.chmod(0o755)
(folder/"control").write_text("Package: sample27\nVersion: 1.0\nArchitecture: all\nMaintainer: Fixture <n@example.invalid>\nDescription: controlled preview\n")
deb=root/"软件 示例.deb"
run("dpkg-deb","--root-owner-group","--build",folder.parent,deb)
assert pkg.inspect(deb).route=="deb"
mark("deb")
for kind in ("deb","rpm","exe","msi","appimage","snap","flatpakref","flatpak"):
    file=root/("wrong."+kind)
    file.write_bytes(b"not a package")
    try:
        pkg.inspect(file)
    except (ValueError,OSError,ImportError):
        continue
    raise RuntimeError(kind)
mark("unknown_rejected")
archive=root/"资料.zip"
with zipfile.ZipFile(archive,"w") as writer:
    writer.write(deb,"中文/软件 示例.deb")
    writer.writestr("请先阅读.txt","test")
inner=pkg.unpack(pkg.inspect(archive),root)
assert inner.route=="deb" and inner.file.read_bytes()==deb.read_bytes() and inner.file.stat().st_mode&0o777==0o600
mark("zip_deb")
with zipfile.ZipFile(archive,"w") as writer:
    writer.write(deb,"../escape.deb")
try:
    pkg.inspect(archive)
except pkg.Problem:
    mark("traversal_rejected")
else:
    raise RuntimeError("archive escape")
meta=root/"snapdir/meta"
meta.mkdir(mode=0o700,parents=True)
(meta/"snap.yaml").write_text("name: sample27\nversion: '1.2'\nbase: core24\narchitectures: [amd64]\n")
snap=root/"test.snap"
run("mksquashfs",meta.parent,snap,"-noappend","-processors","1","-no-progress")
snapplan=pkg.inspect(snap)
assert snapplan.route=="store" and "core24" in snapplan.description
mark("snap_requires_runtime")
# No scriptlets. A foreign wrapper may only provide a separately reviewed AppImage.
(root/"payload").write_bytes(image.read_bytes())
specfile=root/"wrapper.spec"
specfile.write_text("""Name: simple27
Version: 1
Release: 1
Summary: Isolated desktop test
License: MIT
AutoReqProv: no
BuildArch: noarch
%description
Tiny synthetic package
%install
install -Dm644 %{_topdir}/payload %{buildroot}/opt/demo.AppImage
%files
/opt/demo.AppImage
""")
run("rpmbuild","-bb","--define","_topdir "+str(root),specfile)
rpm,=(root/"RPMS").glob("*/*.rpm")
rp=pkg.inspect(rpm)
assert rp.route=="unpack" and rp.member.endswith("/demo.AppImage"), rp
nested=pkg.unpack(rp,root)
assert nested.kind=="appimage" and nested.digest==plan.digest
mark("rpm_appimage")
run("desktop-file-validate","/usr/share/applications/ming-open-package.desktop")
for header in ("application/vnd.debian.binary-package","application/vnd.appimage","application/x-rpm"):
    reply=run("gio","mime",header)
    assert "ming-open-package.desktop" in reply.splitlines()[0], reply
mark("desktop_routing")
show("center")
show("preview",image)
show("missing-runtime",snap)
show("invalid",root/"wrong.deb")
managed = Path.home()/".local/opt/appimages/managed"
assert not managed.exists() or all(p.name == ".lock" for p in managed.iterdir())
report["passed"]=True
mark("no_implicit_install")
print(json.dumps(report))
