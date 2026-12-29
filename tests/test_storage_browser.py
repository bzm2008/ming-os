"""No real browser, D-Bus session, user profile, volume or network access."""
from contextlib import nullcontext
import fcntl
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest


ROOT = Path(__file__).resolve().parents[1]
BROWSER = ROOT/"apps/ming-browser"
spec = importlib.util.spec_from_file_location("storage_browser", BROWSER/"storage-launch.py")
browser = importlib.util.module_from_spec(spec)
spec.loader.exec_module(browser)
sys.path.remove(str(browser.LIB))


def test_static_template_only_uses_numeric_identity_and_defaults():
    if not shutil.which("node"):
        pytest.skip("requires node")
    source = (BROWSER/"ming-storage.cfg").read_text()
    policy = (BROWSER/"storage-prefs.js").read_text()
    assert "general.config.sandbox_enabled" not in policy
    assert "ming-storage.cfg" in policy and not any(x in source for x in ["eval(", "lockPref(", "user_pref("])
    program = """
const vm = require("node:vm");
const code = require("fs").readFileSync(0, "utf8");
const run = (token, manual) => {
  const prefs = manual ? {"browser.download.dir": "/home/test/manual", "browser.download.folderList": 1} : {};
  vm.runInNewContext(code, {getenv: () => token, defaultPref: (k,v) => {prefs[k] ??= v;}});
  return prefs;
};
console.log(JSON.stringify([run(""),run("ask"),run("1000/f00f"),run("1000/../abc"),run("1000/f00f", true)]));
"""
    result = subprocess.run(["node", "-e", program], input=source, stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, check=True, timeout=10)
    empty, ask, auto, unsafe, selected = json.loads(result.stdout)
    assert empty == {}
    assert ask == unsafe == {"browser.download.useDownloadDir": False}
    assert auto == {**ask, "browser.download.folderList": 2,
                    "browser.download.dir": "/run/user/1000/doc/f00f/Ming Downloads"}
    assert selected["browser.download.dir"] == "/home/test/manual"
    assert selected["browser.download.folderList"] == 1


def test_offline_or_unmanaged_cannot_inherit_a_directory(monkeypatch):
    warn = Mock()
    monkeypatch.setattr(browser.subprocess, "Popen", warn)
    monkeypatch.setattr(os, "getuid", lambda: 1000)
    monkeypatch.setattr(os, "geteuid", lambda: 1000)
    monkeypatch.setattr(sys, "argv", ["launcher", "--class", "ming-browser", "about:blank"])
    monkeypatch.setenv(browser.VARIABLE, "/mnt/unsafe")
    runs = []
    monkeypatch.setattr(os, "execv", lambda exe, argv: runs.append((exe, argv, os.getenv(browser.VARIABLE))))
    routes = SimpleNamespace(policy=lambda _: {"enabled": False}, MIB=1024**2,
                             lease=Mock(side_effect=ValueError("offline")))
    monkeypatch.setitem(sys.modules, "ming_storage_routes", routes)
    browser.main()
    routes.policy = lambda _: {"enabled": True}
    browser.main()
    assert [r[2] for r in runs] == [None, "ask"]
    assert all(r[:2] == ("/usr/bin/firefox-esr", ["firefox-esr", *sys.argv[1:]]) for r in runs)
    assert warn.call_count == 1


def test_portal_requires_v4_directory_descriptor_no_recipient_no_persistence(tmp_path, monkeypatch):
    root = tmp_path.resolve()
    name = "Ming Downloads"
    target = root/name
    target.mkdir()
    fd = os.open(target, os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW)
    try:
        folder = SimpleNamespace(directory=fd, path=target, verify=Mock())
        doc = Mock()
        doc.Get.return_value = 4
        doc.GetMountPoint.return_value = b"/run/user/1000/doc\0"
        doc.AddFull.return_value = (["f00f"], {})
        def inspect(fd_number):
            flags = fcntl.fcntl(fd_number, fcntl.F_GETFL)
            assert fd_number != fd and not os.get_inheritable(fd_number)
            assert os.path.samestat(os.fstat(fd_number), os.fstat(fd))
            assert flags & os.O_ACCMODE == os.O_RDONLY
            if sys.platform == "linux":
                assert flags & os.O_NOFOLLOW and not flags & os.O_PATH
            return 123
        dbus = SimpleNamespace(SessionBus=Mock(), Interface=lambda *_: doc, types=SimpleNamespace(UnixFd=inspect))
        resolved = Mock(return_value=nullcontext(fd))
        mount = Path("/run/user/1000/doc")
        routes = SimpleNamespace(MIB=1024**2, _directory=resolved, storage=SimpleNamespace(
            mounts=lambda: {mount: ("0:1", "/", "fuse.portal", ())}))
        with monkeypatch.context() as m:
            m.setitem(sys.modules, "dbus", dbus)
            m.setitem(sys.modules, "ming_storage_routes", routes)
            m.setattr(os, "O_PATH", getattr(os, "O_PATH", os.O_RDONLY), raising=False)
            m.setattr(os, "getuid", lambda: 1000)
            m.setattr(Path, "stat", lambda _: os.fstat(fd))
            assert browser.export(folder, root) == "1000/f00f"
            doc.AddFull.assert_called_once_with([123], 9, "", [], signature="ahusas", timeout=6)
            resolved.assert_called_once_with(mount/"f00f"/name)
            assert folder.verify.call_count == 2
            doc.Get.return_value = 3
            with pytest.raises(ValueError, match="不支持"):
                browser.export(folder, root)
            doc.Get.return_value = 4
            doc.AddFull.return_value = (["../../bad"], {})
            with pytest.raises(ValueError, match="异常"):
                browser.export(folder, root)
            (target/"danger").symlink_to(root)
            with pytest.raises(ValueError, match="链接"):
                browser.export(folder, root)
    finally:
        os.close(fd)


def test_portal_descriptor_never_reopens_replaced_name(tmp_path):
    folder = tmp_path/"held"
    folder.mkdir()
    original = os.open(folder, os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW)
    try:
        folder.rename(tmp_path/"moved")
        folder.symlink_to(tmp_path)
        with pytest.MonkeyPatch.context() as m:
            m.setattr(os, "open", lambda *_args, **_kw: pytest.fail("reopened name"))
            duplicate = browser.portal_descriptor(original)
        try:
            assert os.path.samestat(os.fstat(duplicate), os.fstat(original))
            assert not os.path.samestat(os.fstat(duplicate), folder.stat())
        finally:
            os.close(duplicate)
    finally:
        os.close(original)


def test_portal_descriptor_refuses_regular_file_and_path_only(tmp_path, monkeypatch):
    path = tmp_path/"not-a-directory"
    path.touch()
    with path.open("rb") as stream, pytest.raises(ValueError):
        browser.portal_descriptor(stream.fileno())
    root = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        flag = getattr(os, "O_PATH", 1 << 28)
        monkeypatch.setattr(os, "O_PATH", flag, raising=False)
        monkeypatch.setattr(fcntl, "fcntl", lambda *_: flag | os.O_NOFOLLOW)
        with pytest.raises(ValueError):
            browser.portal_descriptor(root)
    finally:
        os.close(root)
