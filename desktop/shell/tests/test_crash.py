#!/usr/bin/env python3
# 职责：`crash.py` 的纯逻辑单测。零 GTK、零真实用户目录（全部走临时 state_base）。
# 契约：无直接条款（M7 Beta 硬化，第三方复核点名"全仓 faulthandler 0 个文件"）。
# 状态：M7 第 1 步
# 负责人：ming-shell
#
# 覆盖重点（每条都对应一个真实的失败场景）：
#   1. 路径约定：必须落在 <state>/ming/crash/，且遵守 XDG_STATE_HOME
#   2. 轮转：只留最近 N 份，不能无限增长；**不能误删别的文件**
#   3. faulthandler：装不上必须返回 False 且**不抛**（桌面不能被日志拖死）
#   4. marker：启动时"先检测旧的再覆盖"的顺序 —— 反了就永远检测不到
#   5. 提示文案：不许出现技术名词（小白看不懂只会更慌）
import os
import importlib.util
import select
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

_HERE = os.path.dirname(os.path.abspath(__file__))
_PKG_ROOT = os.path.dirname(_HERE)
if _PKG_ROOT not in sys.path:
    sys.path.insert(0, _PKG_ROOT)

from ming_shell import crash as C  # noqa: E402
from ming_shell.app import run_until_terminated  # noqa: E402


