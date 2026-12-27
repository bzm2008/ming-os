#!/usr/bin/env python3
"""Verify the installed session, desktop launcher and Ruoheng start page.

Run as the disposable non-root Debian desktop CI account, after stage-desktop27
and installation of Firefox ESR, the bundled policy, homepage and desktop entry:
MING_DISPOSABLE_X11=1 MING_UI_EVIDENCE_DIR=/tmp/evidence python3 -B desktop/wm/tests/session-fullscreen27.py
"""
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import threading
import time

SIZE = (1280, 800)
BARS = {"Ming 开始", "Ming dock", "Ming 状态"}


def installer_preview():
    """Load only the GTK view, with no Live launcher or privileged dispatch."""
    import runpy
    if (os.getuid() == 0 or os.getuid() != os.geteuid() or not sys.flags.isolated
            or os.getenv("MING_DISPOSABLE_X11") != "1" or not Path("/.dockerenv").is_file()
            or Path("/usr/local/sbin/ming-live-install").exists() or Path("/usr/bin/calamares").exists()):
        raise RuntimeError("expected a disposable non-root view-only session")
    import gi
    gi.require_version("Gtk", "4.0")
    gi.require_version("Adw", "1")
    from gi.repository import Adw, GLib
    GLib.set_prgname("ming-install")
    view = runpy.run_path(str(Path(__file__).resolve().parents[3] / "assets/ming_install27.py"))
    app = Adw.Application(application_id="os.ming.Installer")
    app.connect("activate", view["activate"])
    raise SystemExit(app.run(["ming-install"]))


def placement_events(stream, events):
    """Discard all session output except scoped geometry decisions."""
    pattern = re.compile(
        rb"\[ming-wm\] placement (\d{1,10}) "
        rb"(map|skip|type|class|gtk-id|hints|size-hints|transient|state|strut|partial|area|size|"
        rb"center|maximize|request|move|actual) (-?\d{1,6}) (-?\d{1,6}) (\d{1,6}) (\d{1,6}) (\d{1,10})\n")
    for line in stream:
        match = pattern.fullmatch(line)
        if match and len(events) < 1024:
            xid, event, *values = match.groups()
            events.append((int(xid), event.decode('ascii'), *map(int, values)))


