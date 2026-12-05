"""Bug 01 regression: a window must reach *true* fullscreen.

Symptom (user acceptance, 26.4.1 RC4)
    "窗口无法完全全屏" -- a window that enters fullscreen keeps a visible
    border and/or does not cover the whole work area.

Old root cause
    Three independent stacks each handled stacking and geometry: xfwm4 decided
    the frame, picom composited it, plank reserved a bottom strut.  Nobody owned
    the fullscreen semantics, so frame extents stayed non-zero and the dock's
    strut shrank the usable area.

New architecture solution
    The in-process Ming WM/compositor owns fullscreen exclusively:
      * ``_NET_FRAME_EXTENTS`` collapses to (0, 0, 0, 0) -- no decoration;
      * ``_NET_WORKAREA`` is not reduced -- struts are ignored while a
        fullscreen window is present;
      * the dock is force-hidden (``_NET_WM_STATE_HIDDEN`` or unmapped);
      * the client geometry equals the screen geometry exactly.

Contract document
    docs/reports/ming-os-26.4.1-rc4-user-acceptance-findings-2026-08-30.md
      -- 新增问题 #1 「窗口无法完全全屏」
    docs/superpowers/plans/2026-08-25-ming-status-widget-and-fullscreen-dock.md
      -- Task 3/4 (fullscreen/dock state hook, hide and restore the dock)

Every assertion below is executable and strict: exact geometry equality, all
four frame extents zero, the dock provably out of the way, and restoration on
exit.  When the new WM is absent the whole module SKIPs (see PRECONDITIONS) so
the 1702-test baseline stays green.
"""

import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import harness  # noqa: E402


BUG = "bug01-fullscreen"

#: Frame extents a fullscreen window must report.  All four sides zero.
EXPECTED_FRAME_EXTENTS = (0, 0, 0, 0)

#: Generous ceiling for the WM to apply a state change; the WM owns the
#: transition so it should be immediate, but a compositor round trip is allowed.
FULLSCREEN_APPLY_TIMEOUT = 2.0

#: Ceiling for leaving fullscreen and restoring the previous geometry.
FULLSCREEN_EXIT_TIMEOUT = 2.0


def preconditions():
    """Preconditions for this module as ``(name, predicate, detail)`` tuples.

    Consumed by ``scripts/verify/desktop-bugs.py`` to explain a SKIP (lenient)
    or to fail the milestone gate (strict).
    """
    return [
        ("x11_display", harness.x11_available,
         "no reachable X server on $DISPLAY"),
        ("ming_wm", harness.is_ming_wm,
         "the running WM is not the Ming in-process WM "
         "(got %r)" % (harness.current_wm_name() or "<no wm>")),
        ("xwininfo", lambda: bool(harness.tool("xwininfo")),
         "xwininfo is required to read geometry"),
        ("xprop", lambda: bool(harness.tool("xprop")),
         "xprop is required to read _NET_WM_STATE/_NET_FRAME_EXTENTS"),
        ("fullscreen_control",
         lambda: bool(harness.tool("wmctrl")) or harness._python_x11_bindings(),
         "wmctrl or python-xlib is required to request fullscreen"),
        ("probe_window", harness.can_open_probe_window,
         "no way to open a plain test window (PyGObject/xmessage/xterm)"),
    ]


def _skip_reason():
    failures = harness.precondition_failures(preconditions())
    return "; ".join(failures) if failures else ""


_SKIP = _skip_reason()


