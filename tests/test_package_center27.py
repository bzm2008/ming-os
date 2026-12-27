"""Fixed synthetic headers and a read-only application dispatch boundary."""
from importlib import util
from pathlib import Path
from types import SimpleNamespace
import sys
from unittest.mock import patch
import pytest

ROOT=Path(__file__).resolve().parents[1]
FOLDER=ROOT/"apps/ming-compat"


def load(name,filename):
    spec=util.spec_from_file_location(name,FOLDER/filename)
    module=util.module_from_spec(spec)
    sys.modules[name]=module
    spec.loader.exec_module(module)
    return module


pkg=load("pkg27format","packages.py")
with patch.dict(sys.modules,packages=pkg), patch.object(sys,"path",sys.path.copy()):
    center=load("pkg27center","center.py")


@pytest.mark.parametrize("filename,head,kind",[
 ("a.deb", b"!<arch>\ndebian-binary   0","deb"), ("包.AppImage",b"\x7fELF" + bytes(4)+b"AI\x02","appimage"),
 ("包.exe",b"MZ","exe"),("软件.msi",b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1","msi"),
 ("a.RPM",b"\xed\xab\xee\xdb","rpm"),("包.snap",b"hsqs","snap"),
 ("a.flatpakref",b"[Flatpak Ref]\n","flatpakref"), ("a.tar.xz",b"\xfd7zXZ\0","archive"),
 ("a.zip",b"PK\x03\x04","archive"),("a.tar",bytes(257)+b"ustar","archive")])
def test_header_is_only_a_routing_hint(filename,head,kind):
    assert pkg.identify(Path(filename),head)==kind
    with pytest.raises(pkg.Problem):
        pkg.identify(Path("fake.deb" if kind!="deb" else "fake.exe"),head)


@pytest.mark.parametrize("name",["../run.exe","/run.exe","[xyz].exe","-I.msi","dir/../evil","dir/file?","a\nb","foo\\bar"])
def test_unsafe_archive_members_never_reach_extractor(name):
    with pytest.raises(pkg.Problem):
        pkg.safe_member(name)


def test_multiple_installer_members_are_never_picked_implicitly():
    with patch.object(pkg,"bounded",return_value=b"a.exe\nzzz.msi\n"):
        assert not pkg.members(Path("/ignored"))
    with patch.object(pkg,"bounded",return_value=b"x/DEB.deb\n"):
        assert not pkg.members(Path("/ignored"),rpm=True)


def test_installer_argument_stays_literal_and_verified_bytes_bound(tmp_path):
    path=tmp_path/"-a $b ; c.deb"
    path.write_bytes(b"!<arch>\ndebian-binary   0")
    replies=[]
    def inspect(argv):
        replies.append(argv)
        return {"ok":True,"package":"check","version":"1","architecture":"all"}
    with patch.object(pkg,"read_object",inspect):
        plan=pkg.inspect(path)
    assert replies==[[pkg.DEB,"inspect",str(path),"--json"]]
    calls=[]
    center.dispatch(plan,lambda argv,**kwargs:calls.append(argv))
    assert calls==[["/usr/local/bin/ming-store","--local-deb",str(path)]]
    other=tmp_path/"new"
    other.write_bytes(path.read_bytes())
    other.replace(path)
    with pytest.raises(pkg.Problem):
        center.dispatch(plan,lambda *_:pytest.fail("cannot reuse preview"))


def test_symlink_non_package_and_invalid_records_fail_closed(tmp_path):
    f=tmp_path/"x.exe"
    f.write_bytes(b"hello")
    with pytest.raises(pkg.Problem):
        pkg.inspect(f)
    link=tmp_path/"x.deb"
    link.symlink_to(f)
    with pytest.raises(pkg.Problem):
        pkg.inspect(link)
    f.write_bytes(b"MZ")
    with patch.object(pkg,"read_object",return_value={"kind":"msi"}):
        with pytest.raises(pkg.Problem):
            pkg.inspect(f)
    with patch.object(pkg.subprocess,"run",return_value=SimpleNamespace(returncode=2, stdout=b'{"ok":true}')):
        with pytest.raises(pkg.Problem):
            pkg.read_object(["mock"])


def test_bounded_metadata():
    assert pkg.bounded([sys.executable,"-c","print(27)"],limit=3)==b"27\n"
    with pytest.raises(pkg.Problem):
        pkg.bounded([sys.executable,"-c","print(270)"],limit=3)
    with pytest.raises(pkg.Problem):
        pkg.bounded([sys.executable,"-c","import time;time.sleep(1)"],seconds=.02)


def test_appimage_is_never_auto_launched(tmp_path):
    f=tmp_path/"x.AppImage"
    f.write_bytes(b"\x7fELF"+bytes(4)+b"AI\x02")
    with patch.object(pkg,"read_object",return_value={"sha256":"a"*64,"size":11,
                      "architecture":"amd64","fuse_ready":False}):
        plan=pkg.inspect(f)
    with pytest.raises(pkg.Problem):
        center.dispatch(plan,lambda *_:pytest.fail("ran without a confirmation"))
