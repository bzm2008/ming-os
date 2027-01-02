#!/usr/bin/env python3
"""Sample real X11 window motion from a private Xvfb. No installed session used."""
import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
import time

MODES = {
    "baseline": {},
    "enabled": {},
    "disabled": {"appearance": {"animations": False}},
    "lightweight": {"appearance": {"lightweight": True}},
    "low-memory": {},
    "care": {"care": {"enabled": True, "motion": "off"}},
    "direct": {"compositor": {"enabled": False}},
}
FRAME = re.compile(rb"frame seq=(\d+) pixels=(\d+) captures=(\d+) moves=(\d+) releases=(\d+)")
COLOR = 0xDA4388
PEER_COLOR = 0x2D8F68
SAMPLE_SECONDS = .010
WINDOW_SECONDS = .36


def percentile(values, fraction):
    return sorted(values)[max(0, math.ceil(fraction * len(values)) - 1)]


def summary(rows, field):
    values = [r[field] for r in rows if r[field] is not None]
    return ({"p50": round(statistics.median(values), 3),
             "p95": round(percentile(values, .95), 3), "max": round(max(values), 3)}
            if values else None)


def proc_sample(pid):
    if pid is None:
        return None
    stat = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
    status = Path(f"/proc/{pid}/status").read_text()
    rss = re.search(r"^VmRSS:\s+(\d+)", status, re.M)
    return {"cpu_ms": (int(stat[11]) + int(stat[12])) * 1000 / os.sysconf("SC_CLK_TCK"),
            "rss_kib": int(rss[1]) if rss else 0}


def private_xvfb_pid():
    """Confirm this process belongs to xvfb-run on Linux, matching its display."""
    display = os.environ.get("DISPLAY", "")
    assert re.fullmatch(r":\d+", display), display
    parent = os.getppid()
    for item in Path(f"/proc/{parent}/task/{parent}/children").read_text().split():
        args = Path(f"/proc/{item}/cmdline").read_bytes().split(b"\0")
        if args and args[0].endswith(b"Xvfb") and display.encode() in args:
            return int(item)
    raise RuntimeError("No private Xvfb sibling; refusing to sample DISPLAY")


def pixel_stats(image, start, finish):
    from PIL import ImageChops

    # Preserve pixel geometry for the recorded ROI. Comparison uses a 2x nearest
    # subsample to keep QA overhead small while ignoring X11's unused pad byte.
    def difference(a, b):
        channels = ImageChops.difference(a, b).split()
        return ImageChops.lighter(ImageChops.lighter(channels[0], channels[1]), channels[2])

    a = difference(image, start)
    b = difference(image, finish)
    a_box = a.getbbox()
    return {"start_pixels": a.width * a.height - a.histogram()[0],
            "finish_pixels": b.width * b.height - b.histogram()[0],
            "start_difference_bbox": list(a_box) if a_box else None}


