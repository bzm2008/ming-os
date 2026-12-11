#!/usr/bin/env python3
"""Native Dock → drawer/settings smoke on a disposable Debian 13 session."""
from collections import deque
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time

import pyatspi as spi

assets, resolution = Path(sys.argv[1]), sys.argv[2]
width, height = map(int, resolution.split("x"))
home = Path.home()


def cmd(*args):
    return subprocess.run(args, check=True, text=True,
                          capture_output=True, timeout=8).stdout


def wait(fn, why, seconds=15):
    end=time.monotonic()+seconds
    while time.monotonic()<end:
        try:
            value=fn()
            if value:
                return value
        except (RuntimeError,LookupError):
            pass
        time.sleep(.10)
    raise AssertionError(why)


def nodes(root):
    queue=deque([root])
    for _ in range(1600):
        if not queue:
            return
        node=queue.popleft()
        if node is None:
            continue
        queue.extend(child for child in node if child is not None)
        yield node
    raise AssertionError("Accessibility tree bound exceeded")


def showing(n):
    state=n.getState()
    return state.contains(spi.STATE_SHOWING) and not state.contains(spi.STATE_DEFUNCT)


def one(root, predicate):
    found=[n for n in nodes(root) if showing(n) and predicate(n)]
    if len(found)>1:
        raise AssertionError("Ambiguous accessible control")
    return found[0] if found else None


def window(*titles):
    for app in spi.Registry.getDesktop(0):
        for win in app:
            if win is not None and win.name in titles and showing(win):
                return win
    return None


def click(node):
    rect=node.queryComponent().getExtents(spi.DESKTOP_COORDS)
    x,y=rect.x+rect.width//2,rect.y+rect.height//2
    assert rect.width > 0 and rect.height > 0 and 0 <= x < width and 0 <= y < height
    cmd("xdotool","mousemove",str(x),str(y),"click","1")


def entry(root, *names):
    def matches(n):
        return n.getRoleName() in {"entry","text","search entry"} and (n.name or "") in names
    return wait(lambda:one(root,matches),"Expected accessible search field")


def button(root, *names):
    def matches(n):
        name=n.name or ""
        return n.getRoleName() in {"push button","button","toggle button"} and any(
            name==token or name.startswith(token+"，") or name.startswith(token+"：") or name.startswith(token+" · ") for token in names)
    return wait(lambda:one(root,matches),"Expected button: "+names[0])


