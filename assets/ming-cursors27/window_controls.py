"""Opt-in colors for existing native buttons on Ming's main Adw.HeaderBars."""
import json
import os
from pathlib import Path
import stat


SHELL = Path("/usr/bin/ming-shell")
CSS = Path(__file__).with_name("window-controls.css")
MAX_SETTINGS = 1024 * 1024


def _allow_colors():
    # Explicit GTK themes and high-contrast care settings take precedence.
    if os.environ.get("GTK_THEME", "").partition(":")[0].lower() not in ("", "adwaita", "default"):
        return False
    try:
        base = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
        if not base.is_absolute():
            return False
        path = base / "ming/settings.json"
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_SETTINGS:
                return False
            raw = os.read(fd, info.st_size + 1)
            if len(raw) != info.st_size:
                return False
        finally:
            os.close(fd)
        data = json.loads(raw.decode("utf-8"))
    except FileNotFoundError:
        return True
    except (OSError, ValueError, RuntimeError):
        return False
    if not isinstance(data, dict) or not isinstance(data.get("care", {}), dict):
        return False
    care = data.get("care", {})
    enabled = data.get("care.enabled", care.get("enabled", False))
    contrast = data.get("care.contrast", care.get("contrast", "high"))
    return enabled is False or (enabled is True and contrast == "normal")


_STATE = "_ming_window_controls27"


def _clear_classes(header):
    header.remove_css_class("ming-jade-controls")
    header.remove_css_class("ming-jade-dark")


def _gtk_facts(settings):
    if settings is None:
        return False, False
    theme = settings.get_property("gtk-theme-name")
    theme = theme.lower() if isinstance(theme, str) else ""
    contrast = "highcontrast" in theme or "high-contrast" in theme
    override = os.environ.get("GTK_THEME", "").lower().partition(":")[2]
    dark = (settings.get_property("gtk-application-prefer-dark-theme") is True
            or theme.endswith("-dark") or override=="dark")
    return contrast, dark


def detach(window, *headers):
    """Forget temporary main page headers before removing them from the window."""
    state = getattr(window, _STATE, None)
    if not state:
        return
    for header in headers:
        state["headers"] = [(bar, fixed) for bar, fixed in state["headers"] if bar is not header]
        _clear_classes(header)


def attach(window, *headers, light_header=False, gtk_only=False):
    """Opt in explicit GTK4 CSD main headers, never window actions or geometry.

    Gtk-only apps should not initialize libadwaita; their actual GTK theme
    and preference decide palette. Multiple registrations share one provider
    and signal set, including main pages built after the window is realized.
    Dialog and popover headers are deliberately not implicitly included.
    """
    from gi.repository import Gtk
    if not SHELL.is_file() or not CSS.is_file() or CSS.is_symlink():
        return
    state = getattr(window, _STATE, None)
    if state is not None:
        if state["gtk_only"] != gtk_only:
            return
        for header in headers:
            if not any(bar is header for bar, _ in state["headers"]):
                state["headers"].append((header, light_header))
        if state["sync"]:
            state["sync"]()
        return
    if gtk_only:
        style = Gtk.Settings.get_default()
        signal_names = ("notify::gtk-theme-name", "notify::gtk-application-prefer-dark-theme")
        facts = lambda: _gtk_facts(style)
    else:
        from gi.repository import Adw
        style = Adw.StyleManager.get_default()
        signal_names = ("notify::high-contrast", "notify::dark")
        facts = lambda: (style.get_high_contrast(), style.get_dark())
    state = {"headers": [(bar, light_header) for bar in headers],
             "gtk_only":gtk_only, "sync":None}
    setattr(window, _STATE, state)

    def realized(owner):
        if state["sync"] is not None:
            return
        display = owner.get_display()
        provider = Gtk.CssProvider()
        try:
            provider.load_from_path(str(CSS))
        except Exception:
            # Cosmetics are optional; a missing/incompatible style cannot
            # prevent a window from opening.
            return

        def sync(*_):
            try:
                high_contrast, is_dark = facts()
                active = not high_contrast and _allow_colors()
            except (TypeError, ValueError, AttributeError, RuntimeError):
                active, is_dark = False, False
            for bar, fixed in state["headers"]:
                dark = active and not fixed and is_dark
                (bar.add_css_class if active else bar.remove_css_class)("ming-jade-controls")
                (bar.add_css_class if dark else bar.remove_css_class)("ming-jade-dark")

        def activated(widget, _property):
            # Care mode can change in Settings while this app is in the background.
            if widget.is_active():
                sync()

        def cleanup(widget):
            for handler in handlers:
                style.disconnect(handler)
            widget.disconnect(focus)
            widget.disconnect(unrealize)
            Gtk.StyleContext.remove_provider_for_display(display, provider)
            for bar, _ in state["headers"]:
                _clear_classes(bar)
            state["sync"] = None

        Gtk.StyleContext.add_provider_for_display(
            display, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION + 1)
        handlers = [style.connect(signal, sync) for signal in signal_names] if style else []
        focus = owner.connect("notify::is-active", activated)
        unrealize = owner.connect("unrealize", cleanup)
        state["sync"] = sync
        sync()

    window.connect("realize", realized)
    if getattr(window, "get_realized", lambda: False)():
        realized(window)
