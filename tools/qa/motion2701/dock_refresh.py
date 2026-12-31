"""Identical GTK taskbar workloads on candidate 23 and 27.0.1. Test directory only."""
import hashlib
import json
import os
from pathlib import Path
import statistics
import sys
from time import perf_counter_ns,process_time_ns
from types import SimpleNamespace
from unittest.mock import Mock

if not (__debug__ and sys.flags.isolated and Path('/.dockerenv').is_file()
        and os.getuid()!=0 and os.environ.get('MING_DISPOSABLE_MOTION')=='1'
        and os.environ.get('GSK_RENDERER')=='cairo' and os.environ['DISPLAY'].startswith(':')):
    raise SystemExit("requires isolated software desktop")
import gi
gi.require_version("Gtk","4.0")
from gi.repository import Gio,GLib,Gtk,Gdk
from Xlib import display,X
from PIL import Image,ImageChops
src=Path(sys.argv[1]).resolve()
mode,layout=sys.argv[2:]
assert mode in ('before','after') and layout in ('split','classic','unified')
sys.path.insert(0,str(src/'desktop/shell'))
from ming_shell import dock_model,taskbar27,notify_model,status_model,desktop

def pump(ms=22):
    loop=GLib.MainLoop()
    GLib.timeout_add(ms,loop.quit)
    loop.run()

def mem():
    data=dict(x.split(':',1) for x in Path('/proc/self/smaps_rollup').read_text().splitlines() if ':' in x)
    return {k:int(data[k].split()[0]) for k in ('Pss','Rss','Private_Dirty')}

def stats(times):
    return dict(median_us=round(statistics.median(times),2),p95_us=round(sorted(times)[94],2))