def exercise(args):
    from PIL import Image, ImageChops
    from Xlib import X, XK, display, protocol
    from Xlib.ext import xtest

    server_pid = private_xvfb_pid()
    d = display.Display()
    root = d.screen().root
    atom = d.intern_atom
    width, height = d.screen().width_in_pixels, d.screen().height_in_pixels
    # The ROI encloses a normal window and its explicit bottom Dock target. The
    # separate input peer and screen edges stay outside this capture.
    wx, wy, ww, wh = 200, 150, 300, 210
    target_x, target_y = width // 2 - 32, height - 50
    roi = (wx - 16, wy - 16, target_x + 96, height - 4)
    rw, rh = roi[2] - roi[0], roi[3] - roi[1]
    log = args.out / "wm.log"
    results = {"accepted": False, "mode": args.mode, "screen": [width, height],
               "roi_xyxy": roi, "dock_icon_xywh": [target_x, target_y, 48, 42],
               "window_xywh": [wx, wy, ww, wh], "cycles": args.cycles,
               "sample_target_ms": SAMPLE_SECONDS * 1000, "transitions": [],
               "checks": {}, "violations": []}
    settings = Path(os.environ["XDG_CONFIG_HOME"]) / "ming/settings.json"
    settings.parent.mkdir(parents=True, exist_ok=True)
    settings.write_text(json.dumps(MODES[args.mode]))
    env = dict(os.environ, MING_WM_FRAME_STATS="1", MING_WM_LOW_MEMORY="1" if args.mode == "low-memory" else "0")
    with log.open("wb") as output:
        wm = subprocess.Popen([str(args.wm)], env=env, stdout=output, stderr=subprocess.STDOUT)

    def prop(w, name):
        value = w.get_full_property(atom(name), X.AnyPropertyType)
        return list(value.value) if value else []

    def wait(reason, predicate, limit=3):
        end = time.monotonic() + limit
        while time.monotonic() < end and wm.poll() is None:
            if predicate():
                return
            time.sleep(.005)
        raise AssertionError(reason)

    def request(w, name, *data):
        event = protocol.event.ClientMessage(window=w, client_type=atom(name),
                                             data=(32, list(data) + [0] * (5 - len(data))))
        root.send_event(event, event_mask=X.SubstructureRedirectMask | X.SubstructureNotifyMask)
        d.flush()

    def active(w):
        return prop(root, "_NET_ACTIVE_WINDOW") == [w.id] and getattr(d.get_input_focus().focus, "id", None) == w.id

    def viewable(w):
        return w.get_attributes().map_state == X.IsViewable

    def raw_pixel(x, y):
        return int.from_bytes(root.get_image(x, y, 1, 1, X.ZPixmap, 0xffffff).data[:3], "little")

    def capture():
        data = root.get_image(roi[0], roi[1], rw, rh, X.ZPixmap, 0xffffff).data
        assert len(data) == rw * rh * 4, "unexpected Xvfb depth/pixel layout"
        return Image.frombytes("RGB", (rw, rh), data, "raw", "BGRX")

    def small(image):
        return image.resize((rw // 2, rh // 2), Image.Resampling.NEAREST)

    def samples():
        return {"wm": proc_sample(wm.pid), "xvfb": proc_sample(server_pid)}

    def make_window(x=wx, y=wy, color=COLOR, w=ww, h=wh):
        client = root.create_window(x, y, w, h, 0, X.CopyFromParent,
                                    background_pixel=color, event_mask=X.KeyPressMask | X.StructureNotifyMask)
        client.set_wm_class("motion-synthetic", "motion-synthetic")
        client.set_wm_name("Motion QA synthetic client")
        client.set_wm_protocols([atom("WM_DELETE_WINDOW")])
        client.change_property(atom("_GTK_FRAME_EXTENTS"), atom("CARDINAL"), 32, [0] * 4)
        client.change_property(atom("_NET_WM_WINDOW_TYPE"), atom("ATOM"), 32, [atom("_NET_WM_WINDOW_TYPE_NORMAL")])
        client.change_property(atom("_NET_WM_ICON_GEOMETRY"), atom("CARDINAL"), 32, [target_x, target_y, 48, 42])
        client.clear_area()
        d.sync()
        return client

    def managed(client):
        return client.id in prop(root, "_NET_CLIENT_LIST")

    def visible_color():
        return all(raw_pixel(x, y) == COLOR for x, y in
                   [(wx + 10, wy + 10), (wx + ww // 2, wy + wh // 2), (wx + ww - 10, wy + wh - 10)])

    def unchanged(image):
        return ImageChops.difference(capture(), image).getbbox() is None

    def take_input(client):
        start = time.monotonic()
        xtest.fake_input(d, X.KeyPress, d.keysym_to_keycode(XK.string_to_keysym("z")))
        xtest.fake_input(d, X.KeyRelease, d.keysym_to_keycode(XK.string_to_keysym("z")))
        d.flush()
        return wait_event(client, lambda e: e.type == X.KeyPress, start)

    def wait_event(client, predicate, start):
        def receive():
            while d.pending_events():
                event = d.next_event()
                if getattr(getattr(event, "window", None), "id", None) == client.id and predicate(event):
                    return True
            return False
        wait("event did not reach client", receive)
        return round((time.monotonic() - start) * 1000, 3)

    def clip_frames(name, images):
        folder = args.out / f"clip-{name}"
        folder.mkdir()
        # Encoded after sampling. Individual unaltered crop frames and exact
        # monotonic timestamps are authoritative; the MP4 is only a preview.
        for index, (_, image) in enumerate(images):
            image.save(folder / f"{index:04d}.png")
        (folder / "timestamps-ms.json").write_text(json.dumps([round(t, 3) for t, _ in images]))
        ffmpeg = shutil.which("ffmpeg")
        if ffmpeg:
            playlist = folder / "timeline.ffconcat"
            lines = ["ffconcat version 1.0"]
            for index, (stamp, _) in enumerate(images):
                duration = ((images[index + 1][0] - stamp) / 1000 if index + 1 < len(images) else .1)
                lines.extend([f"file '{index:04d}.png'", f"duration {max(.001, duration):.5f}"])
            lines.append(f"file '{len(images)-1:04d}.png'")
            playlist.write_text("\n".join(lines) + "\n")
            subprocess.run([ffmpeg, "-loglevel", "error", "-f", "concat", "-safe", "1", "-i", str(playlist),
                            "-vf", "pad=ceil(iw/2)*2:ceil(ih/2)*2", "-r", "60", "-pix_fmt", "yuv420p",
                            "-c:v", "libx264", "-threads", "1", str(args.out / f"clip-{name}.mp4")],
                           check=True, timeout=20)

    def measure(name, action, finish_check, cycle, focus_client, activate_on_map=False):
        start_img = capture()
        log_offset = log.stat().st_size
        process_before = samples()
        process_peaks = {name: value["rss_kib"] for name, value in process_before.items()}
        images = []
        started = time.monotonic()
        action()
        d.flush()
        next_sample = started
        focused_ms, key_ms = None, None
        activated = False
        while time.monotonic() - started < WINDOW_SECONDS:
            if focused_ms is None:
                if activate_on_map and not activated and managed(focus_client):
                    request(focus_client, "_NET_ACTIVE_WINDOW", 2)
                    activated = True
                if active(focus_client):
                    focused_ms = (time.monotonic() - started) * 1000
                    xtest.fake_input(d, X.KeyPress, d.keysym_to_keycode(XK.string_to_keysym("z")))
                    xtest.fake_input(d, X.KeyRelease, d.keysym_to_keycode(XK.string_to_keysym("z")))
                    d.flush()
            if focused_ms is not None and key_ms is None:
                while d.pending_events():
                    event = d.next_event()
                    if (event.type == X.KeyPress and getattr(event.window, "id", None) == focus_client.id):
                        key_ms = (time.monotonic() - started) * 1000
                        break
            # Timestamp *after* completion of GetImage. No invented frame rate.
            img = capture()
            stamp = (time.monotonic() - started) * 1000
            images.append((stamp, img))
            for proc, value in samples().items():
                process_peaks[proc] = max(process_peaks[proc], value["rss_kib"])
            next_sample += SAMPLE_SECONDS
            time.sleep(max(0, next_sample - time.monotonic()))
        process_after = samples()
        wait(f"{name} final window state", finish_check)
        final_img = capture()
        small_start, small_finish = small(start_img), small(final_img)
        assert small_start.tobytes() != small_finish.tobytes(), (name, "no endpoint difference")
        threshold = max(16, ww * wh // 4 // 100)
        rows = []
        intermediate = set()
        for stamp, img in images:
            reduced = small(img)
            stats = pixel_stats(reduced, small_start, small_finish)
            significant = stats["start_pixels"] >= threshold and stats["finish_pixels"] >= threshold
            if significant:
                intermediate.add(hashlib.sha256(reduced.tobytes()).hexdigest())
            rows.append(dict(stats, elapsed_ms=round(stamp, 3), significant_intermediate=significant))
        unsettled = [r["elapsed_ms"] for r in rows if r["finish_pixels"]]
        settled = next((r["elapsed_ms"] for r in rows if r["elapsed_ms"] > max(unsettled, default=0)), None)
        change = next((r["elapsed_ms"] for r in rows if r["start_pixels"] >= threshold), None)
        log_segment = log.read_bytes()[log_offset:]
        frame_pixels = [int(row[1]) for row in FRAME.findall(log_segment)]
        # The first and last structural rebuilds may cover the screen. The
        # middle frames are the animation's damage budget.
        inner_frame_pixels = frame_pixels[1:-1]
        transitions = re.findall(rb"\[ming-wm\] transition[^\r\n]*", log_segment)
        empty = small_finish if name in ("minimize", "close") else small_start
        moved_toward_dock = False
        for (_, img), row in zip(images, rows):
            if not row["significant_intermediate"]:
                continue
            bounds = pixel_stats(small(img), empty, empty)["start_difference_bbox"]
            if bounds and roi[1] + bounds[3] * 2 > wy + wh + 16:
                moved_toward_dock = True
        record = {"kind": name, "cycle": cycle, "first_change_ms": change, "settled_ms": settled,
                  "significant_intermediate_frames": len(intermediate), "toward_dock_pixels": moved_toward_dock,
                  "sample_count": len(images), "samples": rows, "submitted_frame_pixels": frame_pixels,
                  "focus_ms": focused_ms, "key_from_action_ms": key_ms,
                  "middle_submitted_frame_pixels_max": max(inner_frame_pixels, default=None),
                  "wm_transition_trace": [x.decode(errors="replace") for x in transitions],
                  "process_metrics": {proc: {"cpu_delta_ms": process_after[proc]["cpu_ms"] - value["cpu_ms"],
                                              "start_rss_kib": value["rss_kib"],
                                              "end_rss_kib": process_after[proc]["rss_kib"],
                                              "peak_sampled_rss_kib": process_peaks[proc]}
                                      for proc, value in process_before.items()}}
        results["transitions"].append(record)
        if cycle == 0:
            clip_frames(name, [(0.0, start_img)] + images + [(max(images[-1][0], WINDOW_SECONDS * 1000) + 20, final_img)])
        if focused_ms is None or key_ms is None or key_ms > 100:
            results["violations"].append(f"{name}/{cycle}: keyboard did not reach focused client within 100ms, got {key_ms}")
        if settled is None or settled > 350:
            results["violations"].append(f"{name}/{cycle}: did not reach stable final pixels within 350ms")
        if args.mode == "enabled" and len(intermediate) < 2:
            results["violations"].append(f"{name}/{cycle}: fewer than two distinct intermediate crops")
        if args.mode == "enabled" and name in ("minimize", "restore") and not moved_toward_dock:
            results["violations"].append(f"{name}/{cycle}: no measured motion below original window toward Dock")
        if args.mode in ("disabled", "low-memory", "care", "lightweight", "direct") and len(intermediate) > 1:
            results["violations"].append(f"{name}/{cycle}: visible intermediate motion in reduced path")
        if args.mode == "enabled" and inner_frame_pixels and max(inner_frame_pixels) >= width * height:
            results["violations"].append(f"{name}/{cycle}: full-screen interior damage")
        print(args.mode, cycle, name, "intermediate", len(intermediate), "settled", settled, flush=True)
        return final_img

    try:
        wait("WM startup", lambda: bool(prop(root, "_NET_WORKAREA")))
        panel = root.create_window(target_x - 96, height - 60, 240, 56, 0, X.CopyFromParent,
                                   override_redirect=True, background_pixel=0x345649)
        panel.change_property(atom("_NET_WM_WINDOW_TYPE"), atom("ATOM"), 32, [atom("_NET_WM_WINDOW_TYPE_DOCK")])
        panel.map()
        d.flush()
        peer = make_window(width - 260, 40, PEER_COLOR, 200, 110)
        peer.map()
        d.flush()
        wait("input peer", lambda: managed(peer) and viewable(peer))
        request(peer, "_NET_ACTIVE_WINDOW", 2)
        wait("peer focused", lambda: active(peer))
        time.sleep(.4)
        assert raw_pixel(width - 200, 90) == PEER_COLOR
        empty = capture()
        for cycle in range(args.cycles):
            client = make_window()
            visible = measure("open", client.map, lambda: managed(client) and viewable(client) and visible_color(), cycle, client, activate_on_map=True)
            request(client, "_NET_ACTIVE_WINDOW", 2)
            wait("client focused", lambda: active(client))
            assert take_input(client) < 350
            measure("minimize", lambda: request(client, "WM_CHANGE_STATE", 3),
                    lambda: managed(client) and not viewable(client) and unchanged(empty), cycle, peer)
            wait("fallback focus", lambda: active(peer))
            assert take_input(peer) < 350
            measure("restore", lambda: request(client, "_NET_ACTIVE_WINDOW", 2),
                    lambda: viewable(client) and active(client) and unchanged(visible), cycle, client)
            # The application receives close, but decides not to destroy yet.
            start = time.monotonic()
            request(client, "_NET_CLOSE_WINDOW", 0, 2)
            latency = wait_event(client, lambda e: e.type == X.ClientMessage and e.client_type == atom("WM_PROTOCOLS")
                                 and e.data[1][0] == atom("WM_DELETE_WINDOW"), start)
            time.sleep(.22)
            assert active(client) and viewable(client) and unchanged(visible), "close request hid an unclosed client"
            assert take_input(client) < 350
            start = time.monotonic()
            request(client, "_NET_CLOSE_WINDOW", 0, 2)
            wait_event(client, lambda e: e.type == X.ClientMessage and e.client_type == atom("WM_PROTOCOLS")
                       and e.data[1][0] == atom("WM_DELETE_WINDOW"), start)
            result = measure("close", client.destroy, lambda: not managed(client) and unchanged(empty), cycle, peer)
            assert ImageChops.difference(result, empty).getbbox() is None
            results["checks"]["close_request_cancel_then_destroy"] = True
            results["checks"].setdefault("close_protocol_delivery_ms", []).append(latency)
            wait("close fallback focus", lambda: active(peer))
        # Exercise repeated interruption instead of relying solely on separated animations.
        client = make_window()
        client.map()
        d.flush()
        wait("rapid new client", lambda: managed(client))
        for _ in range(10):
            request(client, "_NET_ACTIVE_WINDOW", 2)
            time.sleep(.02)
            request(client, "WM_CHANGE_STATE", 3)
            time.sleep(.025)
        request(client, "_NET_ACTIVE_WINDOW", 2)
        wait("rapid restore", lambda: active(client) and viewable(client) and visible_color())
        time.sleep(.25)
        assert take_input(client) < 350
        results["checks"]["rapid_minimize_restore_cycles"] = 10
        panel.unmap()
        d.flush()
        fs = atom("_NET_WM_STATE_FULLSCREEN")
        request(client, "_NET_WM_STATE", 1, fs)
        wait("fullscreen real pixels", lambda: fs in prop(client, "_NET_WM_STATE") and
             all(raw_pixel(x, y) == COLOR for x, y in [(1, 1), (width - 2, height - 2), (width // 2, height // 2)]))
        assert take_input(client) < 350
        request(client, "_NET_WM_STATE", 0, fs)
        wait("leave fullscreen", lambda: fs not in prop(client, "_NET_WM_STATE") and visible_color())
        panel.map()
        d.flush()
        wait("restore Dock pixels", lambda: raw_pixel(target_x, height - 32) == 0x345649)
        results["checks"]["fullscreen_enter_exit_input"] = True
        # Destroy during a pending minimize; create another XID immediately.
        request(client, "WM_CHANGE_STATE", 3)
        time.sleep(.025)
        old_id = client.id
        # python-xlib immediately recycles client resource IDs. Check the
        # lifecycle via its ordered server notifications, even if the XIDs
        # are identical. Never require an ID to be both absent and present.
        client.destroy()
        replacement = make_window()
        replacement.map()
        d.flush()
        events = []
        def replaced():
            while d.pending_events():
                event = d.next_event()
                xid = getattr(getattr(event, "window", None), "id", None)
                if event.type == X.DestroyNotify and xid == old_id:
                    events.append("destroyed")
                if event.type == X.MapNotify and xid == replacement.id and "destroyed" in events:
                    events.append("mapped")
            ids = prop(root, "_NET_CLIENT_LIST")
            return (events[-2:] == ["destroyed", "mapped"] and ids.count(replacement.id) == 1
                    and (old_id == replacement.id or old_id not in ids))
        wait("replacement after interrupted destroy", replaced)
        request(replacement, "_NET_ACTIVE_WINDOW", 2)
        wait("replacement live pixels", lambda: active(replacement) and visible_color())
        time.sleep(.3)
        assert take_input(replacement) < 350
        replacement.destroy()
        d.flush()
        wait("destroy cleanup", lambda: not managed(replacement) and unchanged(empty))
        time.sleep(.2)
        assert unchanged(empty)
        results["checks"]["destroy_reopen_no_ghost"] = {"old_xid": old_id, "new_xid": replacement.id, "sequence": events[-2:]}
        idle_start = len(FRAME.findall(log.read_bytes()))
        time.sleep(.25)
        assert len(FRAME.findall(log.read_bytes())) == idle_start, "continuous redraw while idle"
        results["checks"]["idle_redraw_stopped"] = True
        results["accepted"] = not results["violations"]
        if not results["accepted"]:
            raise AssertionError(results["violations"])
    except BaseException as exc:
        results["error"] = repr(exc)
        raise
    finally:
        results["summary"] = {kind: {field: summary([r for r in results["transitions"] if r["kind"] == kind], field)
                                      for field in ("settled_ms", "first_change_ms", "focus_ms", "key_from_action_ms", "significant_intermediate_frames")}
                              for kind in ("open", "minimize", "restore", "close")}
        (args.out / "report.json").write_text(json.dumps(results, indent=2) + "\n")
        wm.terminate()
        try:
            wm.wait(timeout=5)
        except subprocess.TimeoutExpired:
            wm.kill()
            wm.wait(timeout=5)
        d.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--wm", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--mode", choices=MODES, default="enabled")
    parser.add_argument("--cycles", type=int, default=12)
    parser.add_argument("--screen", choices=("1280x800", "1366x768", "1440x900"), default="1280x800")
    parser.add_argument("--internal", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    args.wm, args.out = args.wm.resolve(), args.out.resolve()
    if not 1 <= args.cycles <= 30:
        parser.error("--cycles must be between 1 and 30")
    if args.internal:
        exercise(args)
        return
    if sys.platform != "linux":
        parser.error("Linux + Xvfb is required; no real desktop can be used")
    args.out.mkdir(parents=True, exist_ok=False)
    with tempfile.TemporaryDirectory(prefix="ming-motion-") as home:
        env = dict(os.environ, HOME=home, XDG_CONFIG_HOME=home + "/.config", XDG_RUNTIME_DIR=home,
                   XDG_DATA_HOME=home + "/.local/share", XDG_CACHE_HOME=home + "/.cache")
        for key in ("DISPLAY", "XAUTHORITY", "WAYLAND_DISPLAY", "DBUS_SESSION_BUS_ADDRESS"):
            env.pop(key, None)
        subprocess.run(["xvfb-run", "-a", "-s", f"-screen 0 {args.screen}x24 -nolisten tcp", sys.executable, "-B",
                        str(Path(__file__).resolve()), *sys.argv[1:], "--internal"],
                       env=env, check=True, timeout=min(240, 60 + args.cycles * 4))


if __name__ == "__main__":
    main()
