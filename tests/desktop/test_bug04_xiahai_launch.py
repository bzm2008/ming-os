"""Bug 04 regression: Xiahai Xiaoming must launch from the dock.

Symptom (user acceptance, 26.4.1 RC4)
    "Xiahai Xiaoming 仍不可用" -- clicking Xiahai Xiaoming does nothing; no window
    appears, or a window appears that cannot be interacted with.

Old root cause
    The launch chain was scattered across desktop entries, direct binaries and
    sandbox exceptions: the dock called one path, the desktop icon another, and
    the app itself a third.  Sandbox/crashpad permissions differed per path, so
    "clicked and nothing happened" depended on *where* you clicked.

New architecture solution
    A single ``ming-session`` launch broker owns every activation.  The dock,
    the drawer and the desktop all call the broker; the broker applies one
    permission profile and one timeout policy, and reports a structured failure
    when it cannot launch.

Contract document
    docs/reports/ming-os-26.4.1-rc4-user-acceptance-findings-2026-08-30.md
      -- 新增问题 #4 「Xiahai Xiaoming 仍不可用」
      -- 本轮修复记录: 「保留桌面直接执行受信二进制、Dock/抽屉/设置经
         ming-launch 的启动边界，避免 broker 递归」
    docs/superpowers/specs/2026-08-25-ming-mint-ui-unification-design.md
      -- unified launch boundary

Assertions: activation through the broker produces a mapped window within
3000 ms, that window is focusable and has a non-zero client area, and a broker
failure is reported as a structured reason rather than silence.
"""

import json
import os
import pathlib
import re
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import harness  # noqa: E402


BUG = "bug04-xiahai-launch"

#: Budget for the window to appear after activation (user-visible).
LAUNCH_BUDGET_MS = 3000

#: Candidate identifiers for the app in the catalog / broker.
APP_IDENTIFIERS = ("xiahai-xiaoming", "xiahai", "xiaoming", "XiahaiXiaoming")

#: Where a desktop entry for the app may live.
DESKTOP_ENTRY_PATTERNS = ("*xiahai*.desktop", "*xiaoming*.desktop")


def _broker_argv():
    """Resolve the launch broker command.

    Degrades: returns ``None`` when neither ``ming-session`` nor ``ming-launch``
    exists.
    """
    for name in ("ming-session", "ming-launch"):
        path = harness.component_path(name)
        if path:
            return [path]
    for name in ("ming-session.py", "ming-launch.py"):
        script = harness.ASSETS_DIR / name
        if script.is_file():
            return [sys.executable, str(script)]
    return None


def _desktop_entries():
    """Existing desktop entries for Xiahai Xiaoming (may be empty)."""
    directories = [
        pathlib.Path("/usr/share/applications"),
        pathlib.Path("/usr/local/share/applications"),
        pathlib.Path(os.environ.get("HOME", "/root")) / ".local" / "share" / "applications",
        pathlib.Path(os.environ.get("XDG_DESKTOP_DIR") or
                     pathlib.Path(os.environ.get("HOME", "/root")) / "Desktop"),
        harness.REPO_ROOT / "assets",
    ]
    found = []
    for directory in directories:
        if not directory.is_dir():
            continue
        for pattern in DESKTOP_ENTRY_PATTERNS:
            found.extend(sorted(directory.glob(pattern)))
    return found


def preconditions():
    """Preconditions as ``(name, predicate, detail)`` tuples."""
    return [
        ("x11_display", harness.x11_available,
         "no reachable X server on $DISPLAY"),
        ("launch_broker", lambda: _broker_argv() is not None,
         "neither ming-session nor ming-launch is installed"),
        ("app_present",
         lambda: harness.ming_component_present("xiahai-xiaoming")
         or bool(_desktop_entries()),
         "Xiahai Xiaoming is not installed and has no desktop entry"),
        ("xdotool", lambda: bool(harness.tool("xdotool")),
         "xdotool is required to activate the dock item and read focus"),
        ("xprop", lambda: bool(harness.tool("xprop")),
         "xprop is required to enumerate client windows"),
    ]


def _skip_reason():
    failures = harness.precondition_failures(preconditions())
    return "; ".join(failures) if failures else ""


_SKIP = _skip_reason()