class _TmpState(unittest.TestCase):
    """每个用例一个临时状态根，互不干扰。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.base = self._tmp.name

    def tearDown(self):
        self._tmp.cleanup()

    def touch_log(self, name, mtime=None):
        d = C.ensure_crash_dir(self.base)
        path = os.path.join(d, name)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("x")
        if mtime is not None:
            os.utime(path, (mtime, mtime))
        return path


class StateDirTests(_TmpState):
    def test_crash_dir_is_under_state_ming_crash(self):
        self.assertEqual(C.crash_dir(self.base),
                         os.path.join(self.base, "crash"))

    def test_resolve_state_base_uses_xdg_state_home(self):
        old = os.environ.get("XDG_STATE_HOME")
        try:
            os.environ["XDG_STATE_HOME"] = "/custom/state"
            self.assertEqual(C.resolve_state_base(), "/custom/state/ming")
        finally:
            if old is None:
                os.environ.pop("XDG_STATE_HOME", None)
            else:
                os.environ["XDG_STATE_HOME"] = old

    def test_resolve_state_base_falls_back_to_local_state(self):
        old = os.environ.pop("XDG_STATE_HOME", None)
        try:
            self.assertTrue(C.resolve_state_base().endswith(
                os.path.join(".local", "state", "ming")))
        finally:
            if old is not None:
                os.environ["XDG_STATE_HOME"] = old

    def test_ensure_crash_dir_creates_dir(self):
        d = C.ensure_crash_dir(self.base)
        self.assertTrue(os.path.isdir(d))

    def test_crash_log_path_none_when_dir_unusable(self):
        # 把 state 根指到一个**文件**上 → makedirs 必然失败 → 必须返回 None 而不是抛。
        blocker = os.path.join(self.base, "blocker")
        with open(blocker, "w", encoding="utf-8") as fh:
            fh.write("x")
        self.assertIsNone(C.crash_log_path(1, 0, state_base=blocker))


class LogNameTests(_TmpState):
    def test_name_contains_pid_and_time(self):
        name = C.crash_log_name(4321, 1793000000)
        self.assertTrue(name.startswith("shell-4321-"))
        self.assertTrue(name.endswith(".log"))

    def test_name_matches_documented_shape(self):
        # 契约就写在模块 docstring 里：<prefix><pid>-<yyyymmdd-HHMMSS>.log
        name = C.crash_log_name(7, 1793000000)
        stem = name[len("shell-"):-len(".log")]
        pid_part, stamp = stem.split("-", 1)
        self.assertEqual(pid_part, "7")
        self.assertRegex(stamp, r"^\d{8}-\d{6}$")


class PruneTests(_TmpState):
    def test_keeps_only_newest_n(self):
        now = time.time()
        for i in range(8):
            self.touch_log("shell-%d-2026010%d-000000.log" % (i, i), now + i)
        removed = C.prune_crash_logs(self.base, keep=5)
        self.assertEqual(removed, 3)
        self.assertEqual(len(C.list_crash_logs(self.base)), 5)

    def test_removes_the_oldest_not_the_newest(self):
        now = time.time()
        paths = [self.touch_log("shell-%d-20260101-000000.log" % i, now + i)
                 for i in range(4)]
        C.prune_crash_logs(self.base, keep=2)
        left = [p for _m, p in C.list_crash_logs(self.base)]
        self.assertIn(paths[2], left)
        self.assertIn(paths[3], left)
        self.assertNotIn(paths[0], left)

    def test_noop_when_under_limit(self):
        self.touch_log("shell-1-20260101-000000.log")
        self.assertEqual(C.prune_crash_logs(self.base, keep=5), 0)

    def test_ignores_files_that_are_not_ours(self):
        now = time.time()
        for i in range(7):
            self.touch_log("shell-%d-20260101-000000.log" % i, now + i)
        foreign = self.touch_log("notes.txt", now - 999)
        C.prune_crash_logs(self.base, keep=1)
        self.assertTrue(os.path.exists(foreign),
                        "不属于 shell-*.log 的文件绝不能删")

    def test_keep_zero_removes_all(self):
        now = time.time()
        for i in range(3):
            self.touch_log("shell-%d-20260101-000000.log" % i, now + i)
        self.assertEqual(C.prune_crash_logs(self.base, keep=0), 3)
        self.assertEqual(C.list_crash_logs(self.base), [])


class FaulthandlerTests(_TmpState):
    def test_enable_returns_true_on_writable_path(self):
        path = os.path.join(self.base, "fh.log")
        self.assertTrue(C.enable_faulthandler(path))
        C.disable_faulthandler()          # 别把测试进程的 handler 留着
        self.assertTrue(os.path.exists(path))

    def test_enable_returns_false_on_unwritable_path(self):
        # 目录不可写 → 必须 False，绝不能抛。
        self.assertFalse(C.enable_faulthandler("/nonexistent-dir-xyz/a.log"))

    def test_enable_returns_false_on_empty_path(self):
        self.assertFalse(C.enable_faulthandler(None))
        self.assertFalse(C.enable_faulthandler(""))


class MarkerTests(_TmpState):
    def test_marker_path_under_crash_dir(self):
        m = C.marker_path(self.base)
        self.assertEqual(os.path.basename(m), C.MARKER_NAME)
        self.assertEqual(os.path.dirname(m), C.crash_dir(self.base))

    def test_no_marker_means_no_previous_crash(self):
        self.assertFalse(C.previous_run_crashed(C.marker_path(self.base)))

    def test_written_marker_means_previous_crash(self):
        m = C.marker_path(self.base)
        self.assertTrue(C.write_marker(m))
        self.assertTrue(C.previous_run_crashed(m))

    def test_clear_marker_resets_detection(self):
        m = C.marker_path(self.base)
        C.write_marker(m)
        self.assertTrue(C.clear_marker(m))
        self.assertFalse(C.previous_run_crashed(m))

    def test_clear_missing_marker_is_false_not_raise(self):
        self.assertFalse(C.clear_marker(C.marker_path(self.base)))

    def test_none_marker_is_safe(self):
        self.assertFalse(C.previous_run_crashed(None))
        self.assertFalse(C.write_marker(None))
        self.assertFalse(C.clear_marker(None))


class HintTests(unittest.TestCase):
    def test_hint_has_no_technical_jargon(self):
        text = C.hint_text("/a/b/shell-1-2.log")
        for bad in ("segfault", "SIGSEGV", "traceback", "Traceback",
                    "core dump", "核心转储", "faulthandler"):
            self.assertNotIn(bad, text, "提示里不该出现 %r" % bad)

    def test_hint_says_it_restarted(self):
        self.assertIn("重新启动", C.hint_text())

    def test_hint_mentions_basename_not_full_path(self):
        text = C.hint_text("/very/long/path/shell-9-1.log")
        self.assertIn("shell-9-1.log", text)
        self.assertNotIn("/very/long/path", text)


class InstallTests(_TmpState):
    def test_install_reports_and_creates_marker(self):
        info = C.install(pid=123, now=1793000000, state_base=self.base)
        self.assertTrue(info["enabled"])
        self.assertTrue(info["log"].endswith(".log"))
        self.assertFalse(info["crashed_before"])       # 首次运行
        self.assertTrue(os.path.exists(info["marker"]))
        C.disable_faulthandler()

    def test_second_install_detects_previous_crash(self):
        C.install(pid=1, now=1793000000, state_base=self.base)
        # 模拟"上一进程崩了、没走到 do_shutdown"：marker 还留着
        info2 = C.install(pid=2, now=1793000010, state_base=self.base)
        self.assertTrue(info2["crashed_before"],
                        "marker 还在 ⇒ 必须判定上次非正常退出")
        C.disable_faulthandler()

    def test_install_prunes_before_opening_new_log(self):
        now = time.time()
        for i in range(7):
            self.touch_log("shell-9%d-20260101-000000.log" % i, now + i)
        info = C.install(pid=99, now=now + 100, state_base=self.base,
                         keep=C.KEEP_LOGS)
        self.assertGreaterEqual(info["pruned"], 2)
        names = [os.path.basename(p) for _m, p in C.list_crash_logs(self.base)]
        self.assertIn(os.path.basename(info["log"]), names)
        self.assertLessEqual(len(names), C.KEEP_LOGS)
        C.disable_faulthandler()

    def test_clean_shutdown_then_install_does_not_report_crash(self):
        info = C.install(pid=1, now=1793000000, state_base=self.base)
        C.clear_marker(info["marker"])          # 模拟 do_shutdown
        info2 = C.install(pid=2, now=1793000010, state_base=self.base)
        self.assertFalse(info2["crashed_before"])
        C.disable_faulthandler()

    def test_install_survives_unusable_state_dir(self):
        blocker = os.path.join(self.base, "blocker2")
        with open(blocker, "w", encoding="utf-8") as fh:
            fh.write("x")
        info = C.install(pid=1, now=0, state_base=blocker)
        self.assertFalse(info["enabled"])
        self.assertIsNone(info["log"])
        self.assertFalse(info["crashed_before"])


class TerminationTests(_TmpState):
    def test_shutdown_audit_records_only_fixed_milestones(self):
        info = C.install(state_base=self.base)
        try:
            C.record_shutdown_event("started")
            C.record_shutdown_event("synthetic private data")
            C.record_shutdown_event("cleared")
            with open(info["log"], encoding="utf-8") as fh:
                self.assertEqual(fh.read().splitlines(), ["ming-shell shutdown: started",
                                                         "ming-shell shutdown: cleared"])
        finally:
            C.disable_faulthandler()

    def test_signal_requests_quit_and_keeps_handler_until_cleanup_finishes(self):
        glib = SimpleNamespace(PRIORITY_HIGH=-100, SOURCE_CONTINUE=True,
                               unix_signal_add=Mock(return_value=23),
                               source_remove=Mock())
        info = C.install(state_base=self.base)
        app = Mock()

        def run(_args):
            priority, signum, callback = glib.unix_signal_add.call_args.args
            self.assertEqual((priority, signum), (-100, signal.SIGTERM))
            self.assertTrue(callback())
            app.quit.assert_called_once_with()
            self.assertTrue(os.path.exists(info["marker"]))
            glib.source_remove.assert_not_called()
            C.clear_marker(info["marker"])
            return 0

        app.run.side_effect = run
        try:
            self.assertEqual(run_until_terminated(app, ["ming-shell"], glib), 0)
            glib.source_remove.assert_called_once_with(23)
            self.assertFalse(C.previous_run_crashed(info["marker"]))
        finally:
            C.disable_faulthandler()

    @unittest.skipUnless(importlib.util.find_spec("gi"), "PyGObject unavailable")
    def test_real_glib_sigterm_clears_marker_but_sigkill_retains_it(self):
        # A headless Gio.Application uses the same GLib signal handling and
        # application shutdown lifecycle as Gtk.Application. The child has no
        # desktop, user credentials, system services or real state directory.
        script = r"""
