"""Bug 03 regression: the terminal must have a working close control.

Symptom (user acceptance, 26.4.1 RC4)
    "终端没有关闭键" -- the terminal window has no visible close button, so the
    only way out is a keyboard shortcut or killing the process.

Old root cause
    The terminal relied on the Xfwm4 server-side titlebar plus theme resources.
    When the theme asset was missing (and once xfwm4 stopped owning the frame)
    the close button disappeared entirely -- the app never drew one itself.

New architecture solution
    Client-side decorations (CSD): the terminal draws its own titlebar with an
    explicit close control, so the control exists regardless of WM or theme.

Contract document
    docs/reports/ming-os-26.4.1-rc4-user-acceptance-findings-2026-08-30.md
      -- 新增问题 #3 「终端没有关闭键」
    docs/superpowers/specs/2026-08-25-ming-mint-ui-unification-design.md
      -- CSD / UI unification (self-drawn titlebar)

Assertions: a visible close control exists (AT-SPI node, or a drawn titlebar
affordance proven by a pixel change), and activating it both removes the window
from ``_NET_CLIENT_LIST`` and ends the process.  A third assertion proves the
control survives zero frame extents, i.e. it is client-side and not inherited
from the window manager.

Skipped when no terminal can be launched or nothing can observe the control.
"""

import pathlib
import re
import sys
import tempfile
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import harness  # noqa: E402


BUG = "bug03-terminal-close"

#: Time allowed for the close control to be found and to take effect.
CLOSE_FIND_TIMEOUT = 8.0
CLOSE_ACTUATE_TIMEOUT = 5.0

#: Height of the titlebar strip inspected by the pixel fallback.
TITLEBAR_STRIP_HEIGHT = 48

#: Fraction of the titlebar strip that must change when the pointer hovers the
#: close control for the pixel path to count it as a real, drawn affordance.
CLOSE_PIXEL_MIN_RATIO = 0.001

#: Names/roles that identify a close control in the accessibility tree.
CLOSE_NAME_PATTERN = re.compile(r"关闭|close|quit|退出|^\s*[×✕x]\s*$",
                                re.IGNORECASE)
CLOSE_ROLES = ("push button", "button", "toggle button", "menu item")


def _terminal_argv():
    """Resolve the terminal command, preferring the Ming entry point.

    Degrades: returns ``None`` when nothing is launchable.
    """
    path = harness.component_path("ming-terminal")
    if path:
        return [path]
    for candidate in ("ming-terminal", "xfce4-terminal", "gnome-terminal",
                      "xterm", "x-terminal-emulator"):
        found = harness.tool(candidate)
        if found:
            return [found]
    script = harness.ASSETS_DIR / "ming-terminal.py"
    if script.is_file():
        return [sys.executable, str(script)]
    return None


def preconditions():
    """Preconditions as ``(name, predicate, detail)`` tuples."""
    return [
        ("x11_display", harness.x11_available,
         "no reachable X server on $DISPLAY"),
        ("terminal_installed", lambda: _terminal_argv() is not None,
         "no terminal binary (ming-terminal/xterm/...) is available"),
        ("close_observable",
         lambda: harness.accessibility_available() or harness.screenshot_available(),
         "need AT-SPI (accessibility tree) or a screenshot tool to observe the "
         "close control"),
        ("xprop", lambda: bool(harness.tool("xprop")),
         "xprop is required to prove the window left _NET_CLIENT_LIST"),
        ("xdotool", lambda: bool(harness.tool("xdotool")),
         "xdotool is required to click the close control"),
    ]


def _skip_reason():
    failures = harness.precondition_failures(preconditions())
    return "; ".join(failures) if failures else ""


_SKIP = _skip_reason()


