#!/usr/bin/env python3
"""Offline GTK4 test with a fake owner, fake preferences and no system bus client."""
import os
from pathlib import Path
import subprocess
import sys
import time

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, GLib, Gtk


sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"assets"))
import ming_developer27 as ui


class MockLink:
    created = []

    def __init__(self):
        self.created.append(self)
        self.requests = []
        self.closed = False

    def open(self, done, lost):
        self.reply, self.lost = done, lost

    def run(self, action, done):
        self.requests.append(action)
        self.completed = done

    def close(self):
        self.closed = True


class Owner(Gtk.Window):
    def __init__(self):
        super().__init__(title="开发者模式（模拟账户）", default_width=440, default_height=610)
        self.visible_pref = False
        self.toasts = []
        self.scroll = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER)
        self.set_child(self.scroll)

    def backend_get_async(self, key, default, callback):
        assert key == ui.PREFERENCE and default is False
        callback(self.visible_pref)

    def backend_set_async(self, key, value, on_complete):
        assert key == ui.PREFERENCE and type(value) is bool
        self.visible_pref = value
        on_complete(True, {"value": value})

    def toast(self, text, severity=None):
        self.toasts.append(text)


def settle():
    until = time.monotonic() + .25
    while time.monotonic() < until:
        GLib.MainContext.default().iteration(False)
        time.sleep(.003)


def find(widget, name):
    if isinstance(widget, Adw.ActionRow) and widget.get_title() == name:
        return widget
    child = widget.get_first_child()
    while child is not None:
        match = find(child, name)
        if match is not None:
            return match
        child = child.get_next_sibling()
    return None


def run():
    ui._Connection = MockLink
    owner = Owner()
    panel = ui.build_panel(owner)
    owner.scroll.set_child(panel)
    owner.present()
    settle()
    assert not MockLink.created and not panel.tools.get_visible()
    panel.control.emit("clicked")
    assert panel.dialog.get_default_response() == "cancel"
    panel.dialog.response("cancel")
    assert not MockLink.created
    panel.control.emit("clicked")
    panel.dialog.response("accept")
    first, = MockLink.created
    assert panel.control.get_sensitive()
    first.reply(899)
    assert panel.tools.get_sensitive() and not owner.visible_pref
    panel.remember.set_active(True)
    assert owner.visible_pref
    settle()
    directory = os.environ.get("MING_UI_EVIDENCE_DIR")
    if directory:
        out = Path(directory)
        out.mkdir(parents=True, exist_ok=True)
        subprocess.run(["import", "-window", "root", str(out/"developer-panel.png")], check=True, timeout=8)
    restart = find(panel.tools, "重启蓝牙服务")
    restart.emit("activated")
    panel.dialog.response("cancel")
    assert not first.requests
    restart.emit("activated")
    panel.dialog.response("accept")
    assert first.requests == ["restart-bluetooth"]
    assert not panel.tools.get_sensitive()
    panel.control.emit("clicked")
    first.completed("restarted")
    assert not owner.toasts and first.closed and not panel.tools.get_sensitive()
    panel.shutdown()
    panel = ui.build_panel(owner)
    owner.scroll.set_child(panel)
    settle()
    assert len(MockLink.created) == 1
    assert panel.tools.get_visible() and not panel.tools.get_sensitive()
    panel.control.emit("clicked")
    panel.dialog.response("accept")
    second = MockLink.created[-1]
    assert second is not first
    second.reply(855)
    find(panel.tools, "检查防火墙").emit("activated")
    second.completed("limited")
    assert len(owner.toasts) == 1
    find(panel.tools, "重启打印服务").emit("activated")
    assert panel.dialog is not None
    second.lost()
    assert panel.dialog is None and not panel.tools.get_sensitive()
    assert second.closed and second.requests == ["verify-firewall"]
    panel.remember.set_active(False)
    assert not owner.visible_pref and not panel.tools.get_visible()
    panel.control.emit("clicked")
    panel.dialog.response("accept")
    pending = MockLink.created[-1]
    panel.shutdown()
    pending.reply(900)
    assert pending.closed and not panel.session.remaining()
    owner.close()
    settle()
    print("Developer panel: consent, persistence, independent requests, cancellation, lock and exit passed")


if __name__ == "__main__":
    assert __debug__ and sys.platform == "linux" and os.environ.get("GDK_BACKEND") == "x11"
    Adw.init()
    run()
