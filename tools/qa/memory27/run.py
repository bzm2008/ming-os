"""Observe real GTK row ownership in isolated Debian Xvfb sessions."""
from concurrent.futures import ThreadPoolExecutor
import gc
import hashlib
import inspect
import json
import os
from pathlib import Path
import pwd
import re
import runpy
import subprocess
import sys
import tempfile
import textwrap
import time
from types import SimpleNamespace
from unittest.mock import patch
import weakref

ROOT = Path(__file__).resolve().parents[3]
HOME = Path("/home/mingmemory")
OUTPUT = HOME / "proof"
SHELL = ROOT / "desktop/shell/ming_shell"
ROUNDS = 200
WARM = 10
# Exact pre-fix function bodies only. A changed product stays untouched.
BEFORE = {
    "_build_row": "60f6f8c2d5061f1f34063ed46db7b549385366363897996acd341b5970464a94",
    "attach_drag": "550795bb70f10497b1e7e9084fdde59ac903621d0ce182f3b6b2a2029fcf73e6",
    "_begin_drag": "98e45f7addf44ab4cb4028e4e266926a922b18ea92156beed4385bf8d68294b1",
}
CHANGES = {
    "_build_row": [
        ('lambda *_: self._row_menu(widget, app, index)',
         'lambda controller, *_: self._row_menu(controller.get_widget(), app, index)'),
        ('self._row_menu(widget, app, index)', 'self._row_menu(_keys.get_widget(), app, index)')],
    "attach_drag": [('self._begin_drag, widget, menu)', 'self._begin_drag, menu)')],
    "_begin_drag": [('def _begin_drag(self, source, _drag, widget, menu):',
                     'def _begin_drag(self, source, _drag, menu):\n    widget = source.get_widget()')],
}


def require(ok, why):
    if not ok:
        raise RuntimeError(why)


def check():
    require(sys.flags.isolated and sys.platform == "linux" and Path("/.dockerenv").is_file()
            and os.getuid() == os.geteuid() != 0 and pwd.getpwuid(os.getuid()).pw_name == "mingmemory"
            and os.getenv("MING_DISPOSABLE_MEMORY") == os.getenv("MING_SESSION_DISABLE_POWER_SYSCALL") == "1"
            and OUTPUT.resolve(strict=True) == OUTPUT and OUTPUT.stat().st_uid == os.getuid()
            and not os.getenv("WAYLAND_DISPLAY") and not Path("/usr/bin/ming-session").exists(),
            "requires isolated Debian CI")


def check_display():
    match = re.fullmatch(r":([0-9]+)(?:\.0)?", os.getenv("DISPLAY", ""))
    home = Path.home()
    require(match and home.parent == HOME and home.name.startswith("lab-")
            and home.resolve(strict=True) == home and os.getenv("XDG_RUNTIME_DIR") == str(home)
            and os.getenv("GSK_RENDERER") == "cairo" and os.getenv("GDK_BACKEND") == "x11"
            and os.getenv("GSETTINGS_BACKEND") == "keyfile" and os.getenv("GDK_SCALE") == "1"
            and all(Path(os.environ["XDG_" + name + "_HOME"]) == home / name.lower()
                    for name in ("CONFIG", "STATE", "DATA", "CACHE")), "not a private display")
    # Only check the Xvfb process created by this fixture. No identifiers are exported.
    xvfb = int(Path("/tmp/.X" + match.group(1) + "-lock").read_text().strip())
    process = Path("/proc") / str(xvfb)
    require(process.stat().st_uid == os.getuid() and (process / "comm").read_text().strip() == "Xvfb",
            "unexpected display owner")


def digest(source):
    return hashlib.sha256(source.encode("utf-8")).hexdigest()


def comparison_available():
    # No imports of GTK in the driver. Detect the exact old methods from the
    # checked-out product without touching files or reverting later fixes.
    import ast
    for method, expected in BEFORE.items():
        module = "menus27" if method == "_build_row" else "desktop_grid_gtk"
        source = (SHELL / (module + ".py")).read_text()
        matches = [node for node in ast.walk(ast.parse(source))
                   if isinstance(node, ast.FunctionDef) and node.name == method]
        if len(matches) != 1:
            return False
        body = textwrap.dedent("".join(source.splitlines(True)[matches[0].lineno - 1:matches[0].end_lineno]))
        if digest(body) != expected:
            return False
    return True