@unittest.skipUnless(not _SKIP, "bug01 preconditions unmet: " + (_SKIP or "ok"))
class FullscreenCoversTheWholeScreen(unittest.TestCase):
    """A fullscreen window is borderless, screen-sized and unstruted."""

    @classmethod
    def setUpClass(cls):
        cls.command = harness.probe_window_command()

    def setUp(self):
        self.handle = None

    def tearDown(self):
        if self.handle is not None:
            self.handle.terminate()

    # -- helpers -----------------------------------------------------------
    def _open_window(self):
        context = harness.launch(self.command, wait_ready=True, timeout=15.0,
                                 description="bug01 probe window")
        self.handle = context.__enter__()
        self.addCleanup(context.__exit__, None, None, None)
        self.assertIsNotNone(
            self.handle.window,
            harness.format_expectation("a mapped probe window", None,
                                       "probe window did not appear"))
        return self.handle.window

    def _enter_fullscreen(self, window):
        harness.set_fullscreen(window, True)
        harness.poll(
            lambda: harness.window_state_has(window, "_NET_WM_STATE_FULLSCREEN"),
            FULLSCREEN_APPLY_TIMEOUT,
            description="_NET_WM_STATE_FULLSCREEN on %s" % window,
            detail=lambda: "states=%r" % (harness.get_net_wm_state(window),))
        return window

    # -- assertions --------------------------------------------------------
    def test_01_probe_window_is_managed_and_sized_before_fullscreen(self):
        """Guard: the probe window must be a normal managed window first.

        Without this the fullscreen assertions could pass trivially against a
        window that never had decorations at all.
        """
        window = self._open_window()
        geometry = harness.get_window_geometry(window)
        screen = harness.screen_geometry()
        self.assertGreater(geometry["width"], 1, "probe window has no width: %r" % (geometry,))
        self.assertGreater(geometry["height"], 1, "probe window has no height: %r" % (geometry,))
        self.assertTrue(
            harness.client_list_contains(window),
            harness.format_expectation(
                True, harness.list_windows(),
                "%s should be an EWMH-managed client" % window))
        self.assertLessEqual(
            geometry["width"], screen["width"],
            harness.format_expectation("<= screen width", geometry["width"],
                                       "probe window wider than the screen"))

    def test_02_fullscreen_geometry_equals_screen_geometry(self):
        """Window x/y/width/height must equal the root window exactly."""
        window = self._open_window()
        screen = harness.screen_geometry()
        self._enter_fullscreen(window)
        expected = (0, 0, screen["width"], screen["height"])

        def _covers_screen():
            geometry = harness.get_window_geometry(window)
            actual = (geometry["x"], geometry["y"],
                      geometry["width"], geometry["height"])
            return geometry if actual == expected else None

        geometry = harness.poll(
            _covers_screen,
            FULLSCREEN_APPLY_TIMEOUT,
            description="fullscreen geometry == screen %dx%d+0+0"
                        % (screen["width"], screen["height"]),
            detail=lambda: "geometry=%r screen=%r states=%r"
                           % (harness.get_window_geometry(window), screen,
                              harness.get_net_wm_state(window)))
        self.assertEqual(
            (geometry["x"], geometry["y"], geometry["width"], geometry["height"]),
            (0, 0, screen["width"], screen["height"]),
            harness.format_expectation(
                (0, 0, screen["width"], screen["height"]),
                (geometry["x"], geometry["y"], geometry["width"], geometry["height"]),
                "fullscreen window must cover the entire screen "
                "(a remaining border means the WM kept the frame)"))

    def test_03_frame_extents_collapse_to_zero(self):
        """``_NET_FRAME_EXTENTS`` must be (0, 0, 0, 0) while fullscreen."""
        window = self._open_window()
        self._enter_fullscreen(window)
        extents = harness.poll(
            lambda: harness.frame_extents(window),
            FULLSCREEN_APPLY_TIMEOUT,
            description="_NET_FRAME_EXTENTS published for %s" % window,
            detail=lambda: "frame_extents=%r" % (harness.frame_extents(window),))
        self.assertEqual(
            extents, EXPECTED_FRAME_EXTENTS,
            harness.format_expectation(
                EXPECTED_FRAME_EXTENTS, extents,
                "a fullscreen window must have zero frame extents on all four "
                "sides; a non-zero value is exactly the reported bug"))

    def test_04_dock_is_hidden_or_unmapped_while_fullscreen(self):
        """Every dock/panel window must be hidden or unmapped."""
        window = self._open_window()
        self._enter_fullscreen(window)

        def _dock_out_of_the_way():
            docks = harness.dock_windows()
            if not docks:
                # No dock installed at all: nothing can overlap.  Record it so
                # the assertion is not silently vacuous on a real desktop.
                return "no-dock"
            blocked = []
            for dock in docks:
                try:
                    states = harness.get_net_wm_state(dock["window"]) or []
                except harness.HarnessUnavailable:
                    states = []
                geometry = harness.get_window_geometry(dock["window"])
                hidden = bool({"HIDDEN", "BELOW"} & set(states)) or not geometry["mapped"]
                if not hidden:
                    blocked.append({"window": dock["window"], "states": states,
                                    "mapped": geometry["mapped"]})
            return True if not blocked else None

        result = harness.poll(
            _dock_out_of_the_way, FULLSCREEN_APPLY_TIMEOUT,
            description="the dock hidden or unmapped while fullscreen",
            detail=lambda: "docks=%r" % (harness.dock_windows(),))
        self.assertTrue(result, "the dock never left the fullscreen area")

        docks = harness.dock_windows()
        for dock in docks:
            states = harness.get_net_wm_state(dock["window"]) or []
            geometry = harness.get_window_geometry(dock["window"])
            self.assertTrue(
                ({"HIDDEN", "BELOW"} & set(states)) or not geometry["mapped"],
                harness.format_expectation(
                    "HIDDEN/BELOW or unmapped",
                    {"states": states, "mapped": geometry["mapped"]},
                    "dock window %s stayed visible over a fullscreen window"
                    % dock["window"]))

    def test_05_workarea_not_shrunk_by_a_strut(self):
        """``_NET_WORKAREA`` must stay screen-sized: struts are ignored."""
        window = self._open_window()
        screen = harness.screen_geometry()
        self._enter_fullscreen(window)
        expected = (0, 0, screen["width"], screen["height"])

        def _workarea_full():
            areas = harness.workarea()
            if areas is None:
                return None
            return areas if all(area == expected for area in areas) else None

        areas = harness.poll(
            _workarea_full, FULLSCREEN_APPLY_TIMEOUT,
            description="_NET_WORKAREA == %r on every desktop" % (expected,),
            detail=lambda: "workarea=%r" % (harness.workarea(),))
        for area in areas:
            self.assertEqual(
                area, expected,
                harness.format_expectation(
                    expected, area,
                    "_NET_WORKAREA was reduced while a fullscreen window was "
                    "present -- a dock strut is still being honoured"))

    def test_06_leaving_fullscreen_restores_a_normal_window(self):
        """Removing the state must give back a decorated, non-fullscreen window."""
        window = self._open_window()
        screen = harness.screen_geometry()
        before = harness.get_window_geometry(window)
        self._enter_fullscreen(window)
        harness.set_fullscreen(window, False)

        def _restored():
            if harness.window_state_has(window, "_NET_WM_STATE_FULLSCREEN"):
                return None
            geometry = harness.get_window_geometry(window)
            covers_screen = (geometry["width"] >= screen["width"]
                             and geometry["height"] >= screen["height"])
            return geometry if not covers_screen else None

        restored = harness.poll(
            _restored, FULLSCREEN_EXIT_TIMEOUT,
            description="the window to leave fullscreen and shrink back",
            detail=lambda: "geometry=%r states=%r"
                           % (harness.get_window_geometry(window),
                              harness.get_net_wm_state(window)))
        self.assertEqual(
            (restored["width"], restored["height"]),
            (before["width"], before["height"]),
            harness.format_expectation(
                (before["width"], before["height"]),
                (restored["width"], restored["height"]),
                "the window size was not restored after leaving fullscreen"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
