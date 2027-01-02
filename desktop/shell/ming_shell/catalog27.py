"""Main-loop bridge for the local desktop registry. No polling or package-manager calls."""
import os
import threading

from gi.repository import Gdk, Gio, GLib, Gtk

from . import launcher_model as model, install_shortcuts
from .web_launch27 import open_desktop


def icon_paths():
    """Flatpak may have been installed since the current XDG session began."""
    theme = Gtk.IconTheme.get_for_display(Gdk.Display.get_default())
    paths = set(theme.get_search_path())
    for folder in model.catalog_dirs():
        icons = os.path.join(os.path.dirname(folder), "icons")
        if icons not in paths and os.path.isdir(icons):
            theme.add_search_path(icons)
            paths.add(icons)


def launch(app):
    """Only launch the selected entry. Never substitute an argv fallback after a denial."""
    if app is None:
        return False
    try:
        entry = model.current_entry(app)
        if entry is None:
            return False
        info = Gio.DesktopAppInfo.new_from_filename(entry.desktop_file)
        if not info or info.get_nodisplay() or info.get_is_hidden():
            return False
        # Honor Path, file placeholders, startup notification and D-Bus activation.
        return bool(open_desktop(info, Gio, []))
    except (GLib.Error, OSError, ValueError, TypeError):
        return False


class Watch:
    """One writer per process. Coalesce package transactions and discard stale results."""

    def __init__(self, deliver, load=None):
        self.deliver = deliver
        self.load = load or model.installed_entries
        self.timer = None
        self.busy = False
        self.revision = 0
        self.monitors = {}
        self._watch_dirs()
        icon_paths()

    def _watch_dirs(self):
        # A first user install may create several missing ancestors in one
        # transaction. In that case listen only for the missing path component.
        wanted = {}
        paths = model.catalog_dirs()
        try:
            paths.append(str(install_shortcuts.Inbox().ensure()))
        except (OSError, ValueError):
            pass
        for path in paths:
            target = path
            while not os.path.isdir(target):
                parent = os.path.dirname(target)
                if parent == target:
                    break
                target = parent
            first = os.path.relpath(path, target).split(os.sep)[0]
            wanted.setdefault(target, set()).add(first)
        for path, (monitor, names) in list(self.monitors.items()):
            if monitor.is_cancelled() or wanted.get(path) != names:
                monitor.cancel()
                del self.monitors[path]
        for path, names in wanted.items():
            if path in self.monitors:
                continue
            try:
                monitor = Gio.File.new_for_path(path).monitor_directory(
                    Gio.FileMonitorFlags.WATCH_MOVES, None)
            except GLib.Error:
                continue
            monitor.connect("changed", self._changed, names)
            self.monitors[path] = monitor, names

    def _changed(self, monitor, file, other, event, wanted):
        if not self.deliver:
            return
        if "." in wanted or any(f and f.get_basename() in wanted for f in (file, other)):
            self.request()

    def request(self, delay=160):
        if not self.deliver:
            return
        self.revision += 1
        if self.timer:
            GLib.source_remove(self.timer)
        self.timer = GLib.timeout_add(delay, self._start)

    def _start(self):
        self.timer = None
        if self.busy or not self.deliver:
            return False
        self._watch_dirs()
        self.busy = True
        revision = self.revision

        def read():
            data = None
            try:
                data = self.load()
            except (OSError, ValueError, RuntimeError):
                pass
            finally:
                GLib.idle_add(self._done, revision, data)

        threading.Thread(target=read, daemon=True, name="ming-catalog").start()
        return False

    def _done(self, revision, data):
        self.busy = False
        if self.deliver:
            if revision != self.revision:
                if not self.timer:
                    self.request(1)
            else:
                icon_paths()
                self.deliver(data)
        return False

    def close(self):
        self.deliver = None
        if self.timer:
            GLib.source_remove(self.timer)
            self.timer = None
        for monitor, _ in self.monitors.values():
            monitor.cancel()
        self.monitors.clear()