def variant(cls, method):
    original = getattr(cls, method)
    body = textwrap.dedent(inspect.getsource(original))
    require(digest(body) == BEFORE[method], "unexpected function body")
    for before, after in CHANGES[method]:
        require(body.count(before) == 1, "unexpected replacement count")
        body = body.replace(before, after)
    # Only a hash-approved function and literal changes are compiled. Never
    # mutate the module file or install a replacement in the image.
    namespace = {}
    exec(compile(body, "<memory27-" + method + ">", "exec"), original.__globals__, namespace)
    setattr(cls, method, namespace[method])


def launch(case):
    print("Starting", case, flush=True)
    with tempfile.TemporaryDirectory(dir=str(HOME), prefix="lab-") as folder:
        env = dict(os.environ, HOME=folder, XDG_RUNTIME_DIR=folder, GSETTINGS_BACKEND="keyfile",
                   GDK_SCALE="1", GSK_RENDERER="cairo", GDK_BACKEND="x11", GTK_A11Y="none")
        for name in ("CONFIG", "DATA", "CACHE", "STATE"):
            path = Path(folder) / name.lower()
            path.mkdir(mode=0o700)
            env["XDG_" + name + "_HOME"] = str(path)
        # Separate X servers, session buses and home directories. The lock
        # acquisition in xvfb-run -a can otherwise race concurrent callers.
        slot = CASES.index(case)
        proc = subprocess.run(["xvfb-run", "-n", str(200 + slot), "-s",
                               "-screen 0 1280x800x24 -dpi 96 -nolisten tcp -noreset",
                               "dbus-run-session", "--", sys.executable, "-IB", __file__, case],
                              env=env, timeout=250)
        return proc.returncode


CASES = ["idle", "center"] + [mode + "-" + group for mode in ("menu", "mixed")
                               for group in ("product", "menu", "drag", "both")]


def main():
    check()
    require(Path.home() == HOME and not any(os.getenv(key) for key in
            ("DISPLAY", "XAUTHORITY", "DBUS_SESSION_BUS_ADDRESS")), "ambient session not allowed")
    compare = comparison_available()
    groups = ["product", "menu", "drag", "both"] if compare else ["product"]
    jobs = [["idle"] + ["menu-" + g for g in groups],
            ["center"] + ["mixed-" + g for g in groups]]
    codes = []
    for batch in jobs:
        with ThreadPoolExecutor(max_workers=len(batch)) as pool:
            codes.extend(pool.map(launch, batch))
    require(not any(codes), "incomplete GTK workload")
    if not compare:
        # The old A/B run is retained as a measurement. On a subsequent
        # product build no in-process substitutions are allowed. Inspect
        # both Python wrappers and native objects after widgets leave the grid.
        for case in ("menu-product", "mixed-product"):
            report = json.loads((OUTPUT / (case + ".json")).read_bytes())
            refs = report["after_gc"]["weak"]
            require(set(refs) == {"button", "gesture", "keys", "icon", "drag"},
                    "incomplete row observation")
            for key, values in refs.items():
                require(values["sampled"] >= ROUNDS // 10
                        and values["native"] == values["wrapper"] == 0,
                        case + ": retired " + key + " still alive")


def counters():
    fields = {line.split(":")[0]: int(line.split()[1])
              for line in Path("/proc/self/smaps_rollup").read_text().splitlines()
              if line.startswith(("Rss:", "Pss:", "Private_Clean:", "Private_Dirty:", "Swap:"))}
    return dict(pss_kib=fields["Pss"], rss_kib=fields["Rss"], swap_kib=fields["Swap"],
                private_kib=fields["Private_Clean"] + fields["Private_Dirty"],
                fds=len(os.listdir("/proc/self/fd")))


class Retired:
    def __init__(self):
        self.round = self.total = self.with_drag = 0
        self.refs = {name: [] for name in ("button", "gesture", "keys", "icon", "drag")}

    def watch(self, rows):
        if not self.round or not rows:
            return
        self.total += len(rows)
        # One outgoing ordinary app per rebuild in every tenth round.
        # Never retain the controllers list, GTK wrapper or an active row.
        if self.round % 10:
            return
        button = rows[0]
        image = button.get_child().get_first_child()
        require(isinstance(button, Gtk.Button) and isinstance(image, Gtk.Image), "missing app icon")
        controllers = button.observe_controllers()
        found = {"button": button, "icon": image}
        for i in range(controllers.get_n_items()):
            item = controllers.get_item(i)
            if isinstance(item, Gtk.GestureClick) and item.get_button() == 3:
                found["gesture"] = item
            if isinstance(item, Gtk.EventControllerKey):
                found["keys"] = item
            if isinstance(item, Gtk.DragSource):
                found["drag"] = item
        require(found.keys() == self.refs.keys(), "real menu controller missing")
        require(all(found[name].get_widget() is button for name in ("gesture", "drag", "keys")),
                "controller owner mismatch")
        self.with_drag += 1
        for name, obj in found.items():
            self.refs[name].append((weakref.ref(obj), obj.weak_ref()))

    def snapshot(self):
        return {name: dict(sampled=len(items), wrapper=sum(ref() is not None for ref, _ in items),
                           native=sum(ref() is not None for _, ref in items))
                for name, items in self.refs.items()}


