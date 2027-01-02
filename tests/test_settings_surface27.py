"""Settings page geometry and synthetic, window-only evidence in the isolated GTK job."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from test_settings_beta27 import load_module


def test_selection_scroll_uses_visible_coordinates_and_preserves_gutters(tmp_path, monkeypatch):
    target = load_module(tmp_path, monkeypatch)._nav_scroll_target
    # RC4: highlighted row at screen y=678, viewport y=92..708.
    assert target(34, 0, 774, 616, 586, 46) == 60
    assert target(60, 0, 774, 616, 560, 46) == 60
    assert target(60, 0, 774, 616, -5, 46) == 45
    assert target(0, 0, 774, 616, -5, 46) == 0
    assert target(155, 0, 774, 616, 570, 46) == 158
    assert target(10, 0, 774, 80, 12, 78) == 21
    assert target(4, 0, 80, 180, 12, 46) == 0
    assert target(34, 0, 774, 0, 0, 0) == 34


def _mock_modules(module, monkeypatch):
    # No actual shell collectors are imported or called, even in the GTK tests.
    monkeypatch.setattr(sys, "path", list(sys.path))
    monkeypatch.setitem(sys.modules, "ming_shell", SimpleNamespace(
        levels27=SimpleNamespace(), sounds27=SimpleNamespace(cue_for_volume=Mock(), play_async=Mock())))
    return module.native_page_module("ming_levels27")


def test_system_sound_switch_preserves_other_native_settings(tmp_path, monkeypatch):
    import json
    module = load_module(tmp_path, monkeypatch)
    path = tmp_path / "settings.json"
    path.write_text(json.dumps({"audio": {"output": "synthetic"}, "notifications": {"dnd": True}}))
    assert module.save_preference(path, "audio.system_sounds", False) is False
    assert json.loads(path.read_text()) == {
        "audio": {"output": "synthetic", "system_sounds": False}, "notifications": {"dnd": True}}
    with pytest.raises(ValueError):
        module.save_preference(path, "audio.system_sounds", "false")



def test_optional_sound_preferences_are_boolean_per_event_and_preserve_user_data(tmp_path, monkeypatch):
    import json
    module = load_module(tmp_path, monkeypatch)
    path = tmp_path / "settings.json"
    path.write_text(json.dumps({"audio": {"output": "synthetic", "system_sounds": False},
                                "notifications": {"dnd": True}, "user_extra": {"keep": 123}}))
    keys = ("sound_screenshot", "sound_storage_ready", "sound_storage_ejected", "sound_task_complete")
    for key in keys:
        assert module.save_preference(path, "audio."+key, True) is True
        with pytest.raises(ValueError):
            module.save_preference(path, "audio."+key, "true")
    assert json.loads(path.read_text()) == {
        "audio": {"output": "synthetic", "system_sounds": False, **dict.fromkeys(keys, True)},
        "notifications": {"dnd": True}, "user_extra": {"keep": 123}}

def _level(name):
    if name == "volume":
        return dict(ok=True, available=True, target="fixture", label="内置扬声器",
                    description="仿真音频设备 <A> & B", reason="", level=35, minimum=0, muted=False)
    assert name == "brightness"
    return dict(ok=False, available=False, target="", label="", description="fixture",
                reason="未检测到可用的内屏背光。")


def test_clock_date_uses_single_unambiguous_local_offset(tmp_path, monkeypatch):
    module = load_module(tmp_path, monkeypatch).native_page_module("ming_datetime27")
    for zone, shown in [("+0000", "    UTC"), ("+0800", "    UTC+08:00"),
                        ("-0330", "    UTC-03:30"), ("", "")]:
        module.time = SimpleNamespace(strftime=lambda pattern, _: zone if pattern == "%z" else "日期")
        assert module.clock_date(None) == "日期" + shown


def test_device_notes_use_plain_text_and_clear_model_after_disconnect(tmp_path, monkeypatch):
    module = _mock_modules(load_module(tmp_path, monkeypatch), monkeypatch)
    row = object.__new__(module.LevelRow)
    row.name, row.closed, row.pending = "volume", False, None
    row.note, row.value, row.action, row.scale, row.handler = Mock(), Mock(), Mock(), Mock(), 1
    audio = _level("volume")
    row._show(audio)
    row.note.set_text.assert_called_once_with(audio["label"])
    row.note.set_tooltip_text.assert_called_once_with(audio["description"])
    row.note.remove_css_class.assert_called_with("ming-level-reason")
    row.value.set_text.assert_called_with("35%")
    assert module._device_text(dict(audio, description=audio["label"])) == (audio["label"], None)
    assert module._device_text(dict(audio, description="  ")) == (audio["label"], None)
    assert module._device_text(dict(audio, reason="写入失败", ok=False)) == ("写入失败", None)
    assert module._device_text(dict(audio, ok=False)) == ("设备暂时不可用。", None)
    row._show(_level("brightness"))
    row.note.set_text.assert_called_with("未检测到可用的内屏背光。")
    row.note.set_tooltip_text.assert_called_with(None)
    row.note.add_css_class.assert_called_with("ming-level-reason")
    row.value.set_text.assert_called_with("不可用")
    row.scale.set_sensitive.assert_called_with(False)
    row._show(None)
    row.note.set_text.assert_called_with("设备暂时不可用。")


def _capture(window, name):
    evidence = os.environ.get("MING_UI_EVIDENCE_DIR")
    if not evidence or not shutil.which("import"):
        return
    import gi
    gi.require_version("GdkX11", "4.0")
    from gi.repository import GdkX11
    xid = GdkX11.X11Surface.get_xid(window.get_surface())
    assert xid > 0
    destination = Path(evidence) / ("settings-fixture-" + name + ".png")
    destination.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["import", "-window", str(xid), str(destination)], check=True, timeout=12)
    assert destination.read_bytes().startswith(b"\x89PNG\r\n\x1a\n")


def _widgets(parent):
    yield parent
    child = parent.get_first_child()
    while child is not None:
        yield from _widgets(child)
        child = child.get_next_sibling()


@pytest.mark.skipif(os.environ.get("MING_SETTINGS_GTK_SMOKE") != "1",
                    reason="opt-in Xvfb GTK4 test with synthetic device data")
def test_settings_search_visibility_and_dark_large_text(tmp_path, monkeypatch):
    assert os.environ.get("DISPLAY")
    monkeypatch.setenv("GSETTINGS_BACKEND", "memory")
    monkeypatch.setenv("GTK_A11Y", "none")
    monkeypatch.setenv("GSK_RENDERER", "cairo")
    for bus in ("SESSION", "SYSTEM"):
        monkeypatch.setenv("DBUS_" + bus + "_BUS_ADDRESS", "unix:path=" + str(tmp_path / bus))
    m = load_module(tmp_path, monkeypatch, gtk=True)
    m.Adw.init()
    app = m.Adw.Application(application_id="os.ming.Tests.SettingsSurface",
                            flags=m.Gio.ApplicationFlags.NON_UNIQUE)
    app.register(None)
    errors = []
    monkeypatch.setattr(sys, "excepthook", lambda kind, exc, tb: errors.append(repr(exc)))
    m.write_feedback_detail_log = errors.append
    m.os = SimpleNamespace(**vars(os))
    m.os.path = SimpleNamespace(**vars(os.path))
    m.os.path.isfile = lambda p: str(p) == "/usr/bin/ming-shell" or os.path.isfile(p)
    m.os.access = lambda *_: True

    def forbidden(*args, **kwargs):
        errors.append("Unexpected device or command request")
        raise AssertionError(errors[-1])

    m.run = m.run_async = m.run_capture_async = m.load_device_control = forbidden
    m.subprocess = SimpleNamespace(Popen=forbidden, run=forbidden)
    levels = _mock_modules(m, monkeypatch)
    levels.levels27 = SimpleNamespace(read_control=_level, external_ports=lambda: [],
                                     write_control=forbidden, ddc=forbidden, software=forbidden)
    levels._async = lambda task, deliver: m.GLib.idle_add(deliver, task())
    clock = m.native_page_module("ming_datetime27")
    clock.zones = lambda: ["Asia/Shanghai"]
    m.time_sync_snapshot = forbidden
    m.run_task_async = lambda task, done: m.GLib.idle_add(
        done, dict(state="synced", automatic=True, timezone="Asia/Shanghai"), None)
    energy = m.native_page_module("ming_energy27")
    energy.read_profiles = lambda _: dict(options={
        key: dict(blocked=False, reason="") for key in ("power-saver", "balanced")},
        active="balanced", error="")
    energy.read_supplies = lambda _: dict(batteries=[], external=True, error="")
    energy.change_profile = forbidden
    m.native_page_module = {"ming_levels27": levels, "ming_datetime27": clock,
                            "ming_energy27": energy}.__getitem__

    def pump():
        loop = m.GLib.MainLoop()
        m.GLib.timeout_add(300, loop.quit)
        loop.run()
        assert not errors

    def check_selected(title):
        assert window.content_title.get_text() == title and title in window.page_built
        assert window.content_stack.get_visible_child_name() == title
        page = window.content_stack.get_visible_child()
        assert not any(isinstance(widget, m.Adw.PreferencesGroup) and widget.get_title() == title
                       for widget in _widgets(page))
        # On a compact surface verify the active detail, then expose the
        # list before measuring it. A hidden page retains its old allocation.
        compact = window.split.get_collapsed()
        if compact:
            saved_history = list(window.page_history)
            assert window.split.get_show_content() and window.content_stack.get_mapped()
            window.split.set_show_content(False)
            pump()
        row = window.nav_list.get_selected_row()
        assert row is window.nav_rows[title] and row.get_mapped()
        ok, bounds = row.compute_bounds(window.nav_scroll)
        assert ok and bounds.get_height() > 0
        y, bottom = bounds.get_y(), bounds.get_y() + bounds.get_height()
        page_size = window.nav_scroll.get_vadjustment().get_page_size()
        assert y >= 4 and bottom <= page_size - 4, (title, y, bottom, page_size)
        if compact:
            window.nav_list.emit("row-activated", row)
            pump()
            assert window.split.get_show_content() and window.page_history == saved_history
            assert window.content_stack.get_visible_child_name() == title and page.get_mapped()
            assert window.content_stack.get_visible_child() is page

    window = m.MingSettings(app)
    previous = window.style_manager.get_color_scheme()
    try:
        window.style_manager.set_color_scheme(m.Adw.ColorScheme.FORCE_LIGHT)
        window.present()
        pump()
        check_selected("常用操作")
        _capture(window, "home")
        # These are also the window-relative click targets in the VM acceptance flows.
        for widget, x, y in ((window.search, 413, 38),
                             (window.nav_rows["网络与蓝牙"], 102, 269),
                             (window.nav_rows["高级设置"], 88, 571)):
            ok, area = widget.compute_bounds(window.split)
            assert ok and area.get_x() < x < area.get_x() + area.get_width()
            assert area.get_y() < y < area.get_y() + area.get_height()
        for term, title in (("ntp", "日期与时间"), ("energy", "电源与电池"), ("ddc", "声音与亮度")):
            window.search.grab_focus()
            window.search.set_text(term)
            pump()
            window.search.emit("activate")
            pump()
            _capture(window, term)
            check_selected(title)
        volume, panel = window.level_controls.controls
        assert volume.note.get_text() == _level("volume")["label"]
        assert volume.note.get_tooltip_text() == _level("volume")["description"]
        assert panel.note.get_text() == _level("brightness")["reason"]
        assert not panel.scale.get_sensitive() and panel.note.has_css_class("ming-level-reason")
        old_height = volume.note.get_height()
        window.style_manager.set_color_scheme(m.Adw.ColorScheme.FORCE_DARK)
        pump()
        assert window.has_css_class("ming-settings-dark")
        _capture(window, "levels-dark")
        window.set_default_size(812, 500)
        # Inject the value at the read boundary without writing to a settings backend.
        original = window._type_settings
        try:
            window._type_settings = SimpleNamespace(get_double=lambda key: 2.0)
            window._sync_type_size()
        finally:
            window._type_settings = original
        pump()
        _capture(window, "levels-compact-200")
        check_selected("声音与亮度")
        assert volume.note.get_height() > old_height
        assert window.get_width() <= 850 and window.get_height() <= 550
        window.navigate_to_page("常用操作")
        pump()
        check_selected("常用操作")
    finally:
        window.close()
        window.style_manager.set_color_scheme(previous)
        pump()
