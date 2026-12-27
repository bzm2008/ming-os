"""Scoped CSD policy and lifecycle. No running desktop or real settings needed."""
import importlib.util
from pathlib import Path
import re
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("csd27", ROOT / "assets/ming-cursors27/window_controls.py")
csd = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(csd)


@pytest.fixture
def prefs(tmp_path, monkeypatch):
    monkeypatch.delenv("GTK_THEME", raising=False)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    (tmp_path / "ming").mkdir()
    return tmp_path / "ming/settings.json"


def test_contrast_and_untrusted_settings_leave_native_controls(prefs, monkeypatch):
    assert csd._allow_colors()
    for theme in ("HighContrast:dark", "CustomTheme"):
        monkeypatch.setenv("GTK_THEME", theme)
        assert not csd._allow_colors()
    monkeypatch.setenv("GTK_THEME", "Adwaita:dark")
    for text in ('{"care.enabled":true}', '{"care":{"enabled":true,"contrast":"high"}}',
                 '{"care":[]}', '{"care.enabled":1}', '{', '[]', ' ' * csd.MAX_SETTINGS + '{}'):
        prefs.write_text(text)
        assert not csd._allow_colors()
    prefs.write_text('{"care":{"enabled":true},"care.contrast":"normal"}')
    assert csd._allow_colors()
    prefs.rename(prefs.with_suffix(".bak"))
    prefs.symlink_to(prefs.with_suffix(".bak"))
    assert not csd._allow_colors()


class Signals:
    def __init__(self):
        self.listeners = {}

    def connect(self, signal, fn):
        assert signal not in self.listeners
        self.listeners[signal] = fn
        return signal

    def disconnect(self, signal):
        del self.listeners[signal]

    def emit(self, signal):
        self.listeners[signal](self, *([None] if signal.startswith("notify::") else []))


@pytest.mark.parametrize("fixed", [False, True])
def test_only_explicit_main_headers_follow_theme_and_release_on_unrealize(prefs, monkeypatch, fixed):
    style, window = Signals(), Signals()
    style.get_high_contrast = Mock(return_value=False)
    style.get_dark = Mock(return_value=False)
    window.get_display = Mock(return_value="test-display")
    window.is_active = Mock(return_value=True)
    adw, gtk = Mock(), Mock(STYLE_PROVIDER_PRIORITY_APPLICATION=600)
    adw.StyleManager.get_default.return_value = style
    monkeypatch.setitem(sys.modules, "gi.repository", SimpleNamespace(Gtk=gtk, Adw=adw))
    monkeypatch.setattr(csd, "SHELL", csd.CSS)
    classes = [set(), set()]
    bars = [SimpleNamespace(add_css_class=c.add, remove_css_class=c.discard) for c in classes]
    csd.attach(window, *bars, light_header=fixed)
    for _ in range(2):
        window.emit("realize")
        provider = gtk.CssProvider.return_value
        provider.load_from_path.assert_called_with(str(csd.CSS))
        gtk.StyleContext.add_provider_for_display.assert_called_with("test-display", provider, 601)
        assert classes == [{"ming-jade-controls"}] * 2
        style.get_dark.return_value = True
        style.emit("notify::dark")
        expected = {"ming-jade-controls"} if fixed else {"ming-jade-controls", "ming-jade-dark"}
        assert classes == [expected] * 2
        style.get_high_contrast.return_value = True
        style.emit("notify::high-contrast")
        assert classes == [set(), set()]
        style.get_high_contrast.return_value = False
        style.emit("notify::high-contrast")
        assert classes == [expected] * 2
        prefs.write_text('{"care.enabled":true}')
        window.emit("notify::is-active")
        assert classes == [set(), set()]
        window.emit("unrealize")
        gtk.StyleContext.remove_provider_for_display.assert_called_with("test-display", provider)
        assert not style.listeners and set(window.listeners) == {"realize"}
        prefs.write_text('{}')
        style.get_dark.return_value = False


def test_all_states_use_settings_declarations_without_geometry_or_focus_changes():
    css = re.sub(r"/\*.*?\*/", "", csd.CSS.read_text(), flags=re.S)
    rules = re.findall(r"([^{}]+)\{([^{}]+)\}", css)
    assert rules
    for selectors, declarations in rules:
        jade, settings = (s.strip() for s in selectors.split(","))
        assert jade.startswith((".ming-jade-controls ", ".ming-jade-controls.", "window:backdrop .ming-jade-controls"))
        assert settings.startswith(".ming-settings-window")
        assert jade.split(" windowcontrols ")[1] == settings.split(" windowcontrols ")[1]
        assert ("ming-jade-dark" in jade) == ("ming-settings-dark" in settings)
        assert (":backdrop" in jade) == (":backdrop" in settings)
        assert {prop.partition(":")[0].strip() for prop in declarations.split(";") if prop.strip()} <= {
            "color", "background", "border-radius", "-gtk-icon-filter"}
    for button in ("minimize", "maximize", "close"):
        for state in (":hover", ":active", ":not(:hover):not(:active)"):
            assert f".ming-jade-controls windowcontrols button.{button}{state} image," in css
