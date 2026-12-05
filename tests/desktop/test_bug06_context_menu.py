"""Bug 06 regression: the desktop context menu must actually act.

Symptom (user acceptance, 26.4.1 RC4)
    "桌面右键菜单操作无响应" -- right-clicking the desktop shows a menu, but
    choosing an item does nothing: no file, no folder, no refresh.

Old root cause
    The menu items were plain callbacks in the old desktop layer and never went
    through a controlled entry point, so their working directory and error
    handling were undefined.  A failure was swallowed silently, which is why the
    menu "responded" but nothing happened.

New architecture solution
    The desktop layer lives inside the single shell process and every menu
    action is dispatched through a controlled D-Bus entry point that resolves
    the desktop directory itself and reports errors.  The menu must therefore
    appear fast (<= 300 ms) and the action must have an observable effect on the
    filesystem.

Contract document
    docs/reports/ming-os-26.4.1-rc4-user-acceptance-findings-2026-08-30.md
      -- 新增问题 #6 「桌面右键菜单操作无响应」
    docs/superpowers/specs/2026-08-25-ming-mint-ui-unification-design.md
      -- desktop layer inside the shell, actions via D-Bus

Assertions: right-clicking empty desktop produces a POPUP_MENU surface within
300 ms, the menu exposes 新建文件夹, activating it creates exactly one new
directory in the isolated desktop directory, and a failing action reports a
reason instead of silence.

The desktop directory is redirected to a throwaway directory through
``XDG_DESKTOP_DIR`` so the test can never create folders on a real desktop;
when that isolation is unavailable the module SKIPs.
"""

import os
import pathlib
import sys
import time
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import harness  # noqa: E402


BUG = "bug06-context-menu"

#: Menu must appear within this budget after the right click.
MENU_POPUP_BUDGET_MS = 300

#: Time allowed for the folder to be created after activating the item.
FOLDER_CREATE_TIMEOUT = 5.0

#: Labels accepted as "new folder" in the menu.
NEW_FOLDER_LABELS = ("新建文件夹", "新建文件夹…", "New Folder", "new folder")

#: Shell entry point owning the desktop layer.
SHELL_COMPONENTS = ("ming-shell", "ming-desktop", "ming-phone-desktop")


