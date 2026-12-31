"""Two independent RandR dummy outputs, real Ming WM and GTK Dock, synthetic clients."""
import hashlib
import json
import os
from pathlib import Path
import sys
import subprocess
import time
from types import SimpleNamespace
from unittest.mock import Mock, patch

HERE = Path(__file__).resolve()
ROOT = HERE.parents[3]
sys.path[:0] = [str(HERE.parent), str(ROOT / "tools/qa/dual27"), str(ROOT / "tools/qa/motion2701")]
import runpy
FrameReader = runpy.run_path(str(ROOT / "tools/qa/windowvm2701/guest.py"))["FrameReader"]
import probe_dual as lab
import motion
from pixels import anchor, contains, evidence

# Reuse the established guard, Xorg startup/authentication, independent GDK
# topology inspection, diagnostic output and shutdown. The sole entry-point
# override makes its subprocess invoke this test, rather than the old one.
lab.__file__ = str(HERE)
RESULT = lab.RESULT
RESULT.update(scope="real two-output RandR dummy backend, native Ming SSD and synthetic self-drawn X11 title; "
                    "actual GTK Taskbar and XTEST input; no physical GPU or installed system",
              transitions=[], windows=[], hotplug_verified=False)
LEFT, RIGHT = (0, 0, 1280, 800), (1280, 0, 1024, 768)
WM = Path("/usr/local/bin/ming-wm")
COLOR = 0xEC28C4
PEER = 0x247D4E
SAMPLE_MS = 10


