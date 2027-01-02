"""Ordinary desktop user. No instrumentation of the browser or Electron renderer."""
import json
import os
from pathlib import Path
import pwd
import socket
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from time import monotonic, sleep

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ab_guest as app
from contract import HOME, ROOT, USER_REPORT, WIRE
from protocol import MODES, SWITCHES, TEXT, check, colored, fixture, refusal_page
from workspace_guest import session_ready

DATA = dict(stage="entry", passed=False, runs=[])
START_PAGE = "若蘅浏览器 · 起始页"


def ms():
    return round(monotonic()*1000)


def mark(stage):
    DATA["stage"] = stage
    tmp = USER_REPORT.with_suffix(".tmp")
    tmp.write_text(json.dumps(DATA))
    tmp.replace(USER_REPORT)


def signal(value):
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as channel:
        channel.sendto(value.encode("ascii"), WIRE)


def guard(sha):
    from candidate_identity import match
    dmi = Path("/sys/class/dmi/id")
    build = json.loads(Path("/etc/ming-os-build.json").read_bytes())
    check(sys.platform == "linux" and sys.flags.isolated and 1000 <= os.getuid() == os.geteuid() < 60000
          and Path(__file__) == ROOT/"desktop.py" and Path(__file__).stat().st_uid == 0
          and not Path(__file__).stat().st_mode & 0o022 and pwd.getpwuid(os.getuid()).pw_name == "mingtester"
          and Path.home() == HOME and HOME.resolve(strict=True) == HOME and HOME.stat().st_uid == os.getuid()
          and (dmi/"sys_vendor").read_text().strip() == "QEMU"
          and (dmi/"product_name").read_text().strip() == "MingQAApps"
          and socket.if_nameindex() == [(1, "lo")] and not Path("/run/live/medium").exists()
          and Path("/etc/ming-ota-slot").read_text().strip() == "A"
          and match(build, sha) and build["version"] in ("27.0.0", "27.0.1")
          and os.getenv("XDG_CURRENT_DESKTOP") == "Ming"
          and USER_REPORT.parent.resolve() == USER_REPORT.parent and not USER_REPORT.exists()
          and not USER_REPORT.is_symlink())


class Loopback(ThreadingHTTPServer):
    # Short-lived browser connections include speculative opens. Bound
    # abandoned keepalive streams and avoid a tiny kernel pending queue.
    request_queue_size = 32

    def get_request(self):
        connection, endpoint = super().get_request()
        connection.settimeout(3)
        return connection, endpoint


