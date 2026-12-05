"""Bug 05 regression: the status widget must collapse/expand deterministically.

Symptom (user acceptance, 26.4.1 RC4)
    "小组件折叠/展开状态仍异常" -- after toggling, the expanded widget shows
    duplicated content, overlaps other content, and its position drifts a little
    on every toggle.

Old root cause
    Collapsed/expanded state lived in several components at once (desktop
    window, drawer, session coordinator), and each rendered from its own copy.
    The copies disagreed, so one instance stayed visible while another expanded
    -- producing duplicate content and cumulative geometry drift.

New architecture solution
    One state machine inside the single shell process, with fixed geometry: the
    collapsed and expanded rectangles are constants, the expanded child has zero
    height while collapsed, and repeated toggles are idempotent.

Contract document
    docs/reports/ming-os-26.4.1-rc4-user-acceptance-findings-2026-08-30.md
      -- 新增问题 #5 「小组件折叠/展开状态仍异常」
    docs/superpowers/specs/2026-08-25-ming-status-widget-design.md
      -- widget A-scheme: short capsule, fixed geometry, single instance
    docs/superpowers/plans/2026-08-25-ming-status-widget-and-fullscreen-dock.md
      -- Task 1/2 (collapsed geometry red test, Win-key toggle, no drift)

Assertions: 10 collapse/expand cycles produce byte-identical geometry for both
states (zero drift on x/y/width/height), the widget window count never grows
(no duplicate instances), and the accessibility node count is stable per state
(no duplicated content).  Skipped when no widget is present.
"""

import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import harness  # noqa: E402


BUG = "bug05-widget-toggle"

#: Number of full collapse/expand cycles the test performs.
TOGGLE_CYCLES = 10

#: Time allowed for one state transition to settle.
TRANSITION_TIMEOUT = 2.0

#: Allowed coordinate/size drift between cycles.  Zero: the geometry is fixed
#: by contract, so any drift is the reported bug.
ALLOWED_DRIFT_PX = 0

#: Window titles/classes that identify the status widget.
WIDGET_PATTERNS = ("ming-widget", "ming-status", "ming-phone-desktop",
                   "phone-desktop", "ming-desktop")

#: Shell entry point that owns the widget state machine.
SHELL_COMPONENTS = ("ming-shell", "ming-desktop")


def _widget_argv():
    """Resolve a command that starts the desktop shell owning the widget.

    Degrades: returns ``None`` when nothing can be started.
    """
    for name in SHELL_COMPONENTS:
        path = harness.component_path(name)
        if path:
            return [path]
    for candidate in ("ming-shell", "ming-desktop", "ming-phone-desktop"):
        found = harness.tool(candidate)
        if found:
            return [found]
    script = harness.ASSETS_DIR / "ming-phone-desktop.py"
    if script.is_file():
        return [sys.executable, str(script)]
    return None


def preconditions():
    """Preconditions as ``(name, predicate, detail)`` tuples."""
    return [
        ("x11_display", harness.x11_available,
         "no reachable X server on $DISPLAY"),
        ("shell_installed", lambda: _widget_argv() is not None,
         "no desktop shell (ming-shell/ming-desktop/ming-phone-desktop) available"),
        ("widget_toggle_control",
         lambda: harness.accessibility_available() or bool(harness.tool("xdotool")),
         "need AT-SPI or xdotool to toggle the widget"),
        ("xwininfo", lambda: bool(harness.tool("xwininfo")),
         "xwininfo is required to measure widget geometry"),
    ]


def _skip_reason():
    failures = harness.precondition_failures(preconditions())
    return "; ".join(failures) if failures else ""


_SKIP = _skip_reason()


def _signature(geometry):
    """Geometry signature used for drift comparison."""
    return (geometry["x"], geometry["y"], geometry["width"], geometry["height"])


