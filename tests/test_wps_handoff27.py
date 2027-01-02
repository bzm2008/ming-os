"""Synthetic, offline. Real browser, network, packages and installation are forbidden."""

from contextlib import ExitStack
import errno
import hashlib
import importlib.util
import os
from pathlib import Path
import signal
import stat
import subprocess
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch


MODULE = Path(__file__).resolve().parents[1] / "assets/ming_wps_handoff.py"
SPEC = importlib.util.spec_from_file_location("wps_handoff", MODULE)
wps = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(wps)
DATA = b"offline synthetic fixture only"
FIELDS = b"Version: 12.1.2.30327.AK.preread.sw\nPackage: wps-office\nArchitecture: amd64\n"


class Pins(unittest.TestCase):
    def test_project_sample(self):
        self.assertEqual(wps.SITE, "https://linux.wps.cn/")
        self.assertEqual(wps.SHA256, "7b3b25acb55f66471981e2884990c235013feb097214e833815eb6cc19e988be")
        self.assertEqual(wps.SIZE, 574534378)
        self.assertEqual((wps.PACKAGE, wps.VERSION, wps.ARCH),
                         ("wps-office", "12.1.2.30327.AK.preread.sw", "amd64"))

    def test_privileged_session_denied_before_writes(self):
        with patch.object(wps.os, "getuid", return_value=0), self.assertRaises(wps.HandoffError):
            wps.download()


