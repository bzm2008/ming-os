"""Settings integration, including a separate opt-in Debian GTK smoke.

GTK_A11Y=none GSK_RENDERER=cairo MING_SETTINGS_GTK_SMOKE=1 \
    xvfb-run -a -s '-screen 0 1024x768x24' /usr/bin/python3 -m pytest -q tests/test_settings_beta27.py
"""
import importlib.util
import io
import json
import os
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest


ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "assets/ming-settings.py"
TOOLS = {"ming-care", "ming-monitor", "ming-backup", "ming-share",
         "ming-compat", "ming-mirrors", "ming-search", "ming-files"}


def load_module(tmp_path, monkeypatch, *, gtk=False):
    for variable in ("HOME", "XDG_RUNTIME_DIR", "XDG_CONFIG_HOME", "XDG_CACHE_HOME",
                     "XDG_DATA_HOME", "XDG_STATE_HOME"):
        directory = tmp_path / variable
        directory.mkdir(mode=0o700)
        monkeypatch.setenv(variable, str(directory))
    for variable in ("USER", "LOGNAME", "USERNAME"):
        monkeypatch.setenv(variable, "settings-test")
    if not gtk:
        repository = SimpleNamespace(Adw=SimpleNamespace(ApplicationWindow=object, Application=object),
                                     Gtk=None, GLib=None, Gio=None, Gdk=None, Pango=None)
        monkeypatch.setitem(sys.modules, "gi", SimpleNamespace(require_version=lambda *_: None))
        monkeypatch.setitem(sys.modules, "gi.repository", repository)
    spec = importlib.util.spec_from_file_location("test_ming_settings", SOURCE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def settings(tmp_path, monkeypatch):
    return load_module(tmp_path, monkeypatch)


def test_native_theme_and_care_merge_existing_desktop_settings(settings):
    path = settings.native_config("settings.json")
    path.parent.mkdir()
    path.write_text(json.dumps({"appearance": {"wallpaper": "/tmp/test.png"},
                                "appearance.theme": "light", "power": {"lid_action": "nothing"}}))
    assert settings.save_native_appearance("--theme", "dark")["theme"] == "dark"
    assert settings.save_native_appearance("--font-size", "16")["font_size"] == 16
    settings.save_preference(path, "care.enabled", True)
    settings.save_preference(path, "care.text_scale", 1.35)
    assert settings.read_preferences(path) == {
        "appearance": {"theme": "dark", "font_size": 16, "wallpaper": "/tmp/test.png"},
        "power": {"lid_action": "nothing"}, "care": {"enabled": True, "text_scale": 1.35}}
    assert settings.save_native_appearance("--theme", "system")["theme"] == "system"
    assert settings.read_preferences(path)["appearance"]["theme"] == "auto"
    with pytest.raises(ValueError):
        settings.save_native_appearance("--font-size", "30")
    assert settings.native_appearance()["font_size"] == 16
    assert path.stat().st_mode & 0o077 == 0


@pytest.mark.parametrize("bad", ['{"care":42}', "[1]", "{broken"])
def test_invalid_existing_settings_are_not_overwritten(settings, bad):
    path = settings.native_config("settings.json")
    path.parent.mkdir()
    path.write_text(bad)
    with pytest.raises(ValueError):
        settings.save_preference(path, "care.enabled", True)
    assert path.read_text() == bad


def test_clipboard_only_requests_the_session_panel(settings):
    runtime = Path(os.environ["XDG_RUNTIME_DIR"]) / "ming"
    with pytest.raises(OSError):
        settings.request_clipboard_panel()
    runtime.mkdir(mode=0o700)
    settings.request_clipboard_panel()
    request = runtime / "shell-request"
    assert list(runtime.iterdir()) == [request]
    assert request.read_bytes() == b"clipboard-history\n"
    assert request.stat().st_mode & 0o077 == 0
    assert not list(Path(os.environ["XDG_CONFIG_HOME"]).iterdir())
    assert '"clipboard-history": "toggle_clipboard_history"' in (
        ROOT / "desktop/shell/ming_shell/app_gtk.py").read_text()


class Switch:
    def __init__(self, **_):
        self.callback = None
        self.active = False
        self.sensitive = True

    def connect(self, _signal, callback):
        self.callback = callback

    def get_active(self):
        return self.active

    def set_active(self, active):
        if self.active != active:
            self.active = active
            if self.callback:
                self.callback(self, None)

    def set_sensitive(self, value):
        self.sensitive = value


def test_search_switch_only_changes_file_preference_and_reverts_failed_write(settings):
    row = Switch()
    path = settings.native_config("search.json")
    settings.save_preference(path, "other", 42)
    settings.Adw = SimpleNamespace(PreferencesGroup=Mock(), SwitchRow=lambda **_: row)
    settings.Gtk = SimpleNamespace(Button=Mock())
    owner = Mock()
    settings.MingSettings.add_privacy_settings(owner, Mock())
    assert row.active
    row.set_active(False)
    assert settings.read_preferences(path) == {"files": False, "other": 42}
    settings.save_preference = Mock(side_effect=OSError("busy"))
    row.set_active(True)
    assert not row.active
    owner.toast.assert_called_once()
    settings.save_preference.assert_called_once_with(path, "files", True)


def test_unconfirmed_switch_and_backend_reply_restore_previous_value(settings):
    settings.Adw = SimpleNamespace(SwitchRow=Switch)
    owner = object.__new__(settings.MingSettings)
    owner.native_shell = False
    owner.toast = Mock()
    replies = iter(['{"ok":true,"value":false}', '{"ok":true,"value":false}', "[]", "{}"])
    settings.run_capture_async = lambda cmd, timeout, on_done: on_done(0, next(replies), "")
    row = owner.backend_switch_row("Test", "Test", "notification_dnd")
    for _ in range(3):
        row.set_active(True)
        assert row.sensitive and not row.active
    assert owner.toast.call_count == 3


def test_launch_failure_tries_next_available_without_false_success(settings):
    settings.shutil = SimpleNamespace(which=lambda cmd: cmd)
    launch = Mock(side_effect=[OSError(), None, OSError()])
    settings.subprocess = SimpleNamespace(Popen=launch)
    owner = object.__new__(settings.MingSettings)
    owner.toast = Mock()
    owner.launch_first_available([["first"], ["second"]], "missing")
    assert launch.call_count == 2
    owner.toast.assert_not_called()
    owner.launch_first_available([["first"]], "missing")
    owner.toast.assert_called_once_with("missing", "warning")


@pytest.mark.skipif(os.environ.get("MING_SETTINGS_GTK_SMOKE") != "1",
                    reason="opt-in Debian GTK4/libadwaita smoke under Xvfb")
def test_all_pages_under_xvfb(tmp_path, monkeypatch):
    assert os.environ.get("DISPLAY"), "Run under xvfb-run"
    monkeypatch.setenv("GSETTINGS_BACKEND", "memory")
    monkeypatch.setenv("GTK_A11Y", "none")
    monkeypatch.setenv("GSK_RENDERER", "cairo")
    monkeypatch.setenv("DBUS_SESSION_BUS_ADDRESS", "unix:path=" + str(tmp_path / "no-session"))
    monkeypatch.setenv("DBUS_SYSTEM_BUS_ADDRESS", "unix:path=" + str(tmp_path / "no-system"))
    m = load_module(tmp_path, monkeypatch, gtk=True)
    m.Adw.init()
    app = m.Adw.Application(application_id="os.ming.Tests.SettingsBeta",
                            flags=m.Gio.ApplicationFlags.NON_UNIQUE)
    app.register(None)
    errors, launched, messages = [], [], []
    monkeypatch.setattr(sys, "excepthook", lambda kind, exc, tb: errors.append(repr(exc)))
    m.write_feedback_detail_log = errors.append
    m.MingSettings.toast = lambda self, text, *_: messages.append(text)
    m.MingSettings.watch_radio_sleep = lambda self: None
    m.MingSettings.sca_client = lambda self: SimpleNamespace(SERVICES={}, ACCOUNT_ERRORS={})
    m.MingSettings.read_text_scale = staticmethod(lambda: 100)
    m.shutil = SimpleNamespace(which=lambda cmd: cmd if Path(cmd).name in TOOLS else None,
                               disk_usage=lambda path: SimpleNamespace(total=100, used=40))
    m.subprocess = SimpleNamespace(Popen=lambda cmd, **kw: launched.append(cmd))
    m.open = lambda *a, **kw: io.StringIO("")
    m.os = SimpleNamespace(**vars(os))
    m.os.path = SimpleNamespace(**vars(os.path))
    m.os.path.isfile = lambda x: str(x) == "/usr/bin/ming-shell" or os.path.isfile(x)
    m.os.access = lambda path, mode: Path(path).name in TOOLS
    m.os.stat = lambda path: SimpleNamespace(st_dev=1)
    m.NATIVE_WALLPAPER = str(ROOT / "desktop/design/wallpapers/terrace.png")

    def unexpected(*args, **kwargs):
        errors.append("Unexpected command or request")
        raise RuntimeError(errors[-1])

    m.run = m.run_async = m.run_capture_stdin_async = m.request_clipboard_panel = unexpected
    m.load_device_control = unexpected

    def capture(cmd, timeout=10, on_done=None):
        assert "pkexec" not in cmd and "set" not in cmd
        if on_done:
            m.GLib.idle_add(on_done, 1, "", "模拟组件不可用")

    def dispatch(task, on_done=None):
        # Never execute an application probe, including account, storage and radio.
        if task is m.native_appearance:
            m.GLib.idle_add(on_done, {"theme": "system", "wallpaper": None, "font_size": 14}, None)
        elif on_done:
            m.GLib.idle_add(on_done, None, "模拟组件不可用")

    m.run_capture_async = capture
    m.run_task_async = dispatch
    window = m.MingSettings(app)
    window.present()

    def pump():
        loop = m.GLib.MainLoop()
        m.GLib.timeout_add(80, loop.quit)
        loop.run()

    def descendants(widget):
        yield widget
        child = widget.get_first_child()
        while child:
            yield from descendants(child)
            child = child.get_next_sibling()

    try:
        pump()
        assert window.native_shell
        assert set(window.nav_rows) == set(m.PAGE_ALIASES.values())
        tool_buttons = []
        for title in window.nav_rows:
            window.navigate_to_page(title)
            pump()
            assert not errors, (title, errors)
            assert title in window.page_built
            assert window.content_stack.get_visible_child_name() == title
            page = window.content_stack.get_visible_child()
            assert isinstance(page, m.Gtk.ScrolledWindow) and page.get_mapped()
            for widget in descendants(page):
                if isinstance(widget, m.Gtk.Button) and widget.get_label() == "打开":
                    tool_buttons.append(widget)
                if isinstance(widget, m.Adw.ActionRow):
                    assert not any(term in (widget.get_subtitle() or "") for term in ("Xfwm", "Xfconf"))
        assert not launched
        for button in tool_buttons:
            button.emit("clicked")
        assert {Path(cmd[0]).name for cmd in launched} == TOOLS
        assert ["/usr/local/bin/ming-backup", "--migrate"] in launched
        window.search.set_text("剪贴板")
        window.open_search_result(window.search)
        pump()
        assert window.content_title.get_text() == "安全"
        assert not errors
        assert not (Path(os.environ["XDG_RUNTIME_DIR"]) / "ming/shell-request").exists()
    finally:
        window.close()
        pump()


def test_unverified_security_never_prompts_or_reports_enabled_on_page_open(settings):
    owner = object.__new__(settings.MingSettings)
    owner.native_shell = True
    owner.security_page = Mock()
    owner.security_page.get_root.return_value = owner
    owner.security_admin_button = Mock()
    owner.security_verify_button = Mock()
    owner.security_summary_row = Mock()
    for key in ("firewall_switch", "ssh_switch", "security_updates_switch", "home_profile_switch"):
        button = Switch()
        button.set_subtitle = Mock()
        setattr(owner, key, button)
    settings.os = SimpleNamespace(access=lambda path, mode: path == "/usr/sbin/nft", X_OK=os.X_OK)
    probe = {"ok": True, "firewall": {"configured": True, "rules_loaded": False, "effective": False},
             "profile": {"configured": "home"}, "ssh": {"installed": False},
             "security_updates": {"configured": True, "effective": True}}
    commands = []

    def command(argv, timeout, on_done):
        commands.append(argv)
        if "ming-admin-bootstrap" in argv[0]:
            on_done(0, '{"ok":true,"ready":true}', "")
        elif argv[0] == "pkexec":
            on_done(126, "", "cancelled")
        else:
            on_done(0, json.dumps(probe), "")

    settings.run_capture_async = command
    owner.refresh_security_status()
    assert not any("pkexec" in cmd for cmd in commands)
    assert not owner.firewall_switch.active and not owner.firewall_switch.sensitive
    assert not owner.home_profile_switch.sensitive and not owner.ssh_switch.sensitive
    assert not owner.security_updates_switch.active and not owner.security_updates_switch.sensitive
    owner.security_verify_button.set_visible.assert_called_with(True)
    owner.refresh_security_status(verify=True)
    assert commands[-1] == ["pkexec", "/usr/local/sbin/ming-security-control", "status", "--json"]
    assert not owner.firewall_switch.sensitive
    owner.security_summary_row.set_title.assert_called_with("安全状态暂不可用")
    probe["firewall"].update(rules_loaded=True, effective=True)
    owner.refresh_security_status(confirmed=json.dumps(probe))
    assert owner.firewall_switch.active and owner.firewall_switch.sensitive


@pytest.mark.parametrize("payload", ["{}", "[]", '{"ok":true}', '{"ok":true,"value":"wrong"}'])
def test_default_app_needs_matching_readback(settings, payload):
    owner = object.__new__(settings.MingSettings)
    owner.toast = Mock()
    completed = Mock()
    settings.run_capture_async = lambda cmd, timeout, on_done: on_done(0, payload, "")
    owner.backend_command_async(["default-app", "set", "files", "ming-files.desktop"],
                                on_complete=completed)
    completed.assert_called_once_with(False)
    owner.toast.assert_called_once()


def test_search_rejects_unsafe_or_oversize_config(settings, tmp_path):
    path = settings.native_config("search.json")
    path.parent.mkdir(parents=True)
    other = tmp_path / "other.json"
    other.write_text('{"files":true}')
    path.symlink_to(other)
    with pytest.raises(ValueError):
        settings.save_preference(path, "files", False)
    assert other.read_text() == '{"files":true}'
    with pytest.raises(ValueError):
        settings.save_preference(path.with_name("test.json"), "unknown", float("nan"))
    oversized = tmp_path / "search.json"
    oversized.write_text(" " * 16385 + "{}")
    with pytest.raises(ValueError):
        settings.read_preferences(oversized)