class Harness:
    def __init__(self, bar, wm):
        from Xlib import X, XK, display, protocol
        from Xlib.ext import xtest
        from gi.repository import GLib
        self.X, self.XK, self.protocol, self.xtest = X, XK, protocol, xtest
        self.d = display.Display()
        self.root = self.d.screen().root
        self.reader = FrameReader(self.root.id)
        self.ctx = GLib.MainContext.default()
        self.bar, self.wm = bar, wm
        self.controls, self.deletes, self.keys, self.control_events = {}, {}, {}, []
        self.outputs = {"DUMMY0": LEFT, "DUMMY1": RIGHT}

    def prop(self, window, name):
        value = window.get_full_property(self.d.intern_atom(name), self.X.AnyPropertyType)
        return list(value.value) if value is not None else []

    def request(self, client, name, *values):
        msg = self.protocol.event.ClientMessage(window=client, client_type=self.d.intern_atom(name),
                                                data=(32, list(values) + [0]*(5-len(values))))
        self.root.send_event(msg, event_mask=self.X.SubstructureRedirectMask | self.X.SubstructureNotifyMask)
        self.d.flush()

    def managed(self, client):
        return client.id in self.prop(self.root, "_NET_CLIENT_LIST")

    def viewable(self, client):
        return client.get_attributes().map_state == self.X.IsViewable

    def active(self, client):
        return (self.prop(self.root, "_NET_ACTIVE_WINDOW") == [client.id]
                and getattr(self.d.get_input_focus().focus, "id", None) == client.id)

    def drain(self):
        # Keep independent GTK taskbar and X11 fixture queues live.
        for _ in range(24):
            if not self.ctx.pending():
                break
            self.ctx.iteration(False)
        while self.d.pending_events():
            event = self.d.next_event()
            xid = getattr(getattr(event, "window", None), "id", None)
            if event.type == self.X.ButtonRelease and xid in self.controls:
                client, command = self.controls[xid]
                self.control_events.append(command)
                if command == "minimize":
                    self.request(client, "WM_CHANGE_STATE", 3)
                else:
                    self.request(client, "_NET_CLOSE_WINDOW", 0, 2)
            elif event.type == self.X.ClientMessage and event.client_type == self.d.intern_atom("WM_PROTOCOLS"):
                if event.data[1][0] == self.d.intern_atom("WM_DELETE_WINDOW"):
                    self.deletes[xid] = self.deletes.get(xid, 0) + 1
            elif event.type == self.X.KeyPress and event.detail == self.keycode():
                self.keys[xid] = self.keys.get(xid, 0) + 1

    def wait(self, label, predicate, timeout=5):
        stop = time.monotonic() + timeout
        while time.monotonic() < stop and self.wm.poll() is None:
            self.drain()
            if predicate():
                return
            time.sleep(.008)
        raise RuntimeError(label)

    def settle(self, seconds=.24):
        stop = time.monotonic() + seconds
        self.wait("settlement", lambda: time.monotonic() >= stop, seconds+1)

    def absolute(self, window):
        geometry = window.get_geometry()
        origin = self.root.translate_coords(window, 0, 0)
        return origin.x, origin.y, geometry.width, geometry.height

    def body(self, client):
        x, y, w, h = self.absolute(client)
        sample = self.root.get_image(x+w//2, y+h//2, 1, 1, self.X.ZPixmap, 0xffffff)
        return int.from_bytes(sample.data[:3], "little")

    def top(self, client, kind):
        parent = client.query_tree().parent
        extents = self.prop(client, "_NET_FRAME_EXTENTS")
        if kind == "ssd":
            lab.require(parent.id != self.root.id and len(extents) == 4 and extents[2] >= 28,
                        "server titlebar missing")
            return parent
        lab.require(parent.id == self.root.id and (not extents or extents == [0]*4),
                    "duplicate frame on self-drawn title")
        return client

    def fixture(self, kind, ident, x, y, color=COLOR):
        X = self.X
        client = self.root.create_window(x, y, 300, 220, 0, X.CopyFromParent,
                                        background_pixel=color,
                                        event_mask=X.KeyPressMask | X.StructureNotifyMask)
        client.set_wm_class(ident, ident)
        client.set_wm_name("Ming QA " + kind)
        client.set_wm_protocols([self.d.intern_atom("WM_DELETE_WINDOW")])
        client.change_property(self.d.intern_atom("_NET_WM_WINDOW_TYPE"), self.d.intern_atom("ATOM"), 32,
                               [self.d.intern_atom("_NET_WM_WINDOW_TYPE_NORMAL")])
        if kind == "csd":
            client.change_property(self.d.intern_atom("_GTK_FRAME_EXTENTS"), self.d.intern_atom("CARDINAL"), 32, [0]*4)
            header = client.create_window(0, 0, 300, 32, 0, X.CopyFromParent, background_pixel=0x21463C)
            for command, px, color in (("minimize", 236, 0xD89723), ("close", 266, 0xD64458)):
                button = header.create_window(px, 3, 27, 26, 0, X.CopyFromParent, background_pixel=color,
                                              event_mask=X.ButtonPressMask | X.ButtonReleaseMask)
                self.controls[button.id] = (client, command)
                button.map()
            header.map()
        self.d.sync()
        return client

    def capture(self):
        geom = self.root.get_geometry()
        width, height = geom.width, geom.height
        return self.reader.read((0,0,width,height))

    def shot(self, name):
        image = self.capture()
        target = lab.PROOF / (name + ".png")
        image.save(target)
        return hashlib.sha256(target.read_bytes()).hexdigest()

    def click(self, point):
        x, y = point
        self.xtest.fake_input(self.d, self.X.MotionNotify, x=x, y=y)
        self.xtest.fake_input(self.d, self.X.ButtonPress, 1)
        self.xtest.fake_input(self.d, self.X.ButtonRelease, 1)
        self.d.flush()

    def button(self, client, kind, command):
        if kind == "csd":
            target = next(window for window, value in self.controls.items()
                          if value == (client, command))
            x, y, w, h = self.absolute(self.d.create_resource_object("window", target))
            return x+w//2, y+h//2
        x, y, w, _ = self.absolute(self.top(client, kind))
        top = self.prop(client, "_NET_FRAME_EXTENTS")[2]
        size = min(40, top)
        index = 1 if command == "close" else 3
        return x+w-4-index*size+size//2, y+top//2

    def keycode(self):
        return self.d.keysym_to_keycode(self.XK.string_to_keysym("z"))

    def key(self):
        self.xtest.fake_input(self.d, self.X.KeyPress, self.keycode())
        self.xtest.fake_input(self.d, self.X.KeyRelease, self.keycode())
        self.d.flush()

    def focus_key(self, client):
        self.wait("no intended input focus", lambda: self.active(client))
        before = self.keys.get(client.id, 0)
        self.key()
        self.wait("real key not received", lambda: self.keys.get(client.id, 0) > before, 1)

    def dock_rect(self, client):
        matches = []
        def observed():
            for item, widget in zip(self.bar._items, self.bar._buttons):
                if client.id not in item.xids:
                    continue
                ok, rect = widget.compute_bounds(self.bar.window)
                if not ok:
                    return False
                x, y = self.bar.plan.surface[:2]
                actual = (round(x+rect.get_x()), round(y+rect.get_y()),
                          round(rect.get_width()), round(rect.get_height()))
                published = tuple(self.prop(client, "_NET_WM_ICON_GEOMETRY"))
                if actual == published and contains(LEFT, actual):
                    matches.append(actual)
                    return True
            return False
        try:
            self.wait("real Dock published anchor did not match its button", observed)
        except Exception:
            RESULT["anchor_failure"] = dict(
                xid=client.id, managed=self.managed(client), pending=self.bar._anchor_tick is not None,
                published=self.prop(client,"_NET_WM_ICON_GEOMETRY"),
                cached=self.bar._icon_rects.get(client.id),
                taskbar_groups=[list(item.xids) for item in self.bar._items],
                gtk_size=[(widget.get_width(),widget.get_height()) for widget in self.bar._buttons])
            lab.publish()
            raise
        return matches[0]

    def restore_from_dock(self, client, expected=None):
        rect = expected if expected is not None else self.dock_rect(client)
        x, y, w, h = rect
        self.click((x+w//2, y+h//2))

    def destroy(self, client):
        for xid in [xid for xid, target in self.controls.items() if target[0].id == client.id]:
            del self.controls[xid]
        client.destroy()
        self.d.flush()

    def trace(self, offset):
        data = (lab.PROOF / "wm.log").read_bytes()[offset:]
        return [line.decode(errors="replace") for line in data.splitlines() if b"transition kind=" in line]

    def motion(self, name, kind, client, focus, monitor, action, final, icon=None, map_focus=False):
        from PIL import Image
        before = self.capture()
        offset = (lab.PROOF / "wm.log").stat().st_size
        seen = self.keys.get(focus.id, 0)
        started = time.monotonic()
        action()
        frames = []
        focus_ms = key_ms = None
        deadline = started + .4
        while time.monotonic() < deadline:
            self.drain()
            if map_focus and focus_ms is None and self.managed(focus) and not self.active(focus):
                self.request(focus, "_NET_ACTIVE_WINDOW", 2)
                map_focus = False
            if focus_ms is None and self.active(focus):
                focus_ms = round((time.monotonic()-started)*1000, 3)
                self.key()
            if key_ms is None and self.keys.get(focus.id, 0) > seen:
                key_ms = round((time.monotonic()-started)*1000, 3)
            image = self.capture()
            frames.append((round((time.monotonic()-started)*1000, 3), image))
            time.sleep(max(0, started + len(frames)*SAMPLE_MS/1000 - time.monotonic()))
        self.wait("transition endpoint " + name, final)
        self.settle(.12)
        after = self.capture()
        vacancy = after if kind in ("minimize", "close") else before
        target, route = anchor(monitor, icon if icon else (0, 0, 0, 0))
        trace = self.trace(offset)
        expected_start = "kind=" + kind + " event=start"
        expected_finish = "kind=" + kind + " event=finish"
        folder = lab.PROOF / name
        folder.mkdir()
        saved = [(0, before)] + frames + [(round((time.monotonic()-started)*1000, 3), after)]
        samples = []
        crop = (monitor[0], monitor[1], monitor[0]+monitor[2], monitor[1]+monitor[3])
        def reduced(image):
            return image.crop(crop).resize((monitor[2]//2, monitor[3]//2), Image.Resampling.NEAREST)
        start_small, finish_small = reduced(before), reduced(after)
        for index, (stamp, image) in enumerate(saved):
            file = folder / ("%03d.png" % index)
            image.save(file)
            metrics = evidence(image, vacancy, monitor, target)
            others = [evidence(image, vacancy, rect, target)["body_pixels"]
                      for rect in self.outputs.values() if rect != monitor]
            stats = motion.pixel_stats(reduced(image), start_small, finish_small)
            samples.append(dict(t_ms=stamp, file=file.name, sha256=hashlib.sha256(file.read_bytes()).hexdigest(),
                                spatial=metrics, foreign_body_pixels=max(others, default=0), **stats))
        interior = samples[1:-1]
        intermediate = sum(row["start_pixels"] > 100 and row["finish_pixels"] > 100 for row in interior)
        endpoints = (samples[0]["spatial"]["body_bbox"], samples[-1]["spatial"]["body_bbox"])
        bodies = {tuple(row["spatial"]["body_bbox"]) for row in interior
                  if row["spatial"]["body_bbox"] is not None and row["spatial"]["body_pixels"] >= 15
                  and row["spatial"]["body_bbox"] not in endpoints}
        last_changed = max((row["t_ms"] for row in interior if row["finish_pixels"] > 0), default=0)
        stable = next((row["t_ms"] for row in interior if row["t_ms"] > last_changed), None)
        first_changed = next((row["t_ms"] for row in interior if row["start_pixels"] > 100), None)
        record = dict(name=name, kind=kind, monitor=monitor, published_icon=icon, anchor=target,
                      anchor_route=route, focus_ms=focus_ms, key_ms=key_ms, key_within_100_ms=key_ms is not None and key_ms <= 100,
                      first_change_ms=first_changed, sampled_stable_ms=stable, sample_count=len(frames),
                      intermediate=intermediate, distinct_moving_body_boxes=len(bodies), trace=trace, samples=samples)
        RESULT["transitions"].append(record)
        lab.publish()
        lab.require(any(expected_start in row for row in trace) and any(expected_finish in row for row in trace),
                    "motion not completed: " + name)
        lab.require(intermediate >= 2 and bodies, "no sampled intermediate client motion: " + name)
        lab.require(focus_ms is not None and key_ms is not None and key_ms <= 150,
                    "input focus blocked: " + name)
        if icon:
            lab.require(max(row["spatial"]["anchor_corridor_pixels"] for row in interior) >= 15,
                        "no client pixels in the expected anchor corridor: " + name)
            lab.require(max(row["foreign_body_pixels"] for row in interior) < 150,
                        "client motion crossed to the wrong output: " + name)
        return record

    def close_case(self, label, client, kind, peer, monitor):
        count = self.deletes.get(client.id, 0)
        offset = (lab.PROOF / "wm.log").stat().st_size
        self.click(self.button(client, kind, "close"))
        self.wait("first close protocol missing", lambda: self.deletes.get(client.id, 0) == count+1)
        self.settle()
        lab.require(self.managed(client) and self.viewable(client) and self.active(client) and self.body(client) == COLOR,
                    "canceled close hid its live window")
        lab.require(not any("kind=close event=start" in row for row in self.trace(offset)),
                    "client animated away before confirming")
        self.focus_key(client)
        RESULT["windows"].append({"name": label, "cancel_close": True,
                                  "canceled_frame_sha256": self.shot(label + "-cancel-close")})
        self.click(self.button(client, kind, "close"))
        self.wait("second close protocol missing", lambda: self.deletes.get(client.id, 0) == count+2)
        self.motion(label + "-close", "close", client, peer, monitor, lambda: self.destroy(client),
                    lambda: not self.managed(client) and self.active(peer))

    def pair(self, label, kind, monitor, peer, x, y):
        client = self.fixture(kind, "fixture-0" if kind == "ssd" else "fixture-1", x, y)
        self.motion(label + "-open", "open", client, client, monitor, client.map,
                    lambda: self.managed(client) and self.viewable(client) and self.body(client) == COLOR,
                    map_focus=True)
        top = self.top(client, kind)
        lab.require(contains(monitor, self.absolute(top)), "window is not on intended monitor")
        icon = self.dock_rect(client)
        self.motion(label + "-minimize", "minimize", client, peer, monitor,
                    lambda: self.click(self.button(client, kind, "minimize")),
                    lambda: self.managed(client) and not self.viewable(client), icon=icon)
        icon = self.dock_rect(client)
        self.motion(label + "-restore", "restore", client, client, monitor,
                    lambda: self.restore_from_dock(client, icon),
                    lambda: self.viewable(client) and self.active(client) and self.body(client) == COLOR, icon=icon)
        self.close_case(label, client, kind, peer, monitor)

    def hotplug(self, peer):
        visible = self.fixture("ssd", "fixture-0", RIGHT[0]+70, 78, PEER)
        hidden = self.fixture("csd", "fixture-1", RIGHT[0]+425, 330)
        visible.map()
        self.d.flush()
        self.wait("hotplug visible witness", lambda: self.managed(visible) and self.viewable(visible))
        hidden.map()
        self.d.flush()
        self.wait("hotplug hidden witness", lambda: self.managed(hidden) and self.viewable(hidden))
        self.request(hidden, "_NET_ACTIVE_WINDOW", 2)
        self.focus_key(hidden)
        self.settle()
        ids = [surface.ming_xid for surface in self.bar.surfaces]
        before = dict(native=self.absolute(visible), csd=self.absolute(hidden),
                      anchor=self.dock_rect(hidden), image=self.shot("before-hotplug"))
        offset = (lab.PROOF / "wm.log").stat().st_size
        self.click(self.button(hidden, "csd", "minimize"))
        self.wait("minimize before disconnect", lambda: not self.viewable(hidden)
                  and any("kind=minimize event=start" in row for row in self.trace(offset)))
        lab.randr("--output", "DUMMY1", "--off", "--output", "DUMMY0",
                  "--mode", "QA1280", "--primary", "--pos", "0x0", "--fb", "1280x800")
        self.outputs = {"DUMMY0": LEFT}
        self.wait("hotplug live monitor topology", lambda: lab.topology()["outputs"] == self.outputs
                  and lab.gdk_layout(self.bar.window.get_display())["outputs"] == [LEFT])
        self.settle(.5)
        after_native = self.absolute(visible)
        after_hidden = self.absolute(hidden)
        info = dict(before=before, live_randr=lab.topology(), gdk=lab.gdk_layout(self.bar.window.get_display()),
                    native=after_native, hidden=after_hidden, trace=self.trace(offset),
                    screen=self.shot("after-hotplug"), dock_xids_preserved=ids == [
                        surface.ming_xid for surface in self.bar.surfaces])
        RESULT["hotplug"] = info
        lab.publish()
        lab.require(info["dock_xids_preserved"] and self.bar.monitor == LEFT and self.managed(hidden)
                    and not self.viewable(hidden) and self.viewable(visible)
                    and contains(LEFT, after_native) and contains(LEFT, after_hidden),
                    "removed output left a client outside remaining monitor")
        self.restore_from_dock(visible)
        self.focus_key(visible)
        icon = self.dock_rect(hidden)
        self.motion("hotplug-csd-restore", "restore", hidden, hidden, LEFT,
                    lambda: self.restore_from_dock(hidden, icon),
                    lambda: self.viewable(hidden) and self.active(hidden) and self.body(hidden) == COLOR, icon=icon)
        self.destroy(visible)
        self.wait("native cleanup", lambda: not self.managed(visible))
        self.settle(.3)
        self.close_case("hotplug-csd", hidden, "csd", peer, LEFT)
        self.focus_key(peer)
        RESULT["hotplug_verified"] = True
        RESULT["hotplug"]["final_screen_sha256"] = self.shot("hotplug-finished")
        lab.publish()


def exercise():
    lab.configure()
    lab.randr("--output", "DUMMY0", "--mode", "QA1280", "--primary", "--pos", "0x0",
              "--output", "DUMMY1", "--mode", "QA1024", "--pos", "1280x0")
    expected = {"DUMMY0": LEFT, "DUMMY1": RIGHT}
    real = lab.topology()
    lab.require(real["outputs"] == expected and real["primary"] == "DUMMY0"
                and "Monitors: 2" in real["active"], "two independent live outputs are required")
    RESULT["topology"] = real
    import gi
    gi.require_version("Gtk", "4.0")
    gi.require_version("Gdk", "4.0")
    gi.require_version("GdkX11", "4.0")
    from gi.repository import Gdk, Gio, Gtk
    Gtk.init()
    lab.require(sorted(lab.gdk_layout(Gdk.Display.get_default())["outputs"]) == sorted(expected.values()),
                "live GDK did not enumerate distinct output rectangles")
    sys.path[:0] = [str(ROOT / "desktop/shell"), str(ROOT / "tools/qa/scaling27")]
    from ming_shell import notify_model, status_model, taskbar27
    import probe as qa
    directory = qa.catalog()
    settings = {"appearance": {"wallpaper": str(ROOT / "desktop/design/wallpapers/terrace.png")},
                "dock": {"layout": "split", "pinned": [
                    [name, str(directory / (name + ".desktop"))] for name in ("fixture-0", "fixture-1", "fixture-2")]}}
    config = Path(os.environ["XDG_CONFIG_HOME"]) / "ming/settings.json"
    config.parent.mkdir(mode=0o700, exist_ok=True)
    config.write_text(json.dumps(settings))
    RESULT["wm_sha256"] = hashlib.sha256(WM.read_bytes()).hexdigest()
    with (lab.PROOF / "wm.log").open("wb") as stream:
        wm = subprocess.Popen([str(WM)], env=dict(os.environ, MING_WM_FRAME_STATS="1", MING_WM_LOW_MEMORY="0"),
                              stdout=stream, stderr=subprocess.STDOUT)
    harness = bar = None
    try:
        app = Gtk.Application(flags=Gio.ApplicationFlags.NON_UNIQUE)
        app.register(None)
        app.notifications = SimpleNamespace(model=notify_model.NotificationModel())
        app.shell_service = None
        app.apply_show_desktop = app.apply_show_launcher = app.apply_toggle_launcher = lambda: False
        bar = app.dock = taskbar27.Taskbar(app, None, settings)
        collector = bar.status.collector
        collector.dispatch = Mock(return_value=(False, "unavailable"))
        collector.snapshot = lambda _: status_model.build_snapshot(
            {"kind": "disconnected"}, {"available": False},
            {"present": True, "percent": 86, "state": "discharging"}, {"reachable": False})
        with patch.object(taskbar27.status_collect, "read_control", return_value={"ok": False}), \
                patch.object(taskbar27.status_collect, "write_control") as write, \
                patch.object(taskbar27.dock, "launch_argv", return_value=False) as launch:
            harness = Harness(bar, wm)
            harness.wait("WM startup", lambda: bool(harness.prop(harness.root, "_NET_WORKAREA")))
            bar.present()
            harness.wait("primary GTK Dock placement", lambda: bar.monitor == LEFT and bar.window.get_mapped())
            peer = harness.fixture("csd", "fixture-2", 70, 65, PEER)
            peer.map()
            harness.d.flush()
            harness.wait("peer window map", lambda: harness.managed(peer) and harness.viewable(peer))
            harness.request(peer, "_NET_ACTIVE_WINDOW", 2)
            harness.focus_key(peer)
            harness.settle(.4)
            RESULT["initial_screen_sha256"] = harness.shot("initial-dual")
            harness.pair("secondary-ssd", "ssd", RIGHT, peer, 1380, 170)
            harness.pair("secondary-csd", "csd", RIGHT, peer, 1410, 170)
            harness.pair("primary-ssd", "ssd", LEFT, peer, 330, 210)
            harness.hotplug(peer)
            launch.assert_not_called()
            write.assert_not_called()
            collector.dispatch.assert_not_called()
            lab.require(not RESULT["callbacks"], "GTK callback failure")
            RESULT["status"] = "verified"
            lab.publish()
    finally:
        if bar:
            bar.stop()
        if harness:
            harness.reader.close()
            harness.d.close()
        wm.terminate()
        try:
            wm.wait(timeout=5)
        except subprocess.TimeoutExpired:
            wm.kill()
            wm.wait(timeout=5)


if __name__ == "__main__":
    lab.exercise = exercise
    if sys.argv[1:] == ["--inspect"]:
        sys.exit(lab.inspect_display())
    if sys.argv[1:] == ["--session"]:
        sys.exit(lab.session())
    sys.exit(lab.run())
