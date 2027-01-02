#!/usr/bin/env python3
"""Disposable Debian X11 test of the real grouped desktop activation path."""
import argparse
import json
import os
from pathlib import Path
import signal
import subprocess
import time

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
from gi.repository import Gtk, GLib
from ming_shell import catalog27, desktop_grid, install_shortcuts as shortcuts, launcher_model, tokens
from ming_shell.desktop_grid_gtk import DesktopGrid

assert os.environ.get("MING_DISPOSABLE_X11") == "1" and os.getuid() != 0
parser = argparse.ArgumentParser()
parser.add_argument("mode", choices=("fresh", "old", "timing"))
parser.add_argument("evidence", type=Path)
args=parser.parse_args()
home=Path.home()
case=args.evidence
case.mkdir(exist_ok=True)
real={
    "ming-migrate":("Windows 迁移助手","ming-migrate"),
    "ming-checksum":("铭 · 文件校验","ming-checksum"),
}
data=Path(os.environ["XDG_DATA_HOME"])/"applications"
data.mkdir(parents=True,exist_ok=True)
ids=tuple(shortcuts.app_id(group[0]+".desktop") for group in shortcuts.DEFAULT_GROUPS)
names={
    "ming-files":"我的存储","ming-browser":"若蘅浏览器","ming-store":"应用商店",
    "ming-assistant":"铭荼","papyrus-workbench":"PAPVRUS","ming-care":"铭卫",
    "ming-music":"听岚音乐","ming-photos":"照片","ming-video":"视频","ming-recorder":"录屏",
    "ming-calculator":"计算器","ming-calendar":"日历","ming-reader":"阅读器","ming-notes":"便签",
    "ming-archive":"压缩归档","ming-backup":"备份恢复","ming-monitor":"任务管理器",
    "ming-search":"搜索","ming-share":"文件分享","ming-print":"打印扫描","ming-media-assist":"媒体助手",
    "ming-updates":"更新中心","ming-compat":"Windows 应用兼容","ming-terminal":"终端","ming-settings":"设置",
}
stems=tuple(group[0] for group in shortcuts.DEFAULT_GROUPS)
for stem in stems:
    if stem in real:
        assert (Path("/usr/share/applications")/(stem+".desktop")).is_file()
        continue
    name=names[stem]
    marker=case/("launch-"+stem)
    (data/(stem+".desktop")).write_text(
        "[Desktop Entry]\nType=Application\nName="+name+"\nExec=/usr/bin/touch "+str(marker)+
        "\nTerminal=false\nIcon=application-x-executable\n")
initial=launcher_model.installed_entries()
visible={a.app_id:a for a in launcher_model.build_apps(initial)}
selected=shortcuts.default_ids(visible)
assert selected==ids,(selected,ids)
layout_path=Path(tokens.settings_path()).with_name("desktop-grid.json")
if args.mode=="old":
    layout_path.parent.mkdir(parents=True,exist_ok=True)
    desktop_grid._write(layout_path,[
        desktop_grid.Tile(0,("os.ming.app.files",)),
        desktop_grid.Tile(9,("os.ming.app.print","os.ming.app.monitor"),"我的维护工具"),
        desktop_grid.Tile(15,("os.ming.app.custom-unavailable",)),
    ])
    before=layout_path.read_bytes()
else:
    assert not layout_path.exists(),layout_path
Gtk.init()
window=Gtk.Window(title="Ming desktop folder acceptance",default_width=1024,default_height=768)
stage=Gtk.Overlay();stage.set_child(Gtk.Box());window.set_child(stage)
launched=[]
def launch(key):
    # This is the same non-primary-app callback used by Taskbar.present().
    assert catalog27.launch(grid.catalog.get(key)), key
    launched.append(key)
start=time.perf_counter_ns()
grid=DesktopGrid(window,stage,[(i,visible[i].name,lambda k=i:launch(k)) for i in ids],{}, {})
window.present()
grid.resize(1024,768)
grid.update_catalog(initial,redraw=True)
ctx=GLib.MainContext.default()
def wait(predicate,what,timeout=15):
    end=time.monotonic()+timeout
    while time.monotonic()<end:
        while ctx.pending():ctx.iteration(False)
        if predicate():return
        time.sleep(.005)
    raise AssertionError(what)
def shown(widget):
    return widget.get_mapped() and widget.get_width()>0 and widget.get_height()>0
