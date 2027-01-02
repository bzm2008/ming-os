#!/usr/bin/env python3
"""Real GTK4/X11 desktop grid and actual dpkg fixture, Debian CI only.
The fixture controller performs real dpkg install/update/removal as root.
It never runs the fixture launchers. This exercises the same unprivileged
receipt adapter used by Store, not the production polkit dialog.
Optional Wine/AppImage/Flatpak hooks are deliberately out of this candidate.
"""
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import gi
gi.require_version("Gtk","4.0")
gi.require_version("Gdk","4.0")
from gi.repository import Gtk,GLib
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from ming_shell import catalog27,desktop_grid,install_shortcuts as shortcuts,launcher_model
from ming_shell.desktop_grid_gtk import DesktopGrid

assert os.environ.get("MING_DISPOSABLE_X11")=="1" and os.getuid()!=0
home=Path.home()
case=home/"qa-shortcuts"
assert case.is_dir() and os.environ["XDG_CONFIG_HOME"]==str(case/"config")
ipc=Path("/tmp/ming-shortcuts-ci")
assert ipc.is_dir()
package="ming-qa-shortcut"
key="os.ming.app.qa-shortcut"
new_key="os.ming.app.qa-renamed"
data=Path(os.environ["XDG_DATA_HOME"])/"applications"
data.mkdir(parents=True)
desktop=home/"Desktop";desktop.mkdir()
keep=desktop/"用户文档.txt";keep.write_text("keep untouched")
for stem,name in (("ming-files","我的存储"),("ming-browser","若蘅浏览器"),
                  ("ming-store","应用商店"),("ming-assistant","铭荼"),
                  ("papyrus-workbench","Papyrus 文档工作台"),("ming-care","铭卫 · 电脑管家"),
                  ("ming-music","听岚音乐"),("ming-recorder","铭录工作台"),
                  ("ming-calculator","铭算计算器"),("papyrus-sca-account","内部账户"),
                  ("ming-print","打印扫描 · 铭印"),("ming-migrate","Windows 迁移助手"),
                  ("ming-monitor","铭察 · 任务管理器"),("ming-updates","更新中心")):
    (data/(stem+".desktop")).write_text(
        "[Desktop Entry]\nType=Application\nName="+name+"\nExec=/usr/bin/true\nIcon=application-x-executable\n")
initial=launcher_model.installed_entries()
visible={a.app_id:a for a in launcher_model.build_apps(initial)}
ids=shortcuts.default_ids(visible)
assert ids[:6]==("os.ming.app.files","os.ming.app.browser","os.ming.app.store","os.ming.app.assistant",
                  "papyrus-workbench","os.ming.app.care"),ids
assert "papyrus-sca-account" not in ids
Gtk.init()
window=Gtk.Window(title="Ming native shortcut acceptance",default_width=1024,default_height=768)
stage=Gtk.Overlay();stage.set_child(Gtk.Box());window.set_child(stage)
grid=DesktopGrid(window,stage,[(i,visible[i].name,lambda: None) for i in ids],{}, {})
window.present()
grid.resize(1024,768)
grid.update_catalog(initial,redraw=True)
watch=catalog27.Watch(lambda entries: grid.update_catalog(entries,redraw=True) if entries is not None else None)
ctx=GLib.MainContext.default()
def wait(predicate,description,timeout=12):
    deadline=time.monotonic()+timeout
    while time.monotonic()<deadline:
        while ctx.pending():ctx.iteration(False)
        if predicate():return
        time.sleep(.04)
    raise AssertionError(description)
def capture(name):
    wait(lambda: all(icon.get_width()>0 for icon in grid.icons.values()),"GTK layout not allocated")
    subprocess.run(["import","-window","root",str(case/(name+".png"))],check=True,timeout=10)
def root_action(phase):
    (case/("request-"+phase)).touch()
    wait(lambda:(ipc/("done-"+phase)).exists(),"root dpkg action missing: "+phase,25)
def receipt(action,local=False,failed=False):
    state=shortcuts.deb_state(package)
    assert state is not None
    if local:
        return {"ok":not failed,"action":"install","state":"installed" if not failed else "verification_failed",
                "installed":not failed,"launch_ready":not failed,"package":package,"version":state[1],"architecture":state[2]}
    return {"ok":not failed,"state":"succeeded" if not failed else "failed","action":action,
            "installed_state":{"installed":state[0],"version":state[1],"architecture":state[2]}}
def actual_install(phase,local=False):
    before=shortcuts.deb_state(package)
    assert before==(False,None,None),before
    root_action(phase)
    # The identical helper rejects a failed/unconfirmed operation first.
    assert not shortcuts.complete_deb(package,"install",before,receipt("install",local,True),local=local)
    return before