import sys
from gi.repository import Gio, GLib
from ming_shell import crash
from ming_shell.app import run_until_terminated
app = Gio.Application(flags=Gio.ApplicationFlags.NON_UNIQUE)
info = {}
def startup(app):
    info.update(crash.install(state_base=sys.argv[1]))
    app.hold()
    print('ready', flush=True)
def shutdown(app):
    crash.clear_marker(info['marker'])
app.connect('startup', startup)
app.connect('shutdown', shutdown)
sys.exit(run_until_terminated(app, ['ming-shell-test'], GLib))
"""
        for signum, expected_crash in ((signal.SIGTERM, False), (signal.SIGKILL, True)):
            with self.subTest(signal=signum):
                state = os.path.join(self.base, str(signum))
                proc = subprocess.Popen([sys.executable, "-c", script, state],
                                        cwd=_PKG_ROOT, stdout=subprocess.PIPE,
                                        stderr=subprocess.PIPE, universal_newlines=True)
                try:
                    self.assertTrue(select.select([proc.stdout], [], [], 10)[0],
                                    "Child did not become ready")
                    self.assertEqual(proc.stdout.readline().strip(), "ready")
                    marker = C.marker_path(state)
                    self.assertTrue(os.path.exists(marker))
                    proc.send_signal(signum)
                    _, stderr = proc.communicate(timeout=10)
                    expected_rc = -signal.SIGKILL if expected_crash else 0
                    self.assertEqual(proc.returncode, expected_rc, stderr)
                    self.assertEqual(C.previous_run_crashed(marker), expected_crash)
                    next_run = C.install(state_base=state)
                    self.assertEqual(next_run["crashed_before"], expected_crash)
                finally:
                    if proc.poll() is None:
                        proc.kill()
                    proc.communicate(timeout=5)
                    C.disable_faulthandler()


if __name__ == "__main__":
    unittest.main()