def capture(name):
    subprocess.run(["import","-window","root",str(case/(name+".png"))],check=True,timeout=10)
def painted_window(wid,name):
    # Window mapping can precede GTK's first composited frame. Keep evidence
    # only after the actual client's pixels contain a nontrivial rendered UI.
    file=case/(name+".png")
    snap=subprocess.run(["import","-window",wid,str(file)],capture_output=True,timeout=10)
    if snap.returncode:return False
    count=subprocess.run(["identify","-format","%k",str(file)],capture_output=True,text=True,timeout=10)
    return count.returncode==0 and int(count.stdout.strip())>30

def real_window(title,cls):
    result=subprocess.run(["xdotool","search","--onlyvisible","--class",cls],capture_output=True,text=True)
    if result.returncode:return None
    for wid in result.stdout.split():
        got=subprocess.run(["xdotool","getwindowname",wid],capture_output=True,text=True)
        if got.returncode==0 and title in got.stdout:return wid
    return None
try:
    wait(lambda:all(shown(icon) for icon in grid.icons.values()) and bool(grid.icons),
         "desktop icons not initially mapped")
    elapsed=(time.perf_counter_ns()-start)/1e6
    if args.mode=="timing":
        print(json.dumps({"desktop_ready_ms":elapsed,"tiles":len(grid.layout.tiles)},ensure_ascii=False),flush=True)
    elif args.mode=="old":
        assert layout_path.read_bytes()==before
        assert [(t.slot,t.name,t.apps) for t in grid.layout.tiles]==[
            (0,"",("os.ming.app.files",)),
            (9,"我的维护工具",("os.ming.app.print","os.ming.app.monitor")),
            (15,"",("os.ming.app.custom-unavailable",))]
        assert not grid.layout.containing("os.ming.app.updates")
        capture("06-old-layout")
        print(json.dumps({"old_layout_bytes_unchanged":True,"ready_ms":elapsed}),flush=True)
    else:
        expected={
            "文件与设备":("ming-archive","ming-backup","ming-migrate","ming-share","ming-print"),
            "系统工具":("ming-monitor","ming-checksum","ming-updates","ming-compat","ming-terminal")}
        assert len(grid.layout.tiles)==19
        assert sum(len(t.apps) for t in grid.layout.tiles)==27
        group={t.name:t for t in grid.layout.tiles if t.folder}
        assert set(group)==set(expected)
        capture("01-fresh-full-27-to-19")
        for n,(name,members) in enumerate(expected.items(),2):
            tile=group[name]
            group_ids=tuple(shortcuts.app_id(s+".desktop") for s in members)
            assert tile.apps==group_ids
            for j,(stem,key) in enumerate(zip(members,group_ids)):
                # Activate the same GTK Button signal as a mouse click.
                grid.icons[tile.apps[0]].emit("clicked")
                wait(lambda:grid.folder==tile and set(grid.members)==set(group_ids)
                     and all(shown(w) for w in grid.members.values()),name+" folder children")
                if j==0:capture("0%d-folder"%n)
                grid.members[key].emit("clicked")
                wait(lambda:key in launched and grid.folder is None,"activation "+key)
                if stem in real:
                    title,cls=real[stem]
                    wait(lambda:real_window(title,cls),"real app did not open: "+stem)
                    wid=real_window(title,cls)
                    wait(lambda:painted_window(wid,"0%d-real-%s"%(4 if stem=="ming-migrate" else 5,stem)),
                         "real app frame not yet painted: "+stem)
                    pid=int(subprocess.check_output(["xdotool","getwindowpid",wid],text=True).strip())
                    proc=Path("/proc")/str(pid)
                    command=(proc/"cmdline").read_bytes()
                    assert proc.stat().st_uid==os.getuid() and (
                        b"ming-backup" in command or b"ming-checksum" in command),command
                    os.kill(pid,signal.SIGTERM)
                    wait(lambda:real_window(title,cls) is None,"real app did not close")
                else:
                    wait(lambda:(case/("launch-"+stem)).is_file(),"launcher receipt "+stem)
        assert len(launched)==10 and len(set(launched))==10
        assert not layout_path.exists(),"opening apps rewrote layout"
        print(json.dumps({"passed":True,"default_apps":27,"visible_tiles":19,
             "group_launches":len(launched),"actual_app_windows":2,"fixture_launch_receipts":8,
             "ready_ms":elapsed},ensure_ascii=False),flush=True)
finally:
    window.close()