def _widget_windows():
    """Windows belonging to the status widget / desktop shell."""
    matches = []
    for entry in harness.window_tree():
        haystack = " ".join([entry["name"], entry["wm_class"][0],
                             entry["wm_class"][1]]).lower()
        if any(pattern in haystack for pattern in WIDGET_PATTERNS):
            matches.append(entry["id"])
    return matches


@unittest.skipUnless(not _SKIP, "bug05 preconditions unmet: " + (_SKIP or "ok"))
class WidgetTogglesWithoutDriftOrDuplication(unittest.TestCase):
    """Ten toggles keep geometry fixed, instance count at one, content stable."""

    @classmethod
    def setUpClass(cls):
        cls.argv = _widget_argv()

    def _start_shell(self):
        context = harness.launch(self.argv, wait_ready=True, timeout=30.0,
                                 description="bug05 desktop shell")
        handle = context.__enter__()
        self.addCleanup(context.__exit__, None, None, None)
        return handle

    def _toggle(self, window):
        """Trigger one collapse/expand toggle and wait for it to settle.

        Prefers the accessible expand/collapse control; falls back to the Win
        key binding that the design doc specifies for the widget.
        Degrades: raises :class:`HarnessUnavailable` when neither path works.
        """
        node = self._toggle_control(window)
        if node is not None:
            harness.click_at(node["x"] + node["w"] // 2, node["y"] + node["h"] // 2)
            return "control"
        if harness.tool("xdotool"):
            harness.send_keys("super", window=window)
            return "super-key"
        raise harness.HarnessUnavailable(
            "no accessible toggle control and no xdotool for the Win-key binding")

    def _toggle_control(self, window):
        """AT-SPI node of the widget's expand/collapse control, or ``None``."""
        try:
            nodes = harness.accessible_nodes()
        except harness.HarnessUnavailable:
            return None
        for node in nodes:
            if not node.get("showing"):
                continue
            label = "%s %s" % (node.get("name", ""), node.get("description", ""))
            lowered = label.lower()
            if ("展开" in label or "折叠" in label or "expand" in lowered
                    or "collapse" in lowered) and node.get("w", 0) > 0:
                return node
        return None

    def _measure_state(self, window, expect_expanded):
        """Wait for the widget to reach the expected state and return a record.

        The record carries the geometry signature, the widget window count and
        the accessibility node count, so duplication and drift are both
        observable.
        """

        def _settled():
            geometry = harness.get_window_geometry(window)
            nodes = None
            try:
                nodes = harness.accessible_nodes()
            except harness.HarnessUnavailable:
                nodes = None
            record = {
                "geometry": _signature(geometry),
                "widget_windows": len(_widget_windows()),
                "node_count": len(nodes) if nodes is not None else None,
            }
            if expect_expanded:
                # An expanded widget must expose strictly more content than a
                # collapsed capsule; that is what "expanded" means.
                return record if (record["node_count"] or 0) > 0 else None
            return record

        return harness.poll(
            _settled, TRANSITION_TIMEOUT,
            description="the widget to settle in its %s state"
                        % ("expanded" if expect_expanded else "collapsed"),
            detail=lambda: "geometry=%r windows=%r"
                           % (harness.get_window_geometry(window),
                              _widget_windows()))

    def test_01_ten_toggles_keep_geometry_fixed(self):
        """x/y/width/height must be identical on every cycle, both states."""
        handle = self._start_shell()
        windows = _widget_windows()
        if not windows:
            raise harness.HarnessUnavailable(
                "no widget window found (patterns %r); the shell may not be "
                "running its desktop layer" % (WIDGET_PATTERNS,))
        window = windows[0]
        collapsed = [self._measure_state(window, expect_expanded=False)]
        expanded = []
        for cycle in range(TOGGLE_CYCLES):
            self._toggle(window)
            expanded.append(self._measure_state(window, expect_expanded=True))
            self._toggle(window)
            collapsed.append(self._measure_state(window, expect_expanded=False))

        first_collapsed = collapsed[0]["geometry"]
        first_expanded = expanded[0]["geometry"]
        for index, record in enumerate(collapsed[1:], start=1):
            for axis, name in enumerate(("x", "y", "width", "height")):
                drift = abs(record["geometry"][axis] - first_collapsed[axis])
                self.assertLessEqual(
                    drift, ALLOWED_DRIFT_PX,
                    harness.format_expectation(
                        "drift <= %d px on %s" % (ALLOWED_DRIFT_PX, name),
                        "%d px at collapse cycle %d (%r vs %r)"
                        % (drift, index, record["geometry"], first_collapsed),
                        "the collapsed widget drifted -- this is the reported "
                        "'位置漂移' bug"))
        for index, record in enumerate(expanded[1:], start=1):
            for axis, name in enumerate(("x", "y", "width", "height")):
                drift = abs(record["geometry"][axis] - first_expanded[axis])
                self.assertLessEqual(
                    drift, ALLOWED_DRIFT_PX,
                    harness.format_expectation(
                        "drift <= %d px on %s" % (ALLOWED_DRIFT_PX, name),
                        "%d px at expand cycle %d (%r vs %r)"
                        % (drift, index, record["geometry"], first_expanded),
                        "the expanded widget drifted -- this is the reported "
                        "'位置漂移' bug"))
        self.assertNotEqual(
            first_collapsed, first_expanded,
            "collapsed and expanded geometry are identical (%r): the toggle did "
            "nothing at all" % (first_collapsed,))

    def test_02_toggling_never_creates_a_second_widget_instance(self):
        """The widget window count must stay at one across every toggle."""
        handle = self._start_shell()
        windows = _widget_windows()
        if not windows:
            raise harness.HarnessUnavailable("no widget window found")
        baseline = len(windows)
        self.assertEqual(
            baseline, 1,
            harness.format_expectation(
                1, baseline,
                "more than one widget window is already present at startup "
                "(%r) -- duplicate instances are the reported bug" % (windows,)))
        window = windows[0]
        counts = []
        for _cycle in range(TOGGLE_CYCLES):
            self._toggle(window)
            counts.append(len(_widget_windows()))
            self._toggle(window)
            counts.append(len(_widget_windows()))
        self.assertEqual(
            set(counts), {1},
            harness.format_expectation(
                "exactly 1 widget window after every toggle", counts,
                "a toggle created an extra widget instance"))

    def test_03_expanded_content_is_not_duplicated(self):
        """The accessibility node count must repeat identically per state."""
        handle = self._start_shell()
        windows = _widget_windows()
        if not windows:
            raise harness.HarnessUnavailable("no widget window found")
        window = windows[0]
        if not harness.accessibility_available():
            raise harness.HarnessUnavailable(
                "AT-SPI is required to count content nodes")
        expanded_counts = []
        collapsed_counts = []
        collapsed_counts.append(self._measure_state(window, False)["node_count"])
        for _cycle in range(TOGGLE_CYCLES):
            self._toggle(window)
            expanded_counts.append(self._measure_state(window, True)["node_count"])
            self._toggle(window)
            collapsed_counts.append(self._measure_state(window, False)["node_count"])
        self.assertEqual(
            len(set(expanded_counts)), 1,
            harness.format_expectation(
                "one stable expanded node count", expanded_counts,
                "the expanded widget rendered a different amount of content on "
                "each cycle -- duplicated or missing content"))
        self.assertEqual(
            len(set(collapsed_counts)), 1,
            harness.format_expectation(
                "one stable collapsed node count", collapsed_counts,
                "the collapsed widget rendered a different amount of content on "
                "each cycle"))
        self.assertGreater(
            expanded_counts[0], collapsed_counts[0],
            harness.format_expectation(
                "expanded nodes > collapsed nodes",
                "%d vs %d" % (expanded_counts[0], collapsed_counts[0]),
                "expanding revealed no additional content"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