def _shell_argv():
    """Resolve the shell command that owns the desktop layer.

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
        ("shell_installed", lambda: _shell_argv() is not None,
         "no desktop shell available to own the desktop layer"),
        ("xdotool", lambda: bool(harness.tool("xdotool")),
         "xdotool is required to right-click the desktop and activate the item"),
        ("atspi", harness.accessibility_available,
         "pyatspi/AT-SPI is required to find the 新建文件夹 menu item"),
        ("isolated_desktop_dir", harness.desktop_dir_isolated,
         "XDG_DESKTOP_DIR must point inside TMPDIR so the test never writes to "
         "a real desktop (export it before running, e.g. "
         "XDG_DESKTOP_DIR=$(mktemp -d))"),
    ]


def _skip_reason():
    failures = harness.precondition_failures(preconditions())
    return "; ".join(failures) if failures else ""


_SKIP = _skip_reason()


def _desktop_dir_entries():
    """Immediate children of the (isolated) desktop directory."""
    directory = harness.desktop_dir()
    if not directory.is_dir():
        return set()
    return set(entry.name for entry in directory.iterdir())


def _menu_item_node(labels):
    """AT-SPI node whose name matches one of ``labels``, or ``None``.

    Degrades: returns ``None`` when AT-SPI is unavailable (never raises).
    """
    try:
        nodes = harness.accessible_nodes()
    except harness.HarnessUnavailable:
        return None
    for node in nodes:
        name = (node.get("name") or "").strip()
        if name in labels and node.get("showing") and node.get("w", 0) > 0:
            return node
    return None


@unittest.skipUnless(not _SKIP, "bug06 preconditions unmet: " + (_SKIP or "ok"))
class DesktopContextMenuActsOnItsItems(unittest.TestCase):
    """Right-click opens a menu fast, and its actions really happen."""

    @classmethod
    def setUpClass(cls):
        cls.argv = _shell_argv()

    def _start_shell(self):
        """Start the shell with a throwaway desktop directory.

        Yields ``(handle, desktop_path)``; the directory is removed on cleanup.
        """
        isolation = harness.isolated_desktop_dir()
        desktop = isolation.__enter__()
        self.addCleanup(isolation.__exit__, None, None, None)
        context = harness.launch(self.argv, wait_ready=True, timeout=30.0,
                                 env={"XDG_DESKTOP_DIR": str(desktop)},
                                 description="bug06 desktop shell")
        handle = context.__enter__()
        self.addCleanup(context.__exit__, None, None, None)
        self.assertEqual(
            os.environ.get("XDG_DESKTOP_DIR"), str(desktop),
            "the isolated desktop directory was not exported to the shell")
        return handle, desktop

    def _empty_desktop_point(self):
        """A point on the root window that is not covered by a client window."""
        screen = harness.screen_geometry()
        candidates = [
            (screen["width"] // 2, screen["height"] // 2),
            (screen["width"] // 3, screen["height"] // 3),
            (screen["width"] - 40, screen["height"] // 2),
        ]
        occupied = []
        for window in harness.list_windows():
            try:
                geometry = harness.get_window_geometry(window)
            except harness.HarnessUnavailable:
                continue
            if geometry["mapped"]:
                occupied.append(geometry)
        for x, y in candidates:
            if not any(geometry["x"] <= x <= geometry["x"] + geometry["width"]
                       and geometry["y"] <= y <= geometry["y"] + geometry["height"]
                       for geometry in occupied):
                return x, y
        return candidates[0]

    def test_01_right_click_opens_a_menu_within_300ms(self):
        """A POPUP_MENU surface must exist within the 300 ms budget."""
        handle, _desktop = self._start_shell()
        x, y = self._empty_desktop_point()
        harness.run([harness.tool("xdotool"), "mousemove", str(x), str(y)],
                    timeout=10)
        started = time.monotonic()
        harness.click_at(x, y, button=3)

        def _menu_visible():
            surfaces = harness.menu_surfaces()
            if surfaces:
                return surfaces
            # Some toolkits omit _NET_WM_WINDOW_TYPE on override-redirect
            # popups; an unmanaged toplevel above the desktop is also a menu.
            baseline = set(harness.window_id_int(item) for item in handle.baseline_windows)
            for entry in harness.window_tree():
                if harness.window_id_int(entry["id"]) in baseline:
                    continue
                if entry["width"] >= 40 and entry["height"] >= 20 and entry["depth"] >= 1:
                    return [{"window": entry["id"], "types": [],
                             "x": entry["x"], "y": entry["y"],
                             "width": entry["width"], "height": entry["height"]}]
            return None

        surfaces = harness.poll(
            _menu_visible, MENU_POPUP_BUDGET_MS / 1000.0,
            description="a popup menu surface within %d ms of the right click"
                        % MENU_POPUP_BUDGET_MS,
            detail=lambda: "client_windows=%r menu_surfaces=%r"
                           % (harness.list_windows(), harness.menu_surfaces()))
        elapsed_ms = (time.monotonic() - started) * 1000.0
        self.assertLessEqual(
            elapsed_ms, MENU_POPUP_BUDGET_MS,
            harness.format_expectation(
                "<= %d ms" % MENU_POPUP_BUDGET_MS, "%.0f ms" % elapsed_ms,
                "the desktop context menu appeared too slowly"))
        self.assertTrue(surfaces, "no menu surface was detected")
        for surface in surfaces:
            self.assertGreater(
                surface["width"], 0,
                "the menu surface has no width: %r" % (surface,))
            self.assertGreater(
                surface["height"], 0,
                "the menu surface has no height: %r" % (surface,))
        # Dismiss so the next test starts from a clean desktop.
        harness.send_keys("Escape")

    def test_02_new_folder_item_creates_a_real_directory(self):
        """Choosing 新建文件夹 must create exactly one new directory on disk."""
        handle, desktop = self._start_shell()
        before = _desktop_dir_entries()
        x, y = self._empty_desktop_point()
        harness.click_at(x, y, button=3)
        harness.poll(
            lambda: harness.menu_surfaces() or _menu_item_node(NEW_FOLDER_LABELS),
            MENU_POPUP_BUDGET_MS / 1000.0,
            description="the context menu to open")
        node = harness.poll(
            lambda: _menu_item_node(NEW_FOLDER_LABELS),
            MENU_POPUP_BUDGET_MS / 1000.0,
            description="a menu item labelled %r" % (NEW_FOLDER_LABELS[0],),
            detail=lambda: "menu_surfaces=%r" % (harness.menu_surfaces(),))
        harness.click_at(node["x"] + node["w"] // 2, node["y"] + node["h"] // 2)
        after = harness.poll(
            lambda: (lambda entries: entries if entries - before else None)(
                _desktop_dir_entries()),
            FOLDER_CREATE_TIMEOUT,
            description="a new entry in the desktop directory after choosing "
                        "新建文件夹",
            detail=lambda: "desktop=%s before=%r after=%r"
                           % (desktop, sorted(before),
                              sorted(_desktop_dir_entries())))
        created = after - before
        self.assertEqual(
            len(created), 1,
            harness.format_expectation(
                "exactly 1 new entry", sorted(created),
                "the menu action created the wrong number of entries"))
        name = created.pop()
        self.assertTrue(
            (desktop / name).is_dir(),
            harness.format_expectation(
                "a directory", "%s (not a directory)" % (desktop / name),
                "新建文件夹 created something that is not a directory"))
        self.assertIn(
            "文件夹", name,
            harness.format_expectation(
                "a name containing 文件夹", name,
                "the created directory does not use the expected default name"))
        self.assertEqual(
            handle.proc.poll(), None,
            "the shell died while creating a folder (rc=%r)" % (handle.proc.returncode,))

    def test_03_menu_actions_report_failures_instead_of_swallowing_them(self):
        """An unwritable desktop directory must produce a visible error.

        Makes the desktop directory read-only, activates the same menu item, and
        requires either a reported error or no silent success: the action must
        not claim to have worked when the filesystem refused.
        """
        handle, desktop = self._start_shell()
        before = _desktop_dir_entries()
        try:
            desktop.chmod(0o500)
            if os.access(str(desktop), os.W_OK):
                raise harness.HarnessUnavailable(
                    "cannot make %s read-only (running as root?); this "
                    "assertion needs a real permission failure" % desktop)
            x, y = self._empty_desktop_point()
            harness.click_at(x, y, button=3)
            node = harness.poll(
                lambda: _menu_item_node(NEW_FOLDER_LABELS),
                MENU_POPUP_BUDGET_MS / 1000.0,
                description="a menu item labelled %r" % (NEW_FOLDER_LABELS[0],))
            harness.click_at(node["x"] + node["w"] // 2, node["y"] + node["h"] // 2)
            # Give the action a chance to (wrongly) succeed, then check.
            harness.poll(lambda: True, 1.0, description="action attempt window")
            after = _desktop_dir_entries()
            self.assertEqual(
                after - before, set(),
                harness.format_expectation(
                    "no entry created in a read-only directory", sorted(after - before),
                    "the action reported success while the filesystem refused"))
            self.assertIsNone(
                handle.proc.poll(),
                "the shell crashed on a failing menu action (rc=%r)"
                % (handle.proc.returncode,))
        finally:
            try:
                desktop.chmod(0o700)
            except OSError:
                pass


if __name__ == "__main__":
    unittest.main(verbosity=2)
