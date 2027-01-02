"""Panel fade lifetime under a deterministic clock, without a desktop session."""
import os
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import patch

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
from test_dock_render import _install_fake_gi, _restore


class Panel:
    def __init__(self):
        self.mapped = self.enabled = True
        self.opacity = 1
        self.ticks = {}
        self.handlers = {}
        self.serial = 0

    def get_settings(self):
        return self

    def get_property(self, key):
        assert key == "gtk-enable-animations"
        return self.enabled

    def connect(self, name, callback):
        self.serial += 1
        self.handlers[self.serial] = (name, callback)
        return self.serial

    def disconnect(self, tag):
        del self.handlers[tag]

    def emit(self, name, *args):
        for actual, callback in list(self.handlers.values()):
            if actual == name:
                callback(self, *args)

    def get_mapped(self):
        return self.mapped

    def set_opacity(self, value):
        self.opacity = value

    def get_opacity(self):
        return self.opacity

    def add_tick_callback(self, call):
        self.serial += 1
        self.ticks[self.serial] = call
        return self.serial

    def remove_tick_callback(self, tag):
        del self.ticks[tag]

    def step(self, elapsed):
        tag, = self.ticks
        if not self.ticks[tag](self, SimpleNamespace(get_frame_time=lambda: elapsed)):
            del self.ticks[tag]


class FadeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        saved, _ = _install_fake_gi([])
        try:
            from ming_shell import menus27
            cls.menus = menus27
        finally:
            _restore(saved)

    def setUp(self):
        self.panel = Panel()
        self.owner = SimpleNamespace(reduced=False)
        clock = patch.object(self.menus, "GLib", SimpleNamespace(get_monotonic_time=lambda: 0))
        clock.start()
        self.addCleanup(clock.stop)

    def open(self):
        self.menus.fade_in(self.panel, self.owner)

    def cleared(self):
        self.assertFalse(self.panel.ticks)
        self.assertIsNone(getattr(self.panel, "_fade", None))
        self.assertIsNone(getattr(self.panel, "_fade_preference", None))
        self.assertEqual([name for name, _ in self.panel.handlers.values()], ["unmap"])

    def test_interrupted_hidden_and_reopened(self):
        for _ in range(30):
            self.open()
            self.assertAlmostEqual(self.panel.opacity, .35)
            self.panel.step(50000)
            self.assertTrue(.35 < self.panel.opacity < 1)
            self.panel.mapped = False
            self.panel.emit("unmap")
            self.cleared()
            self.panel.mapped = True
        self.open()
        self.panel.step(149999)
        self.assertTrue(self.panel.ticks)
        self.panel.step(150000)
        self.cleared()
        self.assertEqual(self.panel.opacity, 1)

    def test_repeated_visible_open_replaces_tick_without_jumping(self):
        self.open()
        self.panel.step(25000)
        old = self.panel.ticks[self.panel._fade]
        level = self.panel.opacity
        self.open()
        self.assertEqual(len(self.panel.ticks), 1)
        self.assertFalse(old(self.panel, SimpleNamespace(get_frame_time=lambda: 999999)))
        self.assertEqual(self.panel.opacity, level)
        self.panel.step(150000)
        self.cleared()

    def test_disable_in_flight_and_reduced(self):
        self.open()
        self.panel.step(30000)
        self.panel.enabled = False
        self.panel.emit("notify::gtk-enable-animations", None)
        self.cleared()
        self.assertEqual(self.panel.opacity, 1)
        self.open()
        self.cleared()
        self.panel.enabled = True
        self.open()
        self.owner.reduced = True
        self.open()
        self.cleared()
        self.assertEqual(self.panel.opacity, 1)

    def test_hidden_panel_never_starts_a_clock(self):
        self.panel.mapped = False
        self.open()
        self.assertFalse(self.panel.ticks or self.panel.handlers)
