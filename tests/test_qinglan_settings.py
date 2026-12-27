"""Native controls and preference data, always with a synthetic HOME."""
import json
import os
import sys
from types import SimpleNamespace

import pytest

from test_settings_beta27 import load_module


def test_presentation_merge_and_scaling(tmp_path, monkeypatch):
    m = load_module(tmp_path, monkeypatch)
    path = m.native_config("settings.json")
    path.parent.mkdir()
    old = {"dock": {"pinned": ["os.ming.app.settings"], "opacity": 79}, "oobe": {"completed": True},
           "appearance": {"wallpaper": "sample.png"}, "other": {"integer": 12}}
    path.write_text(json.dumps(old))
    for k, options in m.PRESENTATION.items():
        section, item = k.split(".")
        for v in options:
            assert m.save_preference(path, k, v) == v
            old[section][item] = v
            assert json.loads(path.read_text()) == old
        for v in ["arbitrary", None, 1, False, {"malformed": True}]:
            before = path.read_bytes()
            with pytest.raises(ValueError):
                m.save_preference(path, k, v)
            assert path.read_bytes() == before
    assert not m.settings_measures(1136, 1, 130)[0]
    assert m.settings_measures(812, 2, 250)[0]
    assert m.settings_measures(840, 1, 309)[0]
    for scale in (1, 1.25, 1.5, 1.75, 2):
        for label_width in (88, 156, 309):
            _, single, full = m.settings_thresholds(scale, label_width)
            assert full >= single
            assert m.settings_measures(single - 1, scale, label_width)[:2] == (True, True)
            assert not m.settings_measures(single, scale, label_width)[0]
            assert m.settings_measures(full, scale, label_width)[:2] == (False, False)
    for width in range(360, 2100, 29):
        for factor in [1, 1.25, 1.5, 1.75, 2]:
            one, compact, sidebar, search = m.settings_measures(width, factor, int(120*factor))
            assert 100 <= search <= 320 and 221 <= sidebar <= 320
            if not one:
                assert width - sidebar >= 524


@pytest.mark.skipif(os.getenv("MING_SETTINGS_GTK_SMOKE") != "1", reason="private GTK display")
def test_native_settings_pilot(tmp_path, monkeypatch):
    from test_settings_surface27 import _capture
    from unittest.mock import Mock

    m = load_module(tmp_path, monkeypatch, gtk=True)
    m.Adw.init()
    app = m.Adw.Application(application_id="os.ming.TestAdaptive", flags=m.Gio.ApplicationFlags.NON_UNIQUE)
    assert app.register(None)
    errors = []
    monkeypatch.setattr(sys, "excepthook", lambda t, e, tb: errors.append(str(e)))
    # Keep real O_NOFOLLOW / O_CREAT / descriptor types for the settings writer.
    m.os = SimpleNamespace(**vars(os))
    m.os.path = SimpleNamespace(**vars(os.path))
    m.os.path.isfile = lambda p: str(p) == "/usr/bin/ming-shell" or os.path.isfile(p)
    m.run = lambda *_a, **_kw: (1, "", "")
    m.run_async = m.run_capture_async = lambda *_a, **_kw: None
    m.subprocess = SimpleNamespace(Popen=Mock(side_effect=AssertionError))
    def later(task, done):
        try:
            result = task()
        except Exception as exc:
            m.GLib.idle_add(done, None, str(exc))
        else:
            m.GLib.idle_add(done, result, None)
    m.run_task_async = later
    def pump():
        loop = m.GLib.MainLoop()
        m.GLib.timeout_add(450, loop.quit)
        loop.run()
        assert not errors, errors
    win = m.MingSettings(app)
    win.set_default_size(1100, 696)
    win.present()
    try:
        pump()
        assert not win.split.get_collapsed()
        assert "常用操作" in win.page_built, "home page failed to load"
        _capture(win, "qinglan-wide")
        win.navigate_to_page("外观与指针")
        pump()
        assert "外观与指针" in win.page_built
        picker = win.dock_layout_picker
        assert picker.value == "split"
        picker.buttons["classic"].set_active(True)
        assert picker.pending
        picker.commit()
        pump()
        path = m.native_config("settings.json")
        assert json.loads(path.read_text())["dock"]["layout"] == "classic"
        _capture(win, "qinglan-appearance")
        win.navigate_to_page("常用操作")
        home = win.content_stack.get_visible_child()
        history = list(win.page_history)
        assert history == ["常用操作", "外观与指针", "常用操作"]
        # Focus changes alone cannot trigger a page builder or write history.
        win.nav_list.select_row(win.nav_rows["Ming 账户"])
        assert win.content_stack.get_visible_child() is home and "Ming 账户" not in win.page_built
        window_settings = win._type_settings
        win._type_settings = SimpleNamespace(get_double=lambda _: 2.0)
        win._sync_type_size()
        win._type_settings = window_settings
        win.set_default_size(510, 545)
        pump()
        assert win.split.get_collapsed() and win.split.get_show_content()
        assert win.content_stack.get_visible_child_name() == "常用操作"
        assert win.content_stack.get_visible_child() is home and home.get_mapped()
        assert win.page_history == history and win.nav_rows["常用操作"].is_selected()
        assert win.split.measure(m.Gtk.Orientation.HORIZONTAL, -1)[0] <= win.get_width()
        assert win.search.grab_focus()
        pump()
        assert win.get_width() <= 530
        valid, bounds = win.search.compute_bounds(win)
        assert valid and bounds.get_x() > 0 and bounds.get_x()+bounds.get_width() < win.get_width()
        _capture(win, "qinglan-compact-200")
        win.split.set_show_content(False)
        pump()
        assert win.nav_list.get_mapped()
        assert win.nav_rows["常用操作"].is_selected()
        _capture(win, "qinglan-list-200")
        win.nav_list.emit("row-activated", win.nav_rows["常用操作"])
        pump()
        assert win.split.get_show_content() and home.get_mapped()
        assert win.search.grab_focus()
        win.search.set_text("铭卫")
        win.search.set_position(1)
        pump()
        assert win.search.get_position() == 1, "cursor moved before resizing"
        win.set_default_size(1150, 650)
        pump()
        assert not win.split.get_collapsed()
        assert win.content_stack.get_visible_child_name() == "常用操作"
        assert win.page_history == history and win.content_stack.get_visible_child() is home
        assert win.search.get_text() == "铭卫" and win.search.get_position() == 1
        focus = win.get_focus()
        assert focus == win.search or (focus and focus.is_ancestor(win.search))
        assert json.loads(path.read_text())["dock"]["layout"] == "classic"
    finally:
        win.close()
        pump()