@unittest.skipUnless(not _SKIP, "bug03 preconditions unmet: " + (_SKIP or "ok"))
class TerminalHasAWorkingCloseControl(unittest.TestCase):
    """A visible close control exists and actually closes the terminal."""

    @classmethod
    def setUpClass(cls):
        cls.argv = _terminal_argv()

    def _open_terminal(self):
        context = harness.launch(self.argv, wait_ready=True, timeout=20.0,
                                 description="bug03 terminal window")
        handle = context.__enter__()
        self.addCleanup(context.__exit__, None, None, None)
        self.assertIsNotNone(handle.window, "the terminal never mapped a window")
        return handle

    # -- observation helpers ----------------------------------------------
    def _close_control_node(self, window):
        """AT-SPI node of a visible close control inside ``window``, or ``None``.

        Degrades: returns ``None`` when AT-SPI is unavailable so the caller can
        fall back to the pixel path (never raises).
        """
        try:
            nodes = harness.accessible_nodes()
            geometry = harness.get_window_geometry(window)
        except harness.HarnessUnavailable:
            return None
        for node in nodes:
            if not node.get("showing") or node.get("w", 0) <= 0 or node.get("h", 0) <= 0:
                continue
            if not (geometry["x"] <= node["x"] <= geometry["x"] + geometry["width"]
                    and geometry["y"] <= node["y"] <= geometry["y"] + geometry["height"]):
                continue
            if node.get("role") not in CLOSE_ROLES:
                continue
            label = "%s %s" % (node.get("name", ""), node.get("description", ""))
            if CLOSE_NAME_PATTERN.search(label):
                return node
        return None

    def _wait_close_control(self, window):
        """Poll for an accessible close control; ``None`` when AT-SPI cannot help.

        Returns the node when one appears.  Returns ``None`` -- rather than
        raising -- when AT-SPI is unavailable or no accessible control shows up
        within the budget, so the caller can fall back to the pixel path.  Only
        a caller with no fallback at all turns ``None`` into a failure.
        """
        if not harness.accessibility_available():
            return None
        try:
            return harness.poll(
                lambda: self._close_control_node(window),
                CLOSE_FIND_TIMEOUT,
                description="a visible close control inside window %s"
                            % harness.normalise_window_id(window),
                detail=lambda: "geometry=%r"
                               % (harness.get_window_geometry(window),))
        except harness.HarnessTimeout:
            return None

    def _titlebar_close_point(self, window):
        """Conventional top-right close control coordinates."""
        geometry = harness.get_window_geometry(window)
        return (geometry["x"] + geometry["width"] - 18,
                geometry["y"] + TITLEBAR_STRIP_HEIGHT // 2)

    def _hover_changes_titlebar(self, window):
        """True when hovering the top-right corner repaints the titlebar.

        Proves the corner is a drawn, interactive affordance rather than empty
        client area -- which is what "there is a close button" means visually.
        Degrades: raises :class:`HarnessUnavailable` without a screenshot tool.
        """
        if not harness.screenshot_available():
            raise harness.HarnessUnavailable(
                "no screenshot tool: cannot verify a drawn close affordance")
        directory = pathlib.Path(tempfile.mkdtemp(prefix="ming-close-"))
        before_path = directory / "before.png"
        after_path = directory / "after.png"
        try:
            # Park the pointer away from the titlebar first so the "before"
            # capture is the resting state.
            geometry = harness.get_window_geometry(window)
            harness.run([harness.tool("xdotool"), "mousemove",
                         str(geometry["x"] + geometry["width"] // 2),
                         str(geometry["y"] + geometry["height"] // 2)], timeout=10)
            harness.screenshot(str(before_path), window=window)
            x, y = self._titlebar_close_point(window)
            harness.run([harness.tool("xdotool"), "mousemove", str(x), str(y)],
                        timeout=10)
            # Wait for the repaint by polling the capture itself, not by sleeping.
            def _repainted():
                harness.screenshot(str(after_path), window=window)
                diff = harness.pixel_diff(str(before_path), str(after_path))
                if diff["ratio"] >= CLOSE_PIXEL_MIN_RATIO and diff["bbox"] is not None:
                    return diff
                return None

            diff = harness.poll(
                _repainted, 2.0, interval=0.1,
                description="the titlebar to repaint when the pointer hovers "
                            "the top-right corner")
            return True
        finally:
            for path in (before_path, after_path):
                try:
                    path.unlink()
                except OSError:
                    pass
            try:
                directory.rmdir()
            except OSError:
                pass

    # -- assertions --------------------------------------------------------
    def test_01_a_visible_close_control_exists(self):
        """There must be an observable close affordance inside the window."""
        window = self._open_terminal().window
        node = self._wait_close_control(window)
        if node is not None:
            self.assertGreater(
                node["w"], 0,
                harness.format_expectation("width > 0", node["w"],
                                           "the close control has no clickable width"))
            self.assertGreater(
                node["h"], 0,
                harness.format_expectation("height > 0", node["h"],
                                           "the close control has no clickable height"))
            self.assertTrue(
                node.get("showing"),
                harness.format_expectation(True, node.get("showing"),
                                           "the close control is not visible"))
            return
        # No accessible close control: fall back to proving the titlebar
        # affordance is drawn and reactive.
        self.assertTrue(
            self._hover_changes_titlebar(window),
            harness.format_expectation(
                "the titlebar top-right corner to repaint on hover",
                "no pixel change",
                "no accessible close control and the top-right titlebar corner "
                "is inert -- this is the reported 'terminal has no close "
                "button' bug"))

    def test_02_close_control_destroys_the_window_and_exits(self):
        """Activating close must unmap the window *and* end the process."""
        handle = self._open_terminal()
        window = handle.window
        before = harness.get_window_geometry(window)
        node = self._wait_close_control(window)
        if node is not None:
            harness.click_at(node["x"] + node["w"] // 2,
                             node["y"] + node["h"] // 2)
            used = "atspi"
        else:
            x, y = self._titlebar_close_point(window)
            harness.click_at(x, y)
            used = "titlebar-corner"
        harness.poll(
            lambda: not harness.client_list_contains(window),
            CLOSE_ACTUATE_TIMEOUT,
            description="%s to leave _NET_CLIENT_LIST after activating close "
                        "(path=%s)" % (window, used),
            detail=lambda: "clients=%r" % (harness.list_windows(),))
        return_code = handle.wait_exit(timeout=CLOSE_ACTUATE_TIMEOUT)
        self.assertIsNotNone(
            return_code,
            "the terminal process was still alive after its window closed")
        self.assertFalse(
            harness.client_list_contains(window),
            "window %s is still a managed client after close was activated "
            "(it was at %r before)" % (window, before))

    def test_03_close_control_is_client_side_not_inherited(self):
        """The control must exist while frame extents are zero (CSD, not WM)."""
        window = self._open_terminal().window
        extents = harness.frame_extents(window)
        if extents is None:
            raise harness.HarnessUnavailable(
                "the terminal does not publish _NET_FRAME_EXTENTS; cannot "
                "distinguish a CSD titlebar from a WM-provided one")
        if any(value != 0 for value in extents):
            self.skipTest(
                "frame extents %r are non-zero: the WM still draws the "
                "titlebar, so this assertion would not prove CSD" % (extents,))
        node = self._close_control_node(window)
        if node is None:
            raise harness.HarnessUnavailable(
                "no accessibility close control to verify; the pixel path "
                "cannot prove which layer owns the titlebar")
        self.assertTrue(
            node.get("showing"),
            harness.format_expectation(
                True, node.get("showing"),
                "the CSD close control is not visible even though the WM draws "
                "no frame"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