def type_settings_query(root, value):
    # Use the real Ctrl+F and paste event in the disposable GTK session. An
    # AT-SPI SetTextContents acknowledgement did not prove input was stored.
    cmd("wmctrl", "-a", "Ming 设置")
    cmd("xdotool", "key", "ctrl+f")
    field = entry(root, "搜索设置", "查找设置")
    wait(lambda: field.getState().contains(spi.STATE_FOCUSED),
         "Settings search did not receive keyboard focus after Ctrl+F", seconds=5)
    ready = home / "qa-clipboard-ready"
    ready.unlink(missing_ok=True)
    fixture = """import gi
import pathlib
import sys
gi.require_version('Gtk', '3.0')
from gi.repository import Gdk, Gtk
clipboard = Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD)
clipboard.set_text(sys.argv[1], -1)
pathlib.Path(sys.argv[2]).touch()
Gtk.main()
"""
    owner = subprocess.Popen(["/usr/bin/python3", "-c", fixture, value, str(ready)],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        wait(ready.is_file, "Test clipboard owner did not start", seconds=5)
        cmd("xdotool", "key", "ctrl+a", "ctrl+v")
        wait(lambda: field.queryText().getText(0, -1) == value,
             "Pasted Chinese text did not reach Settings search", seconds=5)
        return field
    finally:
        if owner.poll() is None:
            owner.terminate()
            try:
                owner.wait(timeout=3)
            except subprocess.TimeoutExpired:
                owner.kill()
                owner.wait(timeout=3)


def type_ascii(node, value):
    click(node)
    wait(lambda: node.getState().contains(spi.STATE_FOCUSED), "Drawer search never got keyboard focus")
    cmd("xdotool", "key", "ctrl+a")
    cmd("xdotool", "type", "--clearmodifiers", "--", value)


def capture(kind):
    target=home/(kind+".png")
    cmd("import","-window","root",str(target))
    return hashlib.sha256(target.read_bytes()).hexdigest()


def broker_events(runtime):
    result = []
    states = {"spawned", "activated", "ready", "process_exit", "activation_failed",
              "window_timeout", "command_missing", "spawn_failed", "verification_failed"}
    try:
        for line in (runtime / "ming-os/launch-events.jsonl").read_bytes().splitlines()[-24:]:
            try:
                event = json.loads(line)
                selected = Path(event.get("desktop_file") or "").name
                source = event.get("source")
                status = event.get("status")
                result.append([source if source in {"dock", "drawer", "desktop", "settings", "unknown"} else "other",
                               "fixture" if selected == "ming-qa-sample.desktop" else "other",
                               status if status in states else "other"])
            except (TypeError, ValueError, AttributeError):
                continue
    except OSError:
        pass
    return result


def launcher_control():
    """On a keyboard failure only, check the exact same fixture via the installed CLI."""
    control = home.parent / ("control-" + resolution)
    runtime = control / "runtime"
    runtime.mkdir(parents=True, mode=0o700)
    data = control / ".local/share"
    env = {**os.environ, "HOME": str(control), "XDG_RUNTIME_DIR": str(runtime),
           "XDG_DATA_HOME": str(data), "XDG_CONFIG_HOME": str(control / "config")}
    installed_fixture = Path(os.environ["XDG_DATA_HOME"]) / "applications/ming-qa-sample.desktop"
    fixture = data / "applications" / installed_fixture.name
    fixture.parent.mkdir(parents=True)
    marker = control / "sample-launched"
    fixture_text = installed_fixture.read_text(encoding="utf-8")
    original_exec = f"Exec=/usr/bin/touch {home / 'sample-launched'}\n"
    assert fixture_text.count(original_exec) == 1, "Fixture control expected the same touch command"
    fixture.write_text(fixture_text.replace(original_exec, f"Exec=/usr/bin/touch {marker}\n"), encoding="utf-8")
    stderr = control / "launcher-stderr"
    with stderr.open("wb") as error_log:
        proc = subprocess.Popen(["/usr/local/bin/ming-launch", "--desktop-file", str(fixture),
                                 "--source", "unknown"], env=env, stdout=subprocess.DEVNULL,
                                stderr=error_log)
        try:
            try:
                wait(lambda: marker.is_file() or proc.poll() is not None, "Control timed out", seconds=7)
            except AssertionError:
                pass
            stderr_prefix = stderr.read_bytes()[:8192]
            return {"marker": marker.is_file(), "exit_before_cleanup": proc.poll(),
                    "events": broker_events(runtime),
                    "stderr_kind": "argparse" if b"ming-launch: error:" in stderr_prefix
                    else "python_exception" if b"Traceback (most recent call last)" in stderr_prefix
                    else "other" if stderr_prefix else "empty"}
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=3)


def drawer_summary(drawer):
    labels = [(node.name or "") for node in nodes(drawer) if showing(node)]
    return next((label for label in labels if label.startswith("全部 · ")), "")


def settled_drawer_control():
    """Retry from a reopened drawer only after its count confirms one result."""
    try:
        opener = button(wait(lambda: window("Ming Taskbar"), "Dock unavailable"), "应用", "应用抽屉", "应用库")
        click(opener)
        dialog = wait(lambda: window("Ming 应用抽屉", "应用抽屉"), "Drawer unavailable", seconds=5)
        field = entry(dialog, "搜索应用", "搜索已安装的应用", "搜索应用名称")
        type_ascii(field, "mingqa-kbd-fixture")
        wait(lambda: drawer_summary(dialog) == "全部 · 1 个应用", "Unique result never settled", seconds=5)
        button(dialog, "校验测试样例")
        assert field.getState().contains(spi.STATE_FOCUSED)
        assert field.queryText().getText(0, -1) == "mingqa-kbd-fixture"
        cmd("xdotool", "key", "Return")
        wait((home / "sample-launched").is_file, "Settled Enter did not launch fixture", seconds=7)
        return "launched"
    except AssertionError:
        return "not_confirmed"


def settings_window():
    return window("Ming 设置","系统设置","设置")


def settings_probe():
    stderr = home / "qa-settings.stderr"
    snippet = stderr.read_bytes()[-16384:] if stderr.is_file() else b""
    tokens = {b"Traceback (most recent call last)": "traceback",
              b"AttributeError:": "attribute_error", b"TypeError:": "type_error",
              b"ModuleNotFoundError:": "module_missing", b"ImportError:": "import_error",
              b"FileNotFoundError:": "file_missing", b"Namespace": "gi_namespace",
              b"Gtk-WARNING": "gtk_warning", b"Gdk-CRITICAL": "gdk_error"}
    try:
        bus = cmd("gdbus", "call", "--session", "--dest", "org.freedesktop.DBus",
                  "--object-path", "/org/freedesktop/DBus",
                  "--method", "org.freedesktop.DBus.NameHasOwner", "uno.scallion.MingSettings")
        bus_owner = "(true," in bus
    except (OSError, subprocess.SubprocessError):
        bus_owner = None
    wm_windows = [line.split(None, 4) for line in cmd("wmctrl", "-lp").splitlines()]
    return {"shim_executed": (home / "qa-settings.invoked").is_file(),
            "expected_atspi_window": bool(settings_window()),
            "expected_wm_window": any(len(row) == 5 and row[4] in {"Ming 设置","系统设置","设置"}
                                      for row in wm_windows),
            "session_bus_owns_name": bus_owner,
            "stderr_kinds": [label for token, label in tokens.items() if token in snippet]}