class Page(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        if (self.client_address[0] != "127.0.0.1" or self.headers.get("Host") != self.server.host
                or self.path not in ("/one", "/two")):
            self.send_error(404)
            return
        content = fixture(self.path[1:])
        self.server.hits.append(self.path)
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(content)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.send_header("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'")
        self.end_headers()
        self.wfile.write(content)


def copied(expected):
    # Match only the digits just typed into the synthetic owner's empty
    # composer. No clipboard bytes, titles or arbitrary text enter a report.
    import gi
    gi.require_version("Gdk", "4.0")
    from gi.repository import Gdk, GLib
    clipboard = Gdk.Display.get_default().get_clipboard()
    result = []

    def done(source, task, *_):
        result.append(source.read_text_finish(task) == expected)

    clipboard.read_text_async(None, done)
    ctx = GLib.MainContext.default()
    limit = ms()+1800
    while not result and ms() < limit:
        ctx.iteration(False)
        sleep(.005)
    return result == [True]


class Trial:
    def __init__(self, screen, name, mode):
        self.screen = screen
        self.name = name
        self.mode = mode
        self.row = dict(app=name, mode=mode, started=0, ended=0, actions={}, cpu_ms=0,
                        family_processes=0, changed_pixels=0, cleared_pixels=0)
        DATA["runs"].append(self.row)

    def time(self, action, start):
        self.row["actions"].setdefault(action, []).append(ms()-start)

    def owned(self):
        check(self.screen.active(self.win) and self.proc.is_running() and app.owns(self.name, self.proc.cmdline())
              and self.screen.ids(self.win, "WM_PID") == [self.proc.pid])

    def title(self):
        prop = self.win.get_full_property(self.screen.display.intern_atom("_NET_WM_NAME"), 0)
        return bytes(prop.value).decode(errors="replace") if prop else ""

    def shot(self, name, frame):
        self.owned()
        if self.mode == "first":
            frame.save(USER_REPORT.parent/("speed-"+name+".png"))

    def xdo(self, *args):
        self.owned()
        app.run_command("/usr/bin/xdotool", *args)

    def key(self, *keys):
        from Xlib import X, XK
        from Xlib.ext import xtest
        self.owned()
        display = self.screen.display
        codes = [display.keysym_to_keycode(XK.string_to_keysym(k)) for k in keys]
        check(all(codes))
        start = ms()
        for code in codes:
            xtest.fake_input(display, X.KeyPress, code)
        for code in reversed(codes):
            xtest.fake_input(display, X.KeyRelease, code)
        display.flush()
        return start

    def diagnostic(self):
        try:
            self.owned()
            frame = self.screen.pixels(self.win)
            self.owned()
            frame.save(USER_REPORT.parent/"speed-failure.png")
        except Exception:
            pass

    def launch(self):
        from gi.repository import Gio
        check(not app.resident(self.name))
        entry = Gio.DesktopAppInfo.new(app.desktop(self.name))
        check(entry and entry.get_filename() == "/usr/share/applications/"+app.desktop(self.name))
        previous = self.screen.ids(self.screen.root, "CLIENT_LIST")
        mark("launch")
        start = self.row["started"] = ms()
        check(entry.launch([], None))
        while ms()-start < 35000:
            pair = self.screen.find(self.name, previous)
            if pair:
                self.win, self.proc = pair
                self.time("map", start)
                break
            sleep(.018)
        else:
            raise TimeoutError()
        mark("map")
        if not self.screen.active(self.win):
            app.run_command("/usr/bin/xdotool", "windowactivate", "--sync", str(self.win.id))
        while ms()-start < 45000:
            if self.screen.active(self.win) and app.painted(self.screen.pixels(self.win)):
                self.owned()
                self.time("paint", start)
                mark("paint")
                return
            sleep(.022)
        raise TimeoutError()

    def wait(self, action, started, tag):
        # The first sample alone can catch a transient frame. Time through
        # the second independently read, matching title + client surface.
        matches = 0
        while ms()-started < (47000 if action == "home" else 15000):
            self.owned()
            title = self.title()
            frame = self.screen.pixels(self.win)
            if tag == "home":
                body = frame.crop((0, 140, frame.width, frame.height))
                ok = START_PAGE in title and app.painted(body) and not any(
                    colored(frame, key) for key in ("one", "two", "typed"))
            elif tag == "offline":
                ok = refusal_page(title, frame) and app.painted(frame)
            else:
                ok = ("MingLoop-"+tag) in title and colored(frame, tag)
            matches = matches+1 if ok else 0
            if matches == 2:
                self.time(action, started)
                if action != "switch":
                    self.shot(action, frame)
                return
            sleep(.01)
        raise TimeoutError()

    def address(self, host, route, action, server):
        mark("address")
        self.key("Control_L", "l")
        sleep(.18)
        # Select Latin input temporarily in this disposable focus context.
        self.owned()
        app.run_command("/usr/bin/fcitx5-remote", "-c")
        self.xdo("type", "--clearmodifiers", "--delay", "17", f"http://{host}/{route}")
        sleep(.13)
        mark(action)
        prior = len(server.hits)
        self.wait(action, self.key("Return"), route)
        if route == "offline":
            check(host != server.host and len(server.hits) == prior)
        else:
            check(host == server.host and "/"+route in server.hits[prior:])

    def browse(self, server, closed):
        mark("home")
        self.wait("home", self.row["started"], "home")
        sleep(5.2)
        self.address(server.host, "one", "page", server)
        mark("input")
        start = ms()
        self.xdo("type", "--delay", "18", TEXT)
        self.wait("input", start, "typed")
        mark("tab")
        self.wait("tab", self.key("Control_L", "t"), "home")
        self.address(server.host, "two", "second", server)
        mark("switch")
        for i in range(SWITCHES):
            self.wait("switch", self.key("Control_L", "Tab"), "two" if i%2 else "typed")
            sleep(.22)
        mark("restore")
        self.key("Control_L", "w")
        sleep(.65)
        check("MingLoop-typed" in self.title() and colored(self.screen.pixels(self.win), "typed"))
        self.wait("restore", self.key("Control_L", "Shift_L", "t"), "two")
        self.address(closed, "offline", "offline", server)
        self.address(server.host, "two", "recover", server)
        self.key("Control_L", "w")
        sleep(.7)
        check("MingLoop-typed" in self.title())

    def tea(self):
        mark("tea")
        # In the 1160px desktop layout the textarea is above the 34px
        # bottom toolbar. No Send/Enter or session/account action is issued.
        sleep(.6)
        self.owned()
        w, h = self.screen.pixels(self.win).size
        check(w >= 850 and h >= 460 and "铭荼" in self.title())
        self.xdo("mousemove", "--window", str(self.win.id), str(w//2), str(h-88), "click", "1")
        sleep(.18)
        def region(frame):
            return frame.crop((w//5, h-156, w*3//4, h-48))
        before = region(self.screen.pixels(self.win))
        digits = TEXT+str(MODES.index(self.mode))
        mark("tea-input")
        start = ms()
        self.xdo("type", "--delay", "18", digits)
        while ms()-start < 3500:
            self.owned()
            frame = self.screen.pixels(self.win)
            changed = app.change(before, region(frame))
            if changed >= 60:
                self.row["changed_pixels"] = changed
                self.time("input", start)
                break
            sleep(.015)
        else:
            raise TimeoutError()
        mark("tea-copy")
        self.key("Control_L", "a")
        sleep(.09)
        self.key("Control_L", "c")
        sleep(.12)
        check(copied(digits))
        self.time("ready", self.row["started"])
        self.shot("tea", frame)
        mark("clear")
        self.key("BackSpace")
        sleep(.35)
        cleared = self.screen.pixels(self.win)
        self.row["cleared_pixels"] = app.change(region(frame), region(cleared))
        check(self.row["cleared_pixels"] >= 60)
        self.shot("clear", cleared)
        # Measure the actual window owner's process tree independently of
        # the root census label. Never substitute estimates for unreadable
        # sandbox processes. No PID or command line is exported.
        import psutil
        samples = []
        until = monotonic() + 4.2
        while monotonic() < until:
            self.owned()
            children = [self.proc, *self.proc.children(recursive=True)]
            pss = uss = rss = read = 0
            for proc in children:
                try:
                    if proc.uids().real != os.getuid():
                        continue
                    mem = proc.memory_full_info()
                    pss += mem.pss // 1024
                    uss += mem.uss // 1024
                    rss += mem.rss // 1024
                    read += 1
                except (psutil.Error, OSError, AttributeError):
                    continue
            samples.append(dict(t_ms=ms(), processes=len(children), readable=read,
                                pss_kib=pss, uss_kib=uss, rss_kib=rss))
            sleep(.59)
        path=USER_REPORT.parent/("owner-family-"+self.mode+".json")
        with path.open("x") as stream:
            json.dump(samples,stream)

    def close(self):
        mark("close")
        self.owned()
        stats = app.family(self.proc)
        self.row.update(cpu_ms=stats["cpu_ms"], family_processes=stats["processes"])
        check(self.screen.display.intern_atom("WM_DELETE_WINDOW") in (self.win.get_wm_protocols() or []))
        start = ms()
        app.run_command("/usr/bin/wmctrl", "-ic", hex(self.win.id))
        while ms()-start < 18000:
            if self.win.id not in self.screen.ids(self.screen.root, "CLIENT_LIST") and not app.resident(self.name):
                self.time("close", start)
                self.row["ended"] = ms()
                mark("ready")
                return
            sleep(.08)
        raise TimeoutError()


def run():
    import gi
    gi.require_version("Gtk", "4.0")
    from gi.repository import Gtk
    Gtk.init()
    deadline = monotonic()+60
    while not session_ready():
        check(monotonic() < deadline)
        sleep(.4)
    screen = app.Screen()
    mark("ready")
    signal("warmup")
    sleep(14)
    signal("idle")
    sleep(6)
    # Give every launch an independent loopback listener. This prevents an
    # earlier instance's outstanding requests from being counted as hits.
    for i, mode in enumerate(MODES):
        if i < 2:
            signal(("launch", "switch")[i])
        with Loopback(("127.0.0.1", 0), Page) as server, socket.socket() as unused:
            server.hits = []
            server.host = f"127.0.0.1:{server.server_port}"
            unused.bind(("127.0.0.1", 0))
            closed = f"127.0.0.1:{unused.getsockname()[1]}"
            thread = Thread(target=server.serve_forever, kwargs={"poll_interval": .05}, daemon=True)
            thread.start()
            try:
                task = Trial(screen, "browser", mode)
                try:
                    task.launch()
                    task.browse(server, closed)
                    task.close()
                except Exception:
                    task.diagnostic()
                    raise
                sleep(1.6)
            finally:
                server.shutdown()
                thread.join(2)
                check(not thread.is_alive())
    signal("cooldown")
    sleep(5)
    signal("reopen")
    for mode in MODES:
        task = Trial(screen, "tea", mode)
        try:
            task.launch()
            task.tea()
            task.close()
        except Exception:
            task.diagnostic()
            raise
        sleep(1.6)
    signal("recovery")
    sleep(5)
    DATA["passed"] = True
    mark("finished")
    signal("done")


if __name__ == "__main__":
    guard(sys.argv[1])
    os.umask(0o077)
    try:
        run()
    except Exception:
        DATA["passed"] = False
        mark(DATA["stage"])
        signal("failed")
        raise SystemExit(1) from None
