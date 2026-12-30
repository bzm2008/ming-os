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
const run = (token, manual, env = {}) => {
  const prefs = {...manual};
  vm.runInNewContext(code, {
    getenv: k => k === "MING_ESR_DOWNLOAD_PORTAL" ? token : env[k],
    getPref: k => prefs[k] ?? null,
    defaultPref: (k,v) => {prefs[k] ??= v;}
  });
  return prefs;
};
console.log(JSON.stringify([run(""),run("ask"),run("1000/f00f"),run("1000/../abc"),run("1000/f00f", {"browser.download.dir":"/home/test/manual", "browser.download.folderList":1}),
  run("1000/f00f", {"widget.use-xdg-desktop-portal.file-picker":1}),
  ...[{FLATPAK_ID:"id"}, {SNAP:"path"}, {GTK_USE_PORTAL:"1"}].map(e=>run("1000/f00f",false,e))]));
"""
    result = subprocess.run(["node", "-e", program], input=source, stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, check=True, timeout=10)
    empty, ask, auto, unsafe, selected, forced, *containers = json.loads(result.stdout)
    assert empty == {}
    assert ask == unsafe == {"browser.download.useDownloadDir": False}
    assert containers == [ask, ask, ask]
    assert forced == {**ask, "widget.use-xdg-desktop-portal.file-picker": 1}
    assert "widget.use-xdg-desktop-portal.file-picker" not in selected
    assert auto == {**ask, "browser.download.folderList": 2,
                    "widget.use-xdg-desktop-portal.file-picker": 0,
                    "browser.download.dir": "/run/user/1000/doc/f00f/Ming Downloads"}
    assert selected["browser.download.dir"] == "/home/test/manual"
    assert selected["browser.download.folderList"] == 1


def test_default_policy_checks_permissions_without_loading_copy_or_history_tools(tmp_path):
    # A separate interpreter keeps the result independent of pytest's imports.
    program = """
import json
import runpy
import sys
from pathlib import Path

launch = runpy.run_path(sys.argv[1])
sys.path.insert(0, sys.argv[2])
import ming_storage_routes as routes

home = Path.home()
assert launch["preference"](home, routes) is None
assert not list(home.iterdir())
area = home / ".config/ming-os"
area.parent.mkdir(mode=0o700)
area.mkdir(mode=0o700)
policy = area / routes.POLICY
policy.write_text(json.dumps(routes.DEFAULT))
policy.chmod(0o600)
assert launch["preference"](home, routes) is None
policy.chmod(0o644)
try:
    launch["preference"](home, routes)
except ValueError:
    pass
else:
    raise AssertionError("accepted an insecure disabled policy")