def pump(ms):
    loop = GLib.MainLoop()
    GLib.timeout_add(ms, loop.quit)
    loop.run()


def wait_for(test):
    end = time.monotonic() + 2
    while not test():
        require(time.monotonic() < end, "widget failed to settle")
        pump(8)


def exercise(case, result):
    from ming_shell import launcher_model, notify_model, status_model, taskbar27
    from ming_shell.menus27 import StartMenu
    from ming_shell.desktop_grid_gtk import DesktopGrid

    workload, _, group = case.partition("-")
    if group in ("menu", "both"):
        variant(StartMenu, "_build_row")
    if group in ("drag", "both"):
        variant(DesktopGrid, "attach_drag")
        variant(DesktopGrid, "_begin_drag")
    result.update(menu_variant=int(group in ("menu", "both")), drag_variant=int(group in ("drag", "both")))
    # Reuse the deterministic 60-entry fixture, not the motion observer.
    directory = runpy.run_path(str(ROOT / "tools/qa/motion27/run.py"))["catalog"]()
    entries = taskbar27.dock.read_desktop_entries([str(directory)])
    require(len(entries) == 60, "unexpected fixture catalog")
    app = Gtk.Application(flags=Gio.ApplicationFlags.NON_UNIQUE)
    require(app.register(None), "registration failed")
    app.notifications = SimpleNamespace(model=notify_model.NotificationModel())
    app.shell_service = None
    app.apply_toggle_launcher = lambda: app.launcher.toggle(notify=False, debounce=False)
    app.apply_show_launcher = lambda: app.launcher.show()
    app.apply_show_desktop = lambda: False
    config = {"appearance": {"wallpaper": str(ROOT / "desktop/design/wallpapers/terrace.png")},
              "dock": {"size_mode": "normal"}}

    def blocked(*args, **kwargs):
        result["blocked"] += 1
        return False

    def read_control(name, **kwargs):
        return dict(ok=True, target="fixture-" + name, level=42 if name == "volume" else 76,
                    label="测试输出" if name == "volume" else "测试显示器", muted=False, minimum=0)

    # Do not record Mock call histories or retain arrays of widget instances.
    with patch.object(taskbar27.dock, "read_desktop_entries", new=lambda: entries), \
            patch.object(launcher_model, "applications_dirs", new=lambda: [str(directory)]), \
            patch.object(taskbar27.status_collect, "read_control", new=read_control), \
            patch.object(taskbar27.status_collect, "write_control", new=blocked), \
            patch.object(taskbar27.dock, "launch_argv", new=blocked):
        bar = app.dock = taskbar27.Taskbar(app, None, config)
        menu = app.launcher = StartMenu(application=app, launcher=blocked)
        service = bar.status.collector
        service.dispatch = blocked
        service.snapshot = lambda _: status_model.build_snapshot(
            {"kind": "wired"}, {"available": True, "level": 42, "muted": False},
            {"present": True, "percent": 86, "state": "discharging"}, {"reachable": False})
        try:
            bar.present()
            bar.status.refresh_status()
            require(menu.build(), "launcher unavailable")
            menu.refresh_apps()
            pump(380)
            require(isinstance(bar.desktop.grid, DesktopGrid) and len(menu._catalog) == 60
                    and tuple(bar.monitor) == (0, 0, 1280, 800), "grid or app catalog unavailable")
            require(isinstance(bar.window.get_renderer(), Gsk.CairoRenderer)
                    and bar.window.get_scale_factor() == 1 and not bar.reduced, "unexpected rendering mode")
            measure(bar, menu, workload, result)
        finally:
            menu.stop()
            bar.stop()


