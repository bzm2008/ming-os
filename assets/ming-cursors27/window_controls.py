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


def attach(window, *headers, light_header=False):
    """Register before presentation. Fixed white headers need dark glyphs even in dark mode."""
    from gi.repository import Adw, Gtk

    if not SHELL.is_file() or not CSS.is_file() or CSS.is_symlink():
        return
    style = Adw.StyleManager.get_default()

    def realized(owner):
        display = owner.get_display()
        provider = Gtk.CssProvider()
        provider.load_from_path(str(CSS))

        def sync(*_):
            active = not style.get_high_contrast() and _allow_colors()
            dark = active and not light_header and style.get_dark()
            for bar in headers:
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

        Gtk.StyleContext.add_provider_for_display(
            display, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION + 1)
        handlers = [style.connect(signal, sync) for signal in ("notify::high-contrast", "notify::dark")]
        focus = owner.connect("notify::is-active", activated)
        unrealize = owner.connect("unrealize", cleanup)
        sync()

    window.connect("realize", realized)