def visible_icon(k):
    return k in grid.icons and grid.icons[k].get_mapped() and grid.icons[k].get_width()>0
try:
    wait(lambda:visible_icon("papyrus-workbench") and visible_icon("os.ming.app.care"),
         "Papyrus/Ming Care absent in real GTK grid")
    capture("01-new-default")
    baseline=grid.layout.tiles
    assert all(t.slot==i for i,t in enumerate(baseline))
    groups={t.name:t for t in baseline if t.folder}
    for name, expected in (
            ("文件与设备", {"os.ming.app.print","os.ming.app.migrate"}),
            ("系统工具", {"os.ming.app.monitor","os.ming.app.updates"})):
        tile=groups[name]
        assert expected <= set(tile.apps), tile
        wait(lambda:visible_icon(tile.apps[0]), "default folder cover absent")
        grid.open_folder(tile)
        wait(lambda:all(k in grid.members and grid.members[k].get_mapped()
                        for k in expected), "default folder member absent")
        grid.close_folder()
    assert grid.layout.tiles == baseline
    # Catalog path after actual new install, no app or .desktop copied.
    before=actual_install("install")
    assert shortcuts.complete_deb(package,"install",before,receipt("install"))
    wait(lambda:visible_icon(key),"real GTK catalog installation did not pin")
    assert grid.layout.tiles[:len(baseline)]==baseline
    assert grid.layout.containing(key).slot==len(baseline)
    capture("02-auto-pin")
    # Owned update should replace the existing icon in-place.
    before=shortcuts.deb_state(package);root_action("rename")
    assert shortcuts.complete_deb(package,"update",before,receipt("update"))
    wait(lambda:visible_icon(new_key) and not grid.layout.containing(key),"owned update did not replace")
    assert grid.layout.containing(new_key).slot==len(baseline)
    # A user removal via real Grid UI callback cancels automatic ownership.
    grid.change("已移除快捷方式",grid.layout.unpin,(new_key,))
    assert not grid.layout.containing(new_key)
    before=shortcuts.deb_state(package);root_action("update")
    assert shortcuts.complete_deb(package,"update",before,receipt("update"))
    wait(lambda:not any(shortcuts.EVENT.fullmatch(p.name) for p in grid.install_shortcuts.directory.iterdir()),
         "update event not consumed")
    assert not grid.layout.containing(new_key)
    root_action("remove")
    assert shortcuts.complete_deb(package,"remove",None,receipt("remove"))
    # Real local-DEB success path.
    before=actual_install("local",local=True)
    assert shortcuts.complete_deb(package,"install",before,receipt("install",True),local=True)
    wait(lambda:visible_icon(key),"local DEB did not add actual GTK tile")
    capture("03-local-pin")
    root_action("remove-local")
    assert shortcuts.complete_deb(package,"remove",None,receipt("remove"))
    wait(lambda:not grid.layout.containing(key),"owned shortcut did not disappear on uninstall")
    # Opt-out remains meaningful, does not resurrect or create unrelated pins.
    grid.install_shortcuts.set_enabled(False)
    before=actual_install("optout",local=True)
    assert not shortcuts.complete_deb(package,"install",before,receipt("install",True),local=True)
    wait(lambda:key in grid.catalog,"real installed catalog didn't rescan")
    assert not grid.layout.containing(key)
    grid.install_shortcuts.set_enabled(True)
    # Existing manually pinned tile is not claimed and survives uninstall.
    grid.pin(key)
    wait(lambda:visible_icon(key),"manual grid tile not mapped")
    root_action("remove-manual")
    assert shortcuts.complete_deb(package,"remove",None,receipt("remove"))
    wait(lambda:key not in grid.catalog,"real removed catalog didn't rescan")
    assert grid.layout.containing(key)
    assert grid.title(key)=="应用不可用"
    capture("04-manual-preserved")
    # Existing layouts never reset or re-seed defaults.
    persisted=desktop_grid.Layout(ids,grid.layout.path)
    assert persisted.tiles==grid.layout.tiles
    assert list(desktop.iterdir())==[keep] and keep.read_text()=="keep untouched"
    assert not (home/"unexpected-execution").exists()
    print(json.dumps({"passed":True,"default_ids":ids,"actual_dpkg_phases":8,
                      "gtk_native_grid":True,"desktop_files_unchanged":True,
                      "launcher_never_executed":True,"unmodified_existing_layout":True},ensure_ascii=False),flush=True)
finally:
    watch.close();window.close()