def measure(bar, menu, workload, result):
    center = bar.status.center
    tracker = Retired()
    original = menu._clear_flow

    def observe_clear():
        tracker.watch(menu._rows)
        return original()

    def menu_cycle(filtered):
        bar.left_box.get_first_child().emit("clicked")
        require(menu.visible and menu.window.get_mapped() and len(menu._rows) == menu.limit, "menu open")
        if filtered:
            menu.search_entry.set_text("测试应用 52")
            wait_for(lambda: menu.query == "测试应用 52" and len(menu._rows) == 1)
            menu.search_entry.set_text("")
            wait_for(lambda: not menu.query and len(menu._rows) == menu.limit)
        wait_for(lambda: not getattr(menu.panel, "_fade", None))
        require(menu.hide() and not menu.window.get_mapped(), "menu close")
        pump(12)

    def center_cycle():
        bar.status.clock_button.emit("clicked")
        wait_for(lambda: center.get_mapped() and not getattr(center.get_child(), "_fade", None))
        center.popdown()
        wait_for(lambda: not center.get_mapped() and not bar.status.probes)

    def sample(n):
        require(not menu.visible and not menu.window.get_mapped() and not center.get_mapped()
                and not menu.query and len(menu._rows) == menu.limit and not bar.status.probes
                and not getattr(menu.panel, "_fade", None) and not getattr(center.get_child(), "_fade", None),
                "unequal sample state")
        return dict(round=n, retired=tracker.total, drag_verified=tracker.with_drag,
                    elapsed_ms=round((time.monotonic()-start)*1000),
                    weak=tracker.snapshot(), **counters())

    for _ in range(WARM):
        menu_cycle(True)
        center_cycle()
    pump(300)
    result.update(warmup_rounds=WARM, active_rows=menu.limit, samples=[])
    start = time.monotonic()
    with patch.object(menu, "_clear_flow", new=observe_clear):
        result["warm_pre_gc"] = sample(0)
        gc.collect()
        pump(120)
        result["samples"].append(sample(0))
        for n in range(1, ROUNDS + 1):
            tracker.round = n
            checkpoint = time.monotonic()
            if workload in ("menu", "mixed"):
                menu_cycle(workload == "mixed")
            if workload in ("center", "mixed"):
                center_cycle()
            # Equal inter-round floor across active and idle cases. Never
            # shorten a busy interaction to meet the target cadence.
            pump(max(30, round(1000 * (.415 - (time.monotonic() - checkpoint)))))
            if n % 20 == 0:
                pump(100)
                result["samples"].append(sample(n))
        result["before_gc"] = result["samples"][-1]
        gc.collect()
        pump(120)
        result["after_gc"] = sample(ROUNDS)
        if workload in ("menu", "mixed"):
            require(tracker.with_drag >= ROUNDS // 10 and tracker.total >= ROUNDS * menu.limit,
                    "not enough retired launcher controls observed")
        else:
            require(not tracker.total, "control-only case rebuilt launcher")
        result["completed"] = ROUNDS
        result["filtered"] = ROUNDS if workload == "mixed" else 0
        result["menu_opens"] = ROUNDS if workload in ("mixed", "menu") else 0
        result["center_opens"] = ROUNDS if workload in ("mixed", "center") else 0
        result["growth_kib"] = {k: result["after_gc"][k] - result["samples"][0][k]
                                for k in ("pss_kib", "private_kib", "rss_kib")}
        result["fd_change"] = result["after_gc"]["fds"] - result["samples"][0]["fds"]


def private(case):
    global Gtk, Gsk, Gio, GLib
    check()
    check_display()
    require(case in CASES, "bad workload")
    import gi
    for name in ("Gtk", "Gdk", "GdkX11", "Gsk"):
        gi.require_version(name, "4.0")
    from gi.repository import GdkX11, Gio, GLib, Gsk, Gtk
    sys.path.insert(0, str(SHELL.parent))
    Gtk.init()
    result = dict(schema=1, completed=0, synthetic_apps=60, errors=0, blocked=0,
                  gtk=[Gtk.get_major_version(), Gtk.get_minor_version(), Gtk.get_micro_version()])
    original = sys.excepthook

    def error(kind, value, traceback):
        result["errors"] += 1
        original(kind, value, traceback)

    sys.excepthook = error
    try:
        exercise(case, result)
        require(not result["blocked"] and not result["errors"], "unexpected application or device call")
    finally:
        sys.excepthook = original
        (OUTPUT / (case + ".json")).write_text(json.dumps(result, separators=(",", ":")) + "\n")
        print(case, result.get("growth_kib"), result.get("after_gc", {}).get("weak"), flush=True)


if __name__ == "__main__":
    if len(sys.argv) == 1:
        main()
    else:
        private(sys.argv[1])
