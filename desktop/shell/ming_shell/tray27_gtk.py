"""Expandable, keyboard-accessible tray inside the existing control center."""

import os

from gi.repository import Gtk

from . import tray27 as sni
from .tray27_bus import Watcher


def _column():
    return Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)


def _label(value):
    return Gtk.Label(label=value, xalign=0, wrap=True, wrap_mode=2, ellipsize=3, lines=2,
                     max_width_chars=20, hexpand=True)


class Row:
    def __init__(self, tray, entry):
        self.tray, self.entry, self.info = tray, entry, entry.info
        self.generation = 0
        self.box = _column()
        self.title = _label(self.info.name)
        self.box.append(self.title)
        self.buttons = Gtk.Box(spacing=6, homogeneous=True)
        self.buttons.add_css_class("meter")
        self.box.append(self.buttons)
        if self.info.activate:
            self.open = Gtk.Button(label="打开", hexpand=True)
            self.open.connect("clicked", self._invoke, None)
            self.buttons.append(self.open)
        self.toggle = Gtk.ToggleButton(label="菜单", visible=bool(self.info.menu), hexpand=True)
        self.toggle.set_tooltip_text("查看应用菜单中的打开和退出选项")
        self.toggle.connect("toggled", self._menu)
        self.buttons.append(self.toggle)
        self.menu = Gtk.Box(spacing=6, homogeneous=True, visible=False)
        self.box.append(self.menu)
        self.message = _label("")
        self.message.add_css_class("detail")
        self.box.append(self.message)
        self.buttons.set_visible(bool(self.info.activate or self.info.menu))
        self._message("" if self.buttons.get_visible() else "应用未提供可用的托盘操作")

    def _message(self, value):
        self.message.set_text(value)
        self.message.set_visible(bool(value))

    def reset(self):
        self.generation += 1
        self.toggle.set_active(False)
        if self.buttons.get_visible():
            self._message("")

    def _current(self, generation):
        return (self.tray.rows.get(self.entry) is self and self.generation == generation
                and self.box.get_mapped() and self.tray.group.get_expanded() and self.tray.allowed())

    def _menu(self, button):
        button.set_label("收起" if button.get_active() else "菜单")
        self.generation += 1
        generation = self.generation
        while self.menu.get_first_child():
            self.menu.remove(self.menu.get_first_child())
        self.menu.set_visible(False)
        self._message("")
        if not button.get_active() or not self._current(generation):
            return

        def ready(items):
            if not self._current(generation):
                return
            if not items:
                self._message("没有可用的打开或退出选项")
                return
            for item in items:
                action = Gtk.Button(label="退出" if item.kind == "quit" else "打开", hexpand=True)
                action.connect("clicked", self._invoke, item)
                self.menu.append(action)
            self._message("仅显示应用菜单中的打开和退出选项")
            self.menu.set_visible(True)

        self._message("正在读取应用菜单…")
        if not self.tray.watcher.request(self.entry, sni.menu_actions(self.entry.source, self.info), ready):
            self._message("应用正在刷新，请重新展开菜单")

    def _invoke(self, button, choice):
        generation = self.generation

        def allowed():
            return self._current(generation) and button.get_mapped() and button.is_sensitive()

        def sent(ok):
            if allowed():
                if ok and choice and choice.kind == "quit":
                    self._message("已请求应用退出")
                elif ok:
                    self.tray.opened()
                else:
                    self._message("应用未响应或菜单已变化，请重新展开后台应用")

        if allowed():
            task = sni.dispatch(self.entry.source, os.getuid(), self.info, choice, allowed)
            if not self.tray.watcher.request(self.entry, task, sent):
                self._message("正在处理，请稍后再试")


class Tray:
    def __init__(self, bus, allowed, opened):
        self.allowed, self.opened = allowed, opened
        self.rows = {}
        self.group = Gtk.Expander(label="后台应用", visible=False)
        self.body = _column()
        self.body.set_margin_top(8)
        self.group.set_child(self.body)
        self.group.connect("notify::expanded", self._expanded)
        self.watcher = Watcher(bus, self._changed)

    def _expanded(self, *_):
        for entry, row in list(self.rows.items()):
            if self.group.get_expanded():
                # Also catches clients that removed a path but retained the connection.
                self.watcher.refresh(entry)
            else:
                row.reset()

    def _changed(self, entry):
        previous = self.rows.pop(entry, None)
        if previous:
            self.body.remove(previous.box)
        if entry.info:
            row = self.rows[entry] = Row(self, entry)
            self.body.append(row.box)
        if not self.rows:
            self.group.set_expanded(False)
        self.group.set_label("后台应用（%d）" % len(self.rows))
        self.group.set_visible(bool(self.rows))

    def close(self):
        self.watcher.close()
