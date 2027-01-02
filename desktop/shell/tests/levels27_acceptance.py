#!/usr/bin/env python3
"""Ming 27 controls exercise. Default is simulated and needs no GTK or /sys.

--gtk checks the settings controls and non-focusing, single-instance OSD on X11.
--audio is intended for an isolated VM session. It temporarily selects private
null sinks, verifies readback and records only their monitor, then restores the
original default. It never sets the level of a real sink. A monitor can be
pre-fader, so captured signal is not evidence of acoustic output or attenuation.
"""
import argparse
from contextlib import contextmanager
from functools import partial
import json
import math
import os
from pathlib import Path
import queue
import struct
import subprocess
import sys
import tempfile
import time
from unittest.mock import patch

here = Path(__file__).resolve()
sys.path[:0] = [str(here.parents[1]), str(here.parents[3] / "assets")]
from ming_shell import levels27 as controls
from ming_shell.hotkeys27 import MediaKeys


class SimulatedAudio:
    def __init__(self):
        self.name = "speaker"
        self.index = 27
        self.level = 40
        self.muted = False
        self.port = "analog-output-speaker"
        self.writes = []

    def __call__(self, argv):
        if argv == ["pactl", "get-default-sink"]:
            return 0, self.name
        if argv == ["pactl", "--format=json", "list", "sinks"]:
            return 0, json.dumps([{"name": self.name, "index": self.index,
                                   "active_port": self.port, "mute": self.muted,
                                   "volume": {"mono": {"value_percent": f"{self.level}%"}}}])
        assert argv[2] == str(self.index)
        self.writes.append(argv)
        if argv[1] == "set-sink-volume":
            self.level = int(argv[3].rstrip("%"))
        elif argv[1] == "set-sink-mute":
            self.muted = argv[3] == "1"
        else:
            raise AssertionError(argv)
        return 0, ""


def hotkeys(root, runner):
    replies = []
    inbox = queue.Queue()

    def operate(name, value, **kwargs):
        return controls.write_control(name, value, runner=runner, fs_root=root, **kwargs)

    keys = MediaKeys(lambda fn, *args: inbox.put((fn, args)),
                     lambda name, result: replies.append((name, result)), operate)

    def press(action):
        tmp = root / "new-request"
        path = root / "osd-request"
        tmp.write_text(action + "\n")
        tmp.replace(path)
        keys.receive(path)
        keys.receive(path)  # a duplicate GFileMonitor event must not step twice
        callback, args = inbox.get(timeout=5)
        callback(*args)
        assert not keys.busy and not keys.pending
        return replies[-1][1]

    assert press("brightness-up")["level"] == 50
    assert press("brightness-down")["level"] == 40
    assert press("volume-up")["level"] == 45
    assert press("volume-mute")["muted"]
    assert not press("volume-mute")["muted"]
    assert press("volume-down")["level"] == 40
    keys.stop()
    print("PASS media keys, duplicate notifications, 5/10 steps, mute")


def gtk_controls(root, runner):
    import gi
    gi.require_version("Gtk", "4.0")
    gi.require_version("Adw", "1")
    from gi.repository import Gtk, Adw, GLib
    from ming_levels27 import add_level_controls
    from ming_shell.osd import Osd

    Adw.init()

    def settle(condition, timeout=8):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            while GLib.MainContext.default().iteration(False):
                pass
            if condition():
                return
            time.sleep(.01)
        raise AssertionError("GTK state did not converge")

    # Inject a temporary tree into both the initial probe and every slider write.
    read_control = controls.read_control
    read = lambda name, *_: read_control(name, runner=runner, fs_root=root)
    write = partial(controls.write_control, runner=runner, fs_root=root)
    with patch.object(controls, "external_ports", return_value=[]), \
            patch.object(controls, "read_control", side_effect=read), \
            patch.object(controls, "write_control", side_effect=write) as setter:
        window = Gtk.Window(default_width=380, default_height=340)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        window.set_child(box)
        group = add_level_controls(box)
        window.present()
        sound, panel = group.controls
        settle(lambda: panel.target and sound.target and window.get_mapped())
        assert panel.scale.get_sensitive()
        for percent in (40, 52, 67, 59):
            panel.scale.set_value(percent)
        settle(lambda: not panel.pending and not panel.busy)
        assert setter.call_count == 1 and panel.value.get_text() == "59%"
        assert (root / "panel" / "brightness").read_text() == "59"
        sound.action.emit("clicked")
        settle(lambda: sound.action.get_label() == "取消静音")
        sound.action.emit("clicked")
        settle(lambda: sound.action.get_label() == "静音")
        osd = Osd()
        was_active = window.is_active()
        assert osd.show("volume", 25, device="测试音频")
        settle(lambda: osd.window.get_mapped())
        xid = osd._xid
        assert osd.show("brightness", 59)
        assert osd._xid == xid and osd._value.get_text() == "59%"
        assert osd.show("brightness", None, error="未连接内屏")
        assert not osd._value.get_visible() and osd._title.get_text() == "未连接内屏"
        assert not osd.window.is_active() and (not was_active or window.is_active())
        settle(lambda: not osd.window.get_visible())
        osd.stop()
        window.destroy()
        print("PASS GTK controls, one final write, OSD reuse, error display and timeout")