class Handoff(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.home = Path(stack.enter_context(tempfile.TemporaryDirectory())).resolve()
        self.cache = self.home / ".cache"
        self.manual = self.home / "chosen.deb"
        self.manual.write_bytes(DATA)
        self.browser = SimpleNamespace(pid=85241, poll=lambda: None, wait=lambda timeout: 0)
        self.fields = FIELDS
        self.files = {"official.deb": DATA}
        stack.enter_context(patch.object(wps.Path, "home", return_value=self.home))
        stack.enter_context(patch.object(wps, "_require_user"))
        stack.enter_context(patch.multiple(wps, SIZE=len(DATA), SHA256=hashlib.sha256(DATA).hexdigest(),
                                           _CHUNK=7, _MARGIN=11))
        # Only the handoff owns this synthetic clock/browser. GTK and
        # background jobs in the same interpreter can sleep during Popen.
        for name in ("subprocess", "time", "os", "shutil"):
            private = SimpleNamespace(**vars(getattr(wps, name)))
            stack.enter_context(patch.object(wps, name, private))
        self.origin = stack.enter_context(patch.object(wps.os, "getxattr", create=True,
                                                      side_effect=OSError(errno.ENODATA, "unavailable")))
        self.launch = stack.enter_context(patch.object(wps.subprocess, "Popen", side_effect=self.open_window))
        self.read = stack.enter_context(patch.object(wps.subprocess, "run", side_effect=self.metadata))
        self.stop = stack.enter_context(patch.object(wps.os, "killpg"))
        self.sleep = stack.enter_context(patch.object(wps.time, "sleep"))

    def open_window(self, argv, **kwargs):
        root = self.private = Path(kwargs["cwd"])
        self.assertEqual(argv, ["/usr/bin/firefox-esr", "--no-remote", "--new-instance", "--profile",
                                str(root / "profile"), "--private-window", "https://linux.wps.cn/"])
        self.assertTrue(kwargs["start_new_session"])
        self.assertFalse(kwargs.get("shell"))
        self.assertEqual(kwargs["stdout"], subprocess.DEVNULL)
        self.assertEqual(kwargs["stderr"], subprocess.DEVNULL)
        self.assertEqual(kwargs["env"]["HOME"], str(root))
        self.assertEqual(stat.S_IMODE(root.stat().st_mode), 0o700)
        prefs = (root / "profile/user.js").read_text()
        self.assertIn('user_pref("browser.privatebrowsing.autostart", true);', prefs)
        self.assertIn(str(root / "Downloads"), prefs)
        self.assertNotIn('browser.safebrowsing', prefs)
        for name, body in self.files.items():
            (root / "Downloads" / name).write_bytes(body)
        return self.browser

    def metadata(self, argv, **kwargs):
        fd, = kwargs["pass_fds"]
        self.assertEqual(argv, ["/usr/bin/dpkg-deb", "--field", "/proc/self/fd/%d" % fd,
                                "Package", "Version", "Architecture"])
        self.assertEqual(os.pread(fd, 500, 0), DATA)
        return SimpleNamespace(stdout=self.fields)

    def refused(self, code, call, *args, **kwargs):
        with self.assertRaises(wps.HandoffError) as caught:
            call(*args, **kwargs)
        self.assertEqual(caught.exception.code, code)
        self.assertNotIn("sensitive-token", str(caught.exception))
        self.assertFalse(list(self.cache.glob("ming-wps-*")))

    def test_private_browser_to_review_only(self):
        unrelated = self.home / "Downloads"
        unrelated.mkdir()
        (unrelated / "other.deb").write_bytes(b"unrelated")
        self.origin.side_effect = [
            ("https://" + wps._CDN + wps._PATH + "?key=sensitive-token").encode(), wps.SITE.encode()]
        progress = []
        result = wps.download(progress=lambda *args: progress.append(args))
        self.assertEqual(result.path.read_bytes(), DATA)
        self.assertTrue(result.check())
        self.assertEqual(stat.S_IMODE(result.path.stat().st_mode), 0o400)
        self.assertEqual(progress[-1], (len(DATA), len(DATA)))
        self.assertFalse(self.private.exists())
        self.assertEqual((unrelated / "other.deb").read_bytes(), b"unrelated")
        self.read.assert_called_once()
        self.stop.assert_called_once_with(self.browser.pid, signal.SIGTERM)
        result.cleanup()
        result.cleanup()
        self.refused("file_changed", result.check)

    def test_explicit_manual_copy_does_not_move_original(self):
        result = wps.verify_local(self.manual)
        self.launch.assert_not_called()
        self.assertNotEqual(result.path.stat().st_ino, self.manual.stat().st_ino)
        self.manual.write_bytes(b"other")
        self.assertEqual(result.path.read_bytes(), DATA)
        result.path.unlink()
        result.path.write_bytes(DATA)
        with self.assertRaises(wps.HandoffError):
            result.check()
        result.cleanup()
        self.assertEqual(self.manual.read_bytes(), b"other")

    def test_reject_unexpected_origin_without_disclosing_value(self):
        self.origin.side_effect = None
        for url in ("http://" + wps._CDN + wps._PATH, "https://third.example" + wps._PATH,
                    "https://user@" + wps._CDN + wps._PATH, "https://" + wps._CDN + "/wrong"):
            self.origin.return_value = (url + "?key=sensitive-token").encode()
            self.refused("origin_mismatch", wps.verify_local, self.manual)
        self.read.assert_not_called()

    def test_unexpected_referrer_denied(self):
        self.origin.side_effect = [("https://" + wps._CDN + wps._PATH).encode(),
                                   b"https://third.example/?key=sensitive-token"]
        self.refused("origin_mismatch", wps.download)
        self.read.assert_not_called()

    def test_reject_aliases_and_special_files(self):
        for name, kind in (("link.deb", "symlink"), ("hard.deb", "hard"), ("pipe.deb", "fifo")):
            path = self.home / name
            if kind == "symlink":
                path.symlink_to(self.manual)
            elif kind == "hard":
                os.link(self.manual, path)
            else:
                os.mkfifo(path)
            self.refused("file_changed", wps.verify_local, path)
            path.unlink()
        self.read.assert_not_called()

    def test_reject_unsafe_cache(self):
        self.cache.symlink_to(self.home)
        self.refused("unsafe_cache", wps.download)
        self.launch.assert_not_called()

    def test_short_wrong_bytes_and_wrong_download_type(self):
        self.files = {"other.rpm": DATA}
        self.refused("invalid_package", wps.download)
        self.files = {"one.deb": DATA, "two.deb": DATA}
        self.refused("size_mismatch", wps.download)
        self.files = {"short.deb": DATA[:-1]}
        self.refused("size_mismatch", wps.download)
        self.files = {"wrong.deb": b"X" + DATA[1:]}
        self.refused("integrity_failed", wps.download)
        self.read.assert_not_called()

    def test_wrong_metadata_or_dpkg_unavailable(self):
        for old in (b"wps-office", b"amd64", b"30327"):
            self.fields = FIELDS.replace(old, b"wrong")
            self.refused("identity_mismatch", wps.verify_local, self.manual)
        self.read.side_effect = subprocess.TimeoutExpired("dpkg-deb", 15)
        self.refused("invalid_package", wps.verify_local, self.manual)

    def test_source_replacement_during_copy(self):
        def replace(*_):
            other = self.home / "other.deb"
            other.write_bytes(DATA)
            other.replace(self.manual)
        self.refused("file_changed", wps.verify_local, self.manual, progress=replace)
        self.read.assert_not_called()

    def test_target_mutation_during_metadata_check(self):
        def replace(*args, **kwargs):
            path, = self.cache.glob("ming-wps-check-*/wps-office.deb")
            path.unlink()
            path.write_bytes(DATA)
            return self.metadata(*args, **kwargs)
        self.read.side_effect = replace
        self.refused("file_changed", wps.download)

    def test_browser_fixture_is_private_to_handoff(self):
        self.assertIsNot(time.sleep, self.sleep)
        self.assertIsNot(subprocess.Popen, self.launch)
        self.assertIsNot(os.killpg, self.stop)
        time.sleep(0)
        self.sleep.assert_not_called()
        self.launch.assert_not_called()

    def test_download_directory_swapped_with_personal_folder(self):
        personal = self.home / "Downloads"
        personal.mkdir()
        keep = personal / "other.deb"
        keep.write_bytes(DATA)
        def replace(_):
            folder = self.private / "Downloads"
            folder.rename(self.private / "old")
            folder.symlink_to(personal)
        self.sleep.side_effect = replace
        def open_with_unrelated_tick(*args, **kwargs):
            time.sleep(0)
            return self.open_window(*args, **kwargs)
        self.launch.side_effect = open_with_unrelated_tick
        self.refused("file_changed", wps.download)
        self.sleep.assert_called_once_with(0.4)
        self.assertEqual(keep.read_bytes(), DATA)
        self.read.assert_not_called()

    def test_file_swapped_when_profile_exits(self):
        def replace(timeout):
            path = self.private / "Downloads/official.deb"
            path.unlink()
            path.write_bytes(DATA)
        self.browser.wait = replace
        self.refused("file_changed", wps.download)
        self.read.assert_not_called()

    def test_final_file_waits_for_completion(self):
        self.files = {"file.deb": b"", "file.deb.part": DATA}
        def finish(_):
            folder = self.private / "Downloads"
            if (folder / "file.deb.part").exists():
                (folder / "file.deb.part").replace(folder / "file.deb")
        self.sleep.side_effect = finish
        result = wps.download(timeout=2)
        self.assertTrue(result.check())
        result.cleanup()

    def test_cancel_mid_copy_and_hung_browser(self):
        event = threading.Event()
        self.refused("cancelled", wps.verify_local, self.manual, cancel=event,
                     progress=lambda *_: event.set())
        self.read.assert_not_called()
        self.browser.wait = lambda timeout: (_ for _ in ()).throw(subprocess.TimeoutExpired("esr", timeout))
        self.refused("browser_busy", wps.download)
        self.assertEqual([call.args for call in self.stop.call_args_list],
                         [(self.browser.pid, signal.SIGTERM), (self.browser.pid, signal.SIGKILL)])
        self.read.assert_not_called()

    def test_incomplete_and_cancelled(self):
        self.files = {"file.deb": b"", "file.abc.deb.part": DATA[:-1]}
        event = threading.Event()
        self.sleep.side_effect = lambda _: event.set()
        self.refused("cancelled", wps.download, cancel=event)
        self.stop.assert_called_once_with(self.browser.pid, signal.SIGTERM)
        self.browser.poll = lambda: 0
        self.refused("cancelled", wps.download)
        self.stop.assert_called_once()
        self.read.assert_not_called()

    def test_time_limit_and_browser_failure(self):
        self.refused("timeout", wps.download, timeout=0)
        self.launch.assert_not_called()
        self.launch.side_effect = FileNotFoundError()
        self.refused("browser_unavailable", wps.download)
        self.stop.assert_not_called()

    def test_timed_out_session_ends_only_its_own_process_group(self):
        self.files = {}
        # Do not replace the process-wide monotonic clock used by GTK,
        # subprocess and the test runner. Expire only after browser startup.
        timer = SimpleNamespace(monotonic=lambda: 3 if self.launch.called else 1, sleep=self.sleep)
        with patch.object(wps, "time", timer):
            self.refused("timeout", wps.download, timeout=1)
        self.launch.assert_called_once()
        self.read.assert_not_called()
        self.stop.assert_called_once_with(self.browser.pid, signal.SIGTERM)

    def test_disk_full_before_browser_or_during_write(self):
        with patch.object(wps.shutil, "disk_usage", return_value=SimpleNamespace(free=0)):
            self.refused("insufficient_space", wps.download)
        self.launch.assert_not_called()
        with patch.object(wps.os, "fsync", side_effect=OSError(errno.ENOSPC, "full")):
            self.refused("insufficient_space", wps.download)
        self.read.assert_not_called()
