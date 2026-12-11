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


def set_text(node, value):
    click(node)
    assert node.queryEditableText().setTextContents(value)


def type_ascii(node, value):
    click(node)
    wait(lambda: node.getState().contains(spi.STATE_FOCUSED), "Drawer search never got keyboard focus")
    cmd("xdotool", "key", "ctrl+a")
    cmd("xdotool", "type", "--clearmodifiers", "--", value)


def capture(kind):
    target=home/(kind+".png")
    cmd("import","-window","root",str(target))
    return hashlib.sha256(target.read_bytes()).hexdigest()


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
    cmd("xdotool","key","Return")
    try:
        wait((home/"sample-launched").exists,"Enter did not open exact matching fixture")
    except AssertionError:
        runtime = Path(os.environ["XDG_RUNTIME_DIR"]) / "ming-os"
        events = []
        try:
            with (runtime / "launch-events.jsonl").open("rb") as evidence:
                for raw in evidence:
                    try:
                        event = json.loads(raw)
                    except (ValueError, UnicodeError):
                        continue
                    if event.get("source") == "drawer" and Path(event.get("desktop_file") or "").name == "ming-qa-sample.desktop":
                        events.append(str(event.get("status") or event.get("event") or "unknown"))
        except OSError:
            pass
        print("MING_QA_DRAWER_FAILURE", json.dumps({
            "search_focused_before_return": focused,
            "drawer_visible_after_return": bool(window("Ming 应用抽屉","应用抽屉")),
            "marker_present": (home/"sample-launched").is_file(),
            "known_runtime_files": [name for name in ("launch.lock", "launch.sock", "launch-events.jsonl")
                                    if (runtime / name).exists()],
            "fixture_broker_events": events[-8:],
        }), flush=True)
        raise
    # The marker is created only by the permitted fixture Exec via the real broker.
    assert (home/"sample-launched").is_file()
    wait(lambda:not window("Ming 应用抽屉","应用抽屉"),"Drawer stays open after launch")
    click(button(wait(lambda:window("Ming Taskbar"),"Dock did not restore"),
                 "应用","应用抽屉","应用库"))
    wait(lambda:window("Ming 应用抽屉","应用抽屉"),"Drawer won't open on second invocation")
    cmd("xdotool","key","Escape")
    wait(lambda:not window("Ming 应用抽屉","应用抽屉"),"Escape did not close drawer")
    result={"resolution":resolution,"application_button":True,"search_then_enter_launches":True,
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
        click(button(wait(lambda:window("Ming Taskbar"),"Dock not restored"),"设置","系统设置"))
        settings=wait(lambda:window("Ming 设置","系统设置","设置"),"True Ming Settings not visible")
        cmd("xdotool","key","ctrl+f")
        search_settings=entry(settings,"搜索设置","查找设置")
        set_text(search_settings,"默认浏览器")
        cmd("xdotool","key","Return")
        wait(lambda:{"默认应用","网页浏览器"}.issubset(
                 {n.name for n in nodes(settings) if showing(n)}),
             "Settings search did not navigate to actual default apps")
        result["settings_search_routes"]=True
        result["settings_sha256"]=capture("settings-defaults")
        cmd("xdotool","key","ctrl+f")
        set_text(search_settings,"程序坞")
        cmd("xdotool","key","Return")
        wait(lambda:{"桌面与程序坞","图标大小","隐藏方式"}.issubset(
                 {n.name for n in nodes(settings) if showing(n)}),
             "Settings search did not reach actual Dock preferences")
        result["dock_settings_routes"]=True
    print("MING_QA_DESKTOP_HUB "+json.dumps(result,ensure_ascii=False),flush=True)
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