@contextmanager
def null_pair():
    def pactl(*args):
        return subprocess.check_output(["pactl", *args], universal_newlines=True, timeout=8).strip()

    old = pactl("get-default-sink")
    names = [f"ming27_lab_{os.getpid()}_{i}" for i in (1, 2)]
    loaded = []
    try:
        for name in names:
            loaded.append(pactl("load-module", "module-null-sink", "sink_name=" + name))

        def choose(name):
            pactl("set-default-sink", name)
            end = time.monotonic() + 3
            while time.monotonic() < end:
                state = controls.read_control("volume")
                if state.get("sink") == name:
                    return state
                time.sleep(.08)
            raise AssertionError("private sink was not selected")

        yield names, choose
    finally:
        try:
            if old and old != "auto_null":
                pactl("set-default-sink", old)
        finally:
            for module in reversed(loaded):
                pactl("unload-module", module)


def monitor_peak(name):
    raw = ["--raw", "--format=s16le", "--rate=48000", "--channels=1", "--latency-msec=40"]
    tone = b"".join(struct.pack("<h", round(3000 * math.sin(i * math.pi / 48)))
                    for i in range(24000))
    with tempfile.TemporaryFile() as recording:
        process = subprocess.Popen(["parec", "--device=" + name + ".monitor", *raw],
                                   stdout=recording)
        try:
            time.sleep(.55)
            subprocess.run(["paplay", "--device=" + name, *raw], input=tone, check=True, timeout=5)
            time.sleep(.5)
        finally:
            process.terminate()
            process.wait(timeout=3)
        recording.seek(0)
        samples = recording.read()
        assert samples, "monitor did not return PCM"
        return max(abs(sample[0]) for sample in struct.iter_unpack("<h", samples))


def audio():
    with null_pair() as (names, choose):
        state = choose(names[0])
        target = state["target"]
        peaks = {}
        for level in (0, 25, 75):
            state = controls.write_control("volume", level, expected=target, muted=False)
            assert state["ok"] and abs(state["level"] - level) <= 1, state
            peaks[str(level)] = monitor_peak(names[0])
        assert peaks["75"] > 0, peaks
        state = controls.write_control("volume", None, expected=target, toggle=True)
        assert state["ok"] and state["muted"], state
        peaks["mute"] = monitor_peak(names[0])
        other = choose(names[1])
        blocked = controls.write_control("volume", 95, expected=target)
        assert not blocked["ok"] and blocked["level"] == other["level"], blocked
        assert choose(names[0])["muted"]
        print("PASS virtual sink readback 0/25/75/mute, route guard. Monitor peaks:", peaks)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--gtk", action="store_true")
    parser.add_argument("--audio", action="store_true")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory) / "backlight"
        panel = root / "panel"
        panel.mkdir(parents=True)
        (panel / "max_brightness").write_text("100")
        (panel / "brightness").write_text("40")
        simulated = SimulatedAudio()
        hotkeys(root, simulated)
        if args.gtk:
            gtk_controls(root, simulated)
    if args.audio:
        audio()


if __name__ == "__main__":
    main()