assert not {"subprocess", "tempfile", "mimetypes", "xml.etree.ElementTree"} & sys.modules.keys()
"""
    subprocess.run([sys.executable, "-I", "-B", "-S", "-c", program,
                    BROWSER/"storage-launch.py", ROOT/"assets"],
                   env={"HOME": str(tmp_path.resolve())}, timeout=10, check=True)


def test_offline_or_unmanaged_cannot_inherit_a_directory(monkeypatch):
    warn = Mock()
    monkeypatch.setattr(subprocess, "Popen", warn)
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


@pytest.fixture
def diagnostic(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location("storage_browser_qa", ROOT/"tools/vm27/storage_browser.py")
    qa = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(qa)
    monkeypatch.setattr(qa, "HOME", tmp_path)
    monkeypatch.setattr(qa, "DIAGNOSTIC", tmp_path / "diagnostic.json")
    return qa


@pytest.mark.parametrize("manual,recent", [(False, False), (True, False), (False, True), (True, True)])
def test_manual_and_last_directory_evidence_export_no_values(diagnostic, manual, recent):
    qa = diagnostic
    profile = qa.HOME/".mozilla/firefox/new.default-esr"
    profile.mkdir(parents=True)
    if manual:
        (profile/"prefs.js").write_text('user_pref("browser.download.dir", "/private/fixture");\n')
    if recent:
        with qa.closing(qa.sqlite3.connect(profile/"content-prefs.sqlite")) as conn:
            conn.executescript("""
                CREATE TABLE settings(id INTEGER, name TEXT);
                CREATE TABLE prefs(settingID INTEGER, value TEXT);
                INSERT INTO settings VALUES (2, 'browser.download.lastDir');
                INSERT INTO prefs VALUES (2, '/private/last-export');
            """)
    report = qa.baseline()
    qa.profile_evidence(report)
    assert report["profile_state"] == 1 + manual + 2*recent
    assert report["manual_pref"] is manual and report["last_directory"] is recent
    qa.save_report(report)
    data = qa.DIAGNOSTIC.read_bytes()
    assert len(data) < 1024 and b"private" not in data and b"/" not in data
    with pytest.raises(RuntimeError):
        qa.safe_json(dict(report, path="/private"))
    with pytest.raises(RuntimeError):
        qa.safe_json(dict(report, export_state="sensitive error"))


def test_qa_disallows_untrusted_profile_links(diagnostic):
    qa = diagnostic
    profile = qa.HOME/".mozilla/firefox/test"
    profile.mkdir(parents=True)
    (profile/"prefs.js").symlink_to(qa.HOME/"unrelated")
    report = qa.baseline()
    qa.profile_evidence(report)
    assert report["profile_state"] == 5 and not report["manual_pref"]


def test_portal_diagnostic_separates_unavailable_unsupported_and_rejected(diagnostic, tmp_path, monkeypatch):
    qa = diagnostic
    folder = tmp_path / "Ming Downloads"
    folder.mkdir()
    monkeypatch.setattr(qa, "FOLDER", folder)
    monkeypatch.setattr(qa, "ROOT", tmp_path)
    monkeypatch.setattr(os, "O_PATH", getattr(os, "O_PATH", 0), raising=False)
    doc = Mock()
    doc.Get.return_value = 3

    class Rejected(Exception):
        pass

    dbus = SimpleNamespace(SessionBus=Mock(), Interface=lambda *_: doc, types=SimpleNamespace(UnixFd=lambda n:n),
                           ByteArray=bytes, DBusException=Rejected)
    doc.Lookup.return_value = "ab12"
    doc.Info.return_value = (os.fsencode(folder), {})
    doc.AddFull.side_effect = Rejected("Invalid fd passed /private")
    replay = Mock(side_effect=Rejected("Invalid fd passed /private"))
    monkeypatch.setattr(qa.runpy, "run_path", lambda _: {"INTERFACE":"test", "export":replay})
    monkeypatch.setitem(sys.modules, "dbus", dbus)
    mount = Path(f"/run/user/{os.getuid()}/doc")
    directory = os.open(folder, os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW)
    try:
        verified = SimpleNamespace(path=folder, directory=directory)
        routes = SimpleNamespace(MIB=1024**2, storage=SimpleNamespace(
            mounts=lambda: {mount: ("0:1", "/", "fuse.portal", ())}),
            lease=lambda *_:nullcontext(verified))
        monkeypatch.setitem(sys.modules, "ming_storage_routes", routes)
        report = qa.baseline()
        qa.probe_portal(report)
        assert report["export_state"] == 4
        doc.Get.side_effect = Rejected("no service")
        qa.probe_portal(report)
        assert report["export_state"] == 3
        doc.Get.side_effect = None
        doc.Get.return_value = 5
        qa.probe_portal(report)
        assert report["export_state"] == 8 and report["old_fd_rejected"] and report["existing_export"]
        assert b"private" not in qa.safe_json(report)
        replay.side_effect = None
        replay.return_value = "1000/ab12"
        monkeypatch.setattr(os, "access", lambda *_:True)
        qa.probe_portal(report)
        assert report["export_state"] == 12 and report["target_verified"] and report["fuse_ready"]
    finally:
        os.close(directory)