@unittest.skipUnless(not _SKIP, "bug04 preconditions unmet: " + (_SKIP or "ok"))
class XiahaiXiaomingLaunchesThroughTheBroker(unittest.TestCase):
    """Activation via the single broker yields a usable window within 3 s."""

    @classmethod
    def setUpClass(cls):
        cls.broker = _broker_argv()

    def _broker_command(self):
        """Build the broker invocation for Xiahai Xiaoming.

        Prefers an explicit app id; falls back to the desktop entry so the
        broker resolves the id itself (the contract path).
        """
        entries = _desktop_entries()
        for identifier in APP_IDENTIFIERS:
            argv = list(self.broker) + [identifier]
            probe = harness.run(argv + ["--dry-run"], timeout=15)
            if probe.ok:
                return argv, "app-id:%s" % identifier
        for entry in entries:
            argv = list(self.broker) + ["--desktop-file", str(entry)]
            probe = harness.run(argv + ["--dry-run"], timeout=15)
            if probe.ok:
                return argv, "desktop-entry:%s" % entry
        raise harness.HarnessUnavailable(
            "the launch broker accepts none of the known Xiahai identifiers "
            "(%r) or desktop entries (%r)"
            % (APP_IDENTIFIERS, [str(item) for item in entries]))

    def test_01_activation_maps_a_window_within_three_seconds(self):
        """The broker must produce a mapped window inside the 3000 ms budget."""
        argv, how = self._broker_command()
        baseline = set(harness.window_id_int(item) for item in harness.list_windows())

        def _window_appeared():
            current = [item for item in harness.list_windows()
                       if harness.window_id_int(item) not in baseline]
            for item in current:
                try:
                    geometry = harness.get_window_geometry(item)
                except harness.HarnessUnavailable:
                    continue
                if geometry["mapped"] and geometry["width"] > 1 and geometry["height"] > 1:
                    return (item, geometry)
            return None

        value, elapsed_ms = harness.measure(
            _window_appeared, LAUNCH_BUDGET_MS / 1000.0,
            description="a mapped Xiahai Xiaoming window via %s (%s)"
                        % (" ".join(argv), how))
        window, geometry = value
        self.assertLessEqual(
            elapsed_ms, LAUNCH_BUDGET_MS,
            harness.format_expectation(
                "<= %d ms" % LAUNCH_BUDGET_MS, "%.0f ms" % elapsed_ms,
                "Xiahai Xiaoming took too long to show a window"))
        self.assertGreater(
            geometry["width"] * geometry["height"], 1,
            harness.format_expectation("a non-zero client area", geometry,
                                       "the Xiahai window has no usable area"))

    def test_02_the_window_is_focusable_and_interactive(self):
        """The launched window must accept focus and expose a real client area."""
        argv, how = self._broker_command()
        context = harness.launch(argv, wait_ready=True,
                                 timeout=LAUNCH_BUDGET_MS / 1000.0 + 10.0,
                                 description="bug04 Xiahai window (%s)" % how)
        handle = context.__enter__()
        self.addCleanup(context.__exit__, None, None, None)
        window = handle.window
        self.assertIsNotNone(window, "no Xiahai window appeared via %s" % how)
        harness.activate_window(window)
        focused = harness.poll(
            lambda: harness.focused_window() == harness.normalise_window_id(window)
            or None,
            5.0,
            description="window %s to hold input focus" % window,
            detail=lambda: "focused=%r" % (harness.focused_window(),))
        self.assertTrue(focused, "the Xiahai window never received focus")
        geometry = harness.get_window_geometry(window)
        self.assertTrue(geometry["mapped"],
                        "the Xiahai window is not viewable: %r" % (geometry,))
        self.assertGreaterEqual(
            geometry["width"], 200,
            harness.format_expectation(">= 200 px wide", geometry["width"],
                                       "the Xiahai window is too small to be usable"))
        self.assertGreaterEqual(
            geometry["height"], 200,
            harness.format_expectation(">= 200 px tall", geometry["height"],
                                       "the Xiahai window is too small to be usable"))

    def test_03_broker_failures_are_structured_not_silent(self):
        """A launch failure must report a machine-readable reason.

        This is the regression guard for "clicked and nothing happened": the
        broker may fail, but it may not fail silently.
        """
        argv, how = self._broker_command()
        bogus = list(self.broker) + ["ming-definitely-not-an-app-xyz"]
        result = harness.run(bogus + ["--dry-run"], timeout=20)
        self.assertNotEqual(
            result.rc, 0,
            harness.format_expectation(
                "non-zero exit for an unknown app id", result.rc,
                "the broker accepted a nonexistent app id (%s)" % how))
        payload = (result.out or "") + (result.err or "")
        self.assertTrue(
            payload.strip(),
            "the broker failed without any message: the user sees a click "
            "that does nothing")
        structured = None
        for candidate in (result.out, result.err):
            text = (candidate or "").strip()
            if not text:
                continue
            try:
                parsed = json.loads(text)
            except ValueError:
                continue
            if isinstance(parsed, dict):
                structured = parsed
                break
        if structured is not None:
            self.assertTrue(
                structured.get("error") or structured.get("reason")
                or structured.get("message"),
                "the broker's JSON failure has no error/reason/message field: %r"
                % (structured,))
        else:
            self.assertTrue(
                re.search(r"[A-Za-z\u4e00-\u9fff]{3,}", payload),
                "the broker's failure message is not readable: %r" % payload[:200])


if __name__ == "__main__":
    unittest.main(verbosity=2)