def main():
    Gtk.init()
    app=Gtk.Application(flags=Gio.ApplicationFlags.NON_UNIQUE)
    app.register(None)
    app.notifications=SimpleNamespace(model=notify_model.NotificationModel())
    app.shell_service=None
    app.apply_toggle_launcher=app.apply_show_launcher=app.apply_show_desktop=lambda:False
    bar=app.dock=taskbar27.Taskbar(app,None,{"dock":{"layout":layout}})
    bar.status.collector.dispatch=Mock(return_value=(True,"synthetic"))
    bar.status.collector.probe_session=lambda:None
    bar.status.collector._session_raw={"reachable":True,"methods":list(status_model.CONTRACT_SESSION_METHODS)}
    bus=display.Display()
    root=bus.screen().root
    targets=[root.create_window(0,0,24,24,0,X.CopyFromParent) for _ in range(10)]
    bus.sync()
    try:
        bar.present()
        pump(720)
        art=["tea","app-store","app-settings","app-files","app-terminal"]*2
        bar.art={"entry%d"%i:v for i,v in enumerate(art)}
        built=0
        original=bar._build_item
        def count(*args):
            nonlocal built
            built+=1
            return original(*args)
        bar._build_item=count
        bar.catalog_watch.close()
        def render(index):
            items=[dock_model.DockItem("entry%d"%i,name="测试应用%d"%i,running=True,index=i,
                       active=i==index,count=1,xids=[x.id],icon="accessories-text-editor")
                   for i,x in enumerate(targets)]
            bar._render(items)
            active=[i for i,b in enumerate(bar._buttons) if b.has_css_class("ming-dock-item-active")]
            assert active==[index] and bar._items[index].active and len(bar._buttons)==10
        render(0)
        pump(500)
        assert bar.plan.mode==layout
        def frame():
            # Snapshot from equivalent full allocations, outside CPU timing.
            # Wait for theme transitions, then repaint the panel so that a
            # partial Cairo clip cannot round edge pixels differently.
            pump(550)
            bar.window.queue_draw()
            for widget in bar._buttons:
                widget.queue_draw()
            pump(180)
            Gdk.Display.get_default().sync()
            x,y,w,h=bar.plan.middle
            raw=root.get_image(x,y,w,h,X.ZPixmap,0xffffff).data
            assert len(set(raw[::4]))>10
            return Image.frombytes("RGB",(w,h),raw,"raw","BGRX")
        # First presentation can use GTK's full-frame path; a recurring
        # focus change can have a smaller damage clip. Retain cold pixels
        # separately and compare two occurrences of the SAME transition.
        cold=frame()
        cold.save(Path.home().parent/"proof"/f"{layout}-{mode}-cold.png")
        render(9)
        pump(350)
        render(0)
        initial=frame()
        if mode=='after':
            icon=bus.intern_atom('_NET_WM_ICON_GEOMETRY')
            for w,b in zip(targets,bar._buttons):
                v=w.get_full_property(icon,X.AnyPropertyType)
                assert v and len(v.value)==4
                ok,box=b.compute_bounds(bar.window)
                x,y=bar.plan.surface[:2]
                assert ok and list(v.value)==[round(x+box.get_x()), round(y+box.get_y()),
                                              round(box.get_width()), round(box.get_height())]
        begin=mem()
        elapsed=[]
        reused=0
        start=process_time_ns()
        before=built
        for idx in range(1,101):
            last=bar._buttons[0]
            t=perf_counter_ns()
            render(idx%10)
            elapsed.append((perf_counter_ns()-t)/1000)
            reused+=int(last is bar._buttons[0])
            pump(350 if idx==99 else 22)
        cpu=(process_time_ns()-start)/1e6
        pump(350)
        final=frame()
        delta=ImageChops.difference(initial,final)
        for label,pixels in (("before",initial),("after",final)):
            pixels.save(Path.home().parent/"proof"/f"{layout}-{mode}-{label}.png")
        difference = [max(pixel) for pixel in delta.getdata()]
        stats_rgb = dict(exact=delta.getbbox() is None, changed=sum(x != 0 for x in difference),
                         max_abs=max(difference), total=len(difference), bounds=delta.getbbox())
        if mode=='after':
            assert reused==100 and built==before
        else:
            assert reused==0 and built-before==1000
        summary=dict(layout=layout,source=mode,render=stats(elapsed),process_cpu_ms=round(cpu,2),
                     recreated=built-before,updates=100,stable_first_button=reused,rgb=stats_rgb,
                     start_kib=begin,end_kib=mem(),frame_sha256=hashlib.sha256(initial.tobytes()).hexdigest(),
                     initial_presentation_sha256=hashlib.sha256(cold.tobytes()).hexdigest(),
                     warmup_updates=2)
        # This probe starts after the timed focus loop. Keep images alive
        # simultaneously as they would be on an open launcher and desktop.
        icons = [desktop.icon("tea", n) for n in (21,32,44,55)]
        paints = [item.get_paintable() for item in icons]
        assert all(isinstance(tex,Gdk.Texture) and tex.get_width()==tex.get_height()==512 for tex in paints)
        assert [item.get_pixel_size() for item in icons] == [21,32,44,55]
        unique = len({id(p) for p in paints})
        summary["tea_textures"] = unique
        tile = bar.status.tile_icons['network'][0]
        for active_tile in (True, False):
            bar.status._mark_tile('network',active_tile)
            loaded = tile.get_paintable()
            assert loaded is not None
            for _ in range(20):
                bar.status._mark_tile('network',active_tile)
                if mode=='after':
                    assert loaded is tile.get_paintable()
            assert bar.status.tiles['network'].has_css_class("on")==active_tile
        if mode=='after':
            assert unique==1
        targets.reverse()
        render(1)
        assert built-before==summary["recreated"]+10 and bar._items[0].xids==[targets[0].id]
        print("MING_DOCK_REPORT "+json.dumps(summary),flush=True)
        assert stats_rgb["exact"], (layout,mode,stats_rgb)
    finally:
        bar.stop()
        bus.close()

if __name__=="__main__":
    main()