QA_SETTING_LABELS = ("搜索设置","默认应用","网页浏览器","默认浏览器",
                     "桌面与程序坞","图标大小","隐藏方式")


def snapshot_settings(root):
    entries = []
    focused = []
    for node in nodes(root):
        try:
            label = node.name or ""
            hits = [text for text in QA_SETTING_LABELS if text in label]
            if hits:
                entries.append({"role": node.getRoleName(), "labels": hits,
                                "exact": label in QA_SETTING_LABELS, "showing": showing(node)})
            if node.getState().contains(spi.STATE_FOCUSED):
                focused.append(node.getRoleName())
        except (LookupError, RuntimeError):
            continue
    return {"recognized_labels": entries[:24], "focused_roles": focused[:8]}


def known_settings_labels(root):
    return {node.name for node in nodes(root) if showing(node)}


dock= subprocess.Popen(["/usr/bin/python3","-u",str(assets/"ming-taskbar.py")],
                       stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
children=[dock]
try:
    dock_win=wait(lambda:window("Ming Taskbar"),"True Ming Dock not visible")
    drawer_opener=button(dock_win,"应用","应用抽屉","应用库")
    click(drawer_opener)
    drawer=wait(lambda:window("Ming 应用抽屉","应用抽屉"),"Dock didn't bring up actual app drawer")
    search=entry(drawer,"搜索应用","搜索已安装的应用","搜索应用名称")
    type_ascii(search,"mingqa-nonexistent-987")
    wait(lambda:any(showing(n) and (n.name or "")=="未找到应用" for n in nodes(drawer))
         and not any(showing(n) and (n.name or "")=="校验测试样例" for n in nodes(drawer)),
         "Explicit empty search state did not replace the grid")
    empty_frame=capture("drawer-empty")
    type_ascii(search,"mingqa-kbd-fixture")
    button(drawer,"校验测试样例")
    drawer_frame=capture("drawer-filtered")
    # Record landmarks without relaxing any keyboard or launch checks.
    focused = search.getState().contains(spi.STATE_FOCUSED)
    typed = search.queryText().getText(0, -1)
    assert typed == "mingqa-kbd-fixture", "Unexpected search text immediately before Return"
    assert focused, "The exact result appeared but search lost focus before Return"
    summary_before_return = drawer_summary(drawer)
    cmd("xdotool","key","Return")
    fast_return_ok = True
    try:
        wait((home/"sample-launched").exists,"Enter did not open exact matching fixture")
    except AssertionError:
        runtime = Path(os.environ["XDG_RUNTIME_DIR"])
        recent_file = home / ".local/state/ming-os/recent-apps.json"
        try:
            last_target_is_fixture = "ming-qa-sample.desktop" in recent_file.read_text(encoding="utf-8")
        except OSError:
            last_target_is_fixture = False
        print("MING_QA_DRAWER_FAILURE", json.dumps({
            "search_focused_before_return": focused,
            "summary_before_return": summary_before_return,
            "drawer_visible_after_return": bool(window("Ming 应用抽屉","应用抽屉")),
            "marker_present": (home/"sample-launched").is_file(),
            "recent_contains_fixture": last_target_is_fixture,
            "broker_events": broker_events(runtime),
        }), flush=True)
        print("MING_QA_DIRECT_LAUNCH_CONTROL", json.dumps(launcher_control()), flush=True)
        if (home / "sample-launched").is_file():
            # An ambiguous late marker cannot count as a settled retry.
            raise
        settled = settled_drawer_control()
        print("MING_QA_SETTLED_DRAWER_CONTROL", settled, flush=True)
        if settled != "launched":
            raise
        fast_return_ok = False
    # The marker is created only by the permitted fixture Exec via the real broker.
    assert (home/"sample-launched").is_file()
    wait(lambda:not window("Ming 应用抽屉","应用抽屉"),"Drawer stays open after launch")
    click(button(wait(lambda:window("Ming Taskbar"),"Dock did not restore"),
                 "应用","应用抽屉","应用库"))
    wait(lambda:window("Ming 应用抽屉","应用抽屉"),"Drawer won't open on second invocation")
    cmd("xdotool","key","Escape")
    wait(lambda:not window("Ming 应用抽屉","应用抽屉"),"Escape did not close drawer")
    result={"resolution":resolution,"application_button":True,"search_then_enter_launches":fast_return_ok,
            "settled_search_launches":True,
            "reopen_and_escape":True,"drawer_sha256":drawer_frame,"empty_sha256":empty_frame}
    if width>=1000:
        fixture_code="""import gi
gi.require_version('Gtk','3.0')
from gi.repository import Gtk
windows=[]
for label in ('Ming QA 窗口甲','Ming QA 窗口乙'):
    win=Gtk.Window(title=label)
    win.set_wmclass('ming-qa-fixture','MingQaFixture')
    win.set_default_size(180,100)
    win.add(Gtk.Label(label=label))
    win.show_all()
    windows.append(win)
Gtk.main()
"""
        fixture=subprocess.Popen(["/usr/bin/python3","-c",fixture_code],
                                 stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        children.append(fixture)
        wait(lambda:window("Ming QA 窗口甲"),"First QA desktop window did not map")
        wait(lambda:window("Ming QA 窗口乙"),"Second QA desktop window did not map")
        cmd("wmctrl","-a","Ming QA 窗口乙")
        def active_group():
            dock_current=window("Ming Taskbar")
            return dock_current and one(dock_current,lambda n:
                (n.name or "").startswith(("Ming QA 窗口甲","Ming QA 窗口乙"))
                and "2 个窗口" in n.name and "当前" in n.name)
        wait(active_group,"Dock didn't show the real two-window active group")
        result["dock_active_window_group"]=True
        result["dock_sha256"]=capture("dock-window-groups")
        print("MING_QA_WIDE_DOCK", json.dumps({"two_window_group": True}, ensure_ascii=False), flush=True)
        click(button(wait(lambda:window("Ming Taskbar"),"Dock not restored"),"设置","系统设置"))
        try:
            settings = wait(settings_window, "True Ming Settings not visible")
        except AssertionError:
            print("MING_QA_SETTINGS_DOCK_FAILURE", json.dumps(settings_probe()), flush=True)
            direct = subprocess.Popen(["ming-control-center"], stdout=subprocess.DEVNULL,
                                      stderr=subprocess.DEVNULL)
            children.append(direct)
            try:
                wait(lambda: settings_window() or direct.poll() is not None,
                     "Direct Settings control timed out", seconds=8)
            except AssertionError:
                pass
            print("MING_QA_SETTINGS_DIRECT_CONTROL",
                  json.dumps({**settings_probe(), "control_exit": direct.poll()}), flush=True)
            raise
        search_settings = type_settings_query(settings, "默认浏览器")
        try:
            typed_exact = search_settings.queryText().getText(0, -1) == "默认浏览器"
        except (LookupError, NotImplementedError, RuntimeError):
            typed_exact = None
        pre_return = snapshot_settings(settings)
        cmd("xdotool","key","Return")
        try:
            wait(lambda:{"默认应用","网页浏览器"}.issubset(known_settings_labels(settings)),
                 "Settings search did not navigate to actual default apps")
        except AssertionError:
            print("MING_QA_SETTINGS_SEARCH_FAILURE", json.dumps({
                "query_exact_before_return": typed_exact,
                "before": pre_return, "after": snapshot_settings(settings)
            }, ensure_ascii=False), flush=True)
            direct = subprocess.Popen(["ming-control-center", "--page", "default-apps"],
                                      stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            children.append(direct)
            try:
                direct.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass
            try:
                wait(lambda:{"默认应用","网页浏览器"}.issubset(known_settings_labels(settings)),
                     "Direct Settings route did not yield exact labels", seconds=5)
            except AssertionError:
                pass
            print("MING_QA_SETTINGS_DIRECT_PAGE", json.dumps({
                "exit_code": direct.poll(), **snapshot_settings(settings)
            }, ensure_ascii=False), flush=True)
            raise
        result["settings_search_routes"]=True
        result["settings_sha256"]=capture("settings-defaults")
        type_settings_query(settings, "程序坞")
        cmd("xdotool","key","Return")
        wait(lambda:{"桌面与程序坞","图标大小","隐藏方式"}.issubset(
                 {n.name for n in nodes(settings) if showing(n)}),
             "Settings search did not reach actual Dock preferences")
        result["dock_settings_routes"]=True
    print("MING_QA_DESKTOP_HUB "+json.dumps(result,ensure_ascii=False),flush=True)
    assert fast_return_ok, "Fast Return launched the wrong app; settled retry is not a pass"
finally:
    for child in children:
        if child.poll() is not None:
            continue
        child.terminate()
        try:
            child.wait(timeout=5)
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait(timeout=5)