def exercise():
    from PIL import Image, ImageChops, ImageStat
    from Xlib import X, display, error

    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "shell"))
    from ming_shell import x11, window_preview

    evidence = Path(os.environ["MING_UI_EVIDENCE_DIR"]) / "session-fullscreen"
    evidence.mkdir(exist_ok=True, parents=True)
    d = display.Display()
    root = d.screen().root
    atom = d.intern_atom
    fullscreen = atom("_NET_WM_STATE_FULLSCREEN")
    maximized = {atom("_NET_WM_STATE_MAXIMIZED_" + axis) for axis in ("HORZ", "VERT")}
    lib = x11._load_xlib()
    preview = window_preview.WindowPreview(lib, lib.XOpenDisplay(None))
    results = {}
    browser = None
    helper = None

    def prop(w, name):
        p = w.get_full_property(atom(name), X.AnyPropertyType)
        return list(p.value) if p else []

    def title(w):
        return bytes(prop(w, "_NET_WM_NAME")).decode("utf-8", "replace")

    def rect(w):
        g = w.get_geometry()
        p = root.translate_coords(w, 0, 0)
        return p.x, p.y, g.width, g.height

    def describe(w):
        g = w.get_geometry()
        a = w.get_attributes()
        return dict(xid=w.id, parent=w.query_tree().parent.id, rect=rect(w), offset=[g.x, g.y],
                    depth=g.depth, visual=a.visual, mapped=a.map_state, override=bool(a.override_redirect),
                    wm_class=w.get_wm_class(), type=[d.get_atom_name(t) for t in prop(w, "_NET_WM_WINDOW_TYPE")],
                    state=[d.get_atom_name(t) for t in prop(w, "_NET_WM_STATE")],
                    extents=prop(w, "_NET_FRAME_EXTENTS"))

    def placement_hints(w, area):
        # Only numeric geometry and named protocol flags. Do not store titles,
        # arbitrary property strings, icon data or command lines.
        normal = prop(w, "WM_NORMAL_HINTS")
        hints = prop(w, "WM_HINTS")
        flags = hints[0] if hints else 0
        position = normal[0] if normal else 0
        x, y, width, height = rect(w)
        left, top, available_w, available_h = area
        center = [left + (available_w - width) // 2, top + (available_h - height) // 2]
        return dict(
            csd=w.query_tree().parent.id == root.id and prop(w, "_NET_FRAME_EXTENTS") == [0] * 4,
            border=w.get_geometry().border_width,
            normal_type=prop(w, "_NET_WM_WINDOW_TYPE") == [atom("_NET_WM_WINDOW_TYPE_NORMAL")],
            user_position=bool(position & 1), program_position=bool(position & 4),
            wm_hint_flags=flags,
            accepts_input=bool(hints[1]) if flags & 1 and len(hints) >= 2 else None,
            initial_state=hints[2] if flags & 2 and len(hints) >= 3 else None,
            take_focus=atom("WM_TAKE_FOCUS") in prop(w, "WM_PROTOCOLS"),
            gtk_id_present=bool(prop(w, "_GTK_APPLICATION_ID")),
            transient=bool(prop(w, "WM_TRANSIENT_FOR")),
            reserves_space=bool(prop(w, "_NET_WM_STRUT") or prop(w, "_NET_WM_STRUT_PARTIAL")),
            fits=width <= available_w and height <= available_h,
            center=center, centered=[x, y] == center,
        )

    def visible():
        for w in root.query_tree().children:
            try:
                if w.get_attributes().map_state == X.IsViewable:
                    yield w
            except error.BadWindow:
                continue

    def surfaces():
        names = set()
        for w in visible():
            try:
                names.add(title(w))
            except error.BadWindow:
                pass
        return names

    def find_browser():
        for xid in prop(root, "_NET_CLIENT_LIST"):
            try:
                w = d.create_resource_object("window", xid)
                wm_class = w.get_wm_class() or ()
                if (len(wm_class) == 2 and wm_class[1].casefold() == "ming-browser" and
                        "若蘅" in title(w) and "起始页" in title(w)):
                    return w
            except error.BadWindow:
                continue

    def browser_focused():
        if prop(root, "_NET_ACTIVE_WINDOW") != [browser.id]:
            return False
        target = d.get_input_focus().focus
        while hasattr(target, "id") and target.id != root.id:
            if target.id == browser.id:
                return True
            target = target.query_tree().parent
        return False

    def screen():
        raw = root.get_image(0, 0, *SIZE, X.ZPixmap, 0xffffffff)
        return Image.frombytes("RGB", SIZE, raw.data, "raw", "BGRX")

    def painted(im):
        # Same formerly uncovered wallpaper/Dock regions as vm27/interaction_gui.
        return im.size == SIZE and all(min(ImageStat.Stat(im.crop(box)).mean) > 205 for box in (
            (5, 744, 29, 795), (1241, 744, 1265, 795), (380, 784, 900, 799)))

    def installer_painted(im, window):
        # MapNotify may precede the first composited frame. Check both the
        # white policy panel and text on its left rail on the actual root.
        x, y, width, height = rect(window)
        body = im.crop((x + width * 3 // 10, y + 30, x + width - 60, y + height - 76))
        rail = im.crop((x + 16, y + 16, x + width // 4, y + height // 2)).convert("L")
        return (min(ImageStat.Stat(body).mean) > 233 and
                sum(body.convert("L").histogram()[:118]) > 2400 and
                sum(rail.histogram()[:118]) > 800)

    def snapshot(name):
        image = screen()
        image.save(evidence / f"{name}.png")
        focus = d.get_input_focus().focus
        row = results[name] = dict(active=prop(root, "_NET_ACTIVE_WINDOW"),
                                   focus=getattr(focus, "id", focus),
                                   stacking=prop(root, "_NET_CLIENT_LIST_STACKING"),
                                   workarea=prop(root, "_NET_WORKAREA")[:4],
                                   bars=sorted(surfaces() & BARS), painted=painted(image),
                                   visible_bottom_to_top=[])
        for w in visible():
            try:
                row["visible_bottom_to_top"].append(describe(w))
            except (error.BadWindow, error.BadDrawable):
                pass
        if browser:
            row["browser"] = describe(browser)
            row["normal_hints"] = prop(browser, "WM_NORMAL_HINTS")
            row["transient_for"] = prop(browser, "WM_TRANSIENT_FOR")
            if name in ("windowed", "restored"):
                row["placement"] = placement_hints(browser, row["workarea"])
                row["placement_events"] = [event[1:] for event in events if event[0] == browser.id][:64]
            parent = browser.query_tree().parent
            top = browser if parent.id == root.id else parent
            row["top"] = describe(top)
            if top.get_attributes().map_state == X.IsViewable:
                capture = preview.read(top.id, SIZE)
                if capture:
                    width, height, pixels = capture
                    frame = Image.frombytes("RGB", (width, height), pixels)
                    frame.save(evidence / f"{name}-pixmap.png")
                    row["pixmap_painted"] = painted(frame)
                    if frame.size == image.size:
                        delta = ImageChops.difference(image, frame).crop((50, 140, 1230, 660))
                        row["content_difference"] = round(sum(ImageStat.Stat(delta).mean) / 3, 3)
        if helper:
            row["helper"] = describe(helper)
        (evidence / "observations.json").write_text(json.dumps(results, indent=2, ensure_ascii=False))
        print(name, {k: v for k, v in row.items() if k != "visible_bottom_to_top"}, flush=True)
        return image

    def wait(name, condition, timeout=10):
        until = time.monotonic() + timeout
        while session.poll() is None and time.monotonic() < until:
            if condition():
                return
            time.sleep(.2)
        snapshot(name + "-timeout")
        raise AssertionError(f"{name}, session={session.poll()}")

    def xdo(*args):
        subprocess.run(["xdotool", *args], check=True, timeout=4)

    def full():
        return (prop(root, "_NET_ACTIVE_WINDOW") == [browser.id] and
                fullscreen in prop(browser, "_NET_WM_STATE") and rect(browser) == (0, 0, *SIZE)
                and not BARS.intersection(surfaces()) and painted(screen()))

    helper_mode = os.environ.get("MING_TEST_UNMAPPED_HELPER")
    if helper_mode == "startup":
        # A pre-session X client owns a helper that has never been mapped.
        helper = root.create_window(0, 0, 1, 1, 0, X.CopyFromParent)
        helper.set_wm_class("ming-test-helper", "MingTestHelper")
        d.sync()
    events = []
    session = subprocess.Popen(["ming-session"], stdout=subprocess.PIPE,
                               env=dict(os.environ, MING_WM_FRAME_STATS="1"))
    threading.Thread(target=placement_events, args=(session.stdout, events), daemon=True).start()
    try:
        runtime = Path(os.environ["XDG_RUNTIME_DIR"]) / "ming"
        wait("desktop", lambda: (runtime / "session.sock").is_socket()
             and (runtime / "shell.sock").is_socket() and BARS | {"Ming 桌面"} <= surfaces(), 50)
        time.sleep(2)
        snapshot("desktop")
        if helper_mode == "clean":
            process = subprocess.Popen([
                sys.executable, "-IB", "-c",
                "import runpy,sys; runpy.run_path(sys.argv[1])['installer_preview']()", __file__])
            try:
                wait("installer-view", lambda: any(title(w) == "安装 Ming OS 27.0.0 · 青岚流光" for w in visible()))
                installer = next(w for w in visible() if title(w) == "安装 Ming OS 27.0.0 · 青岚流光")
                wait("installer-focus", lambda: prop(root, "_NET_ACTIVE_WINDOW") == [installer.id])
                wait("installer-pixels", lambda: installer_painted(screen(), installer), 20)
                time.sleep(.3)  # include the view's own first-map XMoveWindow request
                image = snapshot("installer")
                row = results["installer"]
                hints = placement_hints(installer, row["workarea"])
                row["installer_placement"] = dict(
                    hints=hints, rect=rect(installer),
                    content_painted=installer_painted(image, installer),
                    gtk_id_exact=bytes(prop(installer, "_GTK_APPLICATION_ID")) == b"os.ming.Installer",
                    events=[event[1:] for event in events if event[0] == installer.id][:32])
                (evidence / "observations.json").write_text(json.dumps(results, indent=2, ensure_ascii=False))
                assert row["installer_placement"]["gtk_id_exact"] and hints["normal_type"] and hints["csd"]
                assert row["installer_placement"]["content_painted"]
                assert hints["fits"] and hints["centered"] and BARS <= surfaces(), row["installer_placement"]
            finally:
                if process.poll() is None:
                    process.terminate()
                process.wait(timeout=5)
            wait("installer-closed", lambda: installer.id not in prop(root, "_NET_CLIENT_LIST"))
        if helper_mode == "1":
            # A background application hides a window without destroying the XID.
            helper = root.create_window(200, 180, 230, 120, 0, X.CopyFromParent,
                                        background_pixel=0x223344)
            helper.set_wm_class("ming-test-helper", "MingTestHelper")
            helper.change_property(atom("_GTK_FRAME_EXTENTS"), atom("CARDINAL"), 32, [0]*4)
            helper.map()
            d.flush()
            wait("helper active", lambda: prop(root, "_NET_ACTIVE_WINDOW") == [helper.id])
            helper.unmap()
            d.flush()
            time.sleep(.5)
            assert helper.get_attributes().map_state == X.IsUnmapped
            snapshot("unmapped-helper")
        xdo("mousemove", "74", "170", "click", "1")
        xdo("mousemove", "211", "747")
        wait("ruoheng", find_browser, 55)
        time.sleep(2)
        browser = find_browser()
        assert browser
        normal = rect(browser)
        snapshot("windowed")
        initial = results["windowed"]
        assert initial["placement"]["csd"] and initial["browser"]["rect"] == normal
        area = tuple(initial["workarea"])
        assert normal == area and area[1] + area[3] < SIZE[1] and BARS <= surfaces()
        assert maximized <= set(prop(browser, "_NET_WM_STATE"))
        # Use the actual client's pre-map size and the session's current strut,
        # never hardcode a browser size, taskbar height or scale factor.
        mapped = next(e for e in initial["placement_events"] if e[0] == "map")
        width, height = mapped[3:5]
        centered = (area[0] + (area[2] - width) // 2, area[1] + (area[3] - height) // 2, width, height)
        xdo("key", "Alt_L+F10")
        wait("centered", lambda: not maximized.intersection(prop(browser, "_NET_WM_STATE"))
             and rect(browser) == centered and browser_focused() and BARS <= surfaces())
        snapshot("centered")
        xdo("key", "Alt_L+F10")
        wait("maximized", lambda: maximized <= set(prop(browser, "_NET_WM_STATE"))
             and rect(browser) == area and browser_focused() and BARS <= surfaces())
        focused_before_f11 = browser_focused()
        assert normal != (0, 0, *SIZE)
        xdo("key", "F11")
        time.sleep(1.5)
        snapshot("after-f11")
        assert focused_before_f11, "Firefox did not receive focus after desktop launch"
        assert not helper or fullscreen not in prop(helper, "_NET_WM_STATE")
        if helper_mode == "startup":
            assert helper.id not in prop(root, "_NET_CLIENT_LIST")
        wait("fullscreen", full)
        before = snapshot("fullscreen")
        assert results["fullscreen"].get("pixmap_painted")
        xdo("key", "Super_L+h")
        wait("overlay", lambda: BARS <= surfaces())
        time.sleep(1.1)
        overlay = snapshot("overlay")
        assert BARS <= surfaces() and rect(browser) == (0, 0, *SIZE)
        xdo("key", "Escape")
        wait("dismiss", full)
        hidden = snapshot("dismissed")
        for im in (overlay, hidden):
            delta = ImageChops.difference(before, im).crop((52, 140, 1228, 660))
            assert sum(ImageStat.Stat(delta).mean) / 3 < 1.5
        xdo("key", "F11")
        wait("restore", lambda: BARS <= surfaces() and fullscreen not in prop(browser, "_NET_WM_STATE")
             and rect(browser) == normal and not painted(screen()))
        snapshot("restored")
        restored = results["restored"]
        assert restored["placement"]["csd"]
        assert restored["browser"]["rect"] == initial["browser"]["rect"]
        assert restored["top"]["rect"] == initial["top"]["rect"]
        assert maximized <= set(prop(browser, "_NET_WM_STATE"))
        xdo("key", "Alt_L+F10")
        wait("centered-again", lambda: not maximized.intersection(prop(browser, "_NET_WM_STATE"))
             and rect(browser) == centered and browser_focused())
        xdo("key", "Alt_L+F10")
        wait("maximized-again", lambda: maximized <= set(prop(browser, "_NET_WM_STATE"))
             and rect(browser) == area and BARS <= surfaces())
        if helper_mode == "1":
            # A background remap without any user interaction must not take
            # the foreground application away from the user.
            helper.change_property(atom("_NET_WM_USER_TIME"), atom("CARDINAL"), 32, [0])
            helper.map()
            d.flush()
            wait("background reappeared", lambda: helper.get_attributes().map_state == X.IsViewable)
            assert browser_focused()
            helper.unmap()
            d.flush()
            wait("background hidden", lambda: helper.get_attributes().map_state == X.IsUnmapped)
            assert browser_focused()
        xdo("key", "Super_L+comma")
        wait("minimize", lambda: atom("_NET_WM_STATE_HIDDEN") in prop(browser, "_NET_WM_STATE")
             and browser.get_attributes().map_state != X.IsViewable)
        snapshot("minimized")
        if helper_mode == "clean":
            # Launch the installed GTK entry through the shell. Validate
            # placement independently of any fixed widget size or Dock inset.
            xdo("key", "Super_L+space")
            wait("search-open", lambda: any(title(w) == "智能搜索" for w in visible()))
            search = next(w for w in visible() if title(w) == "智能搜索")
            wait("search-focus", lambda: prop(root, "_NET_ACTIVE_WINDOW") == [search.id])
            time.sleep(.3)
            area = prop(root, "_NET_WORKAREA")[:4]
            hints = placement_hints(search, area)
            snapshot("search")
            row = results["search"]
            row["search_placement"] = dict(
                hints=hints, rect=rect(search), gtk_id_exact=bytes(prop(search, "_GTK_APPLICATION_ID")) == b"os.ming.Search",
                events=[event[1:] for event in events if event[0] == search.id][:32])
            (evidence / "observations.json").write_text(json.dumps(results, indent=2, ensure_ascii=False))
            assert hints["csd"] and hints["normal_type"] and hints["fits"] and hints["centered"], row["search_placement"]
            xdo("key", "Escape")
            wait("search-closed", lambda: search.id not in prop(root, "_NET_CLIENT_LIST"))
        print("session-fullscreen27 OK", normal, flush=True)
    finally:
        if session.poll() is None:
            session.terminate()
            session.wait(timeout=30)
        lib.XCloseDisplay(preview.display)
        d.close()


if __name__ == "__main__":
    if os.getuid() == 0 or os.environ.get("MING_DISPOSABLE_X11") != "1":
        sys.exit("Requires the disposable non-root Debian X11 environment")
    with tempfile.TemporaryDirectory(prefix="ming-session-f11-") as home:
        env = dict(os.environ, HOME=home, XDG_RUNTIME_DIR=home, XDG_CONFIG_HOME=home + "/.config",
                   XDG_DATA_HOME=home + "/.local/share", XDG_CACHE_HOME=home + "/.cache",
                   XDG_STATE_HOME=home + "/.local/state", GDK_BACKEND="x11",
                   MING_SESSION_DISABLE_POWER_SYSCALL="1", GTK_A11Y="none", PYTHONDONTWRITEBYTECODE="1")
        for key in ("DISPLAY", "WAYLAND_DISPLAY", "DBUS_SESSION_BUS_ADDRESS", "MING_SHELL_LAYOUT"):
            env.pop(key, None)
        settings = Path(home) / ".config/ming/settings.json"
        settings.parent.mkdir(parents=True)
        settings.write_text(json.dumps({"oobe": {"completed": True}}))
        subprocess.run(["xvfb-run", "-a", "-s", "-screen 0 1280x800x24", "dbus-run-session", "--",
                        sys.executable, "-B", "-c", "import runpy,sys; runpy.run_path(sys.argv[1])['exercise']()",
                        __file__], env=env, check=True, timeout=210)
