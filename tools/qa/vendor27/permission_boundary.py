"""Prove the installed Tencent Meeting launcher is an ordinary desktop entry.

Executed only in the marked, isolated release KVM before opening this vendor.
Read only the synthetic package, the selected permission controls and the
specific process later associated with a package-owned visible window.
"""
import hashlib
import os
from pathlib import Path
import re
import runpy
import time

DESKTOP = "wemeetapp.desktop"
SOURCE = Path("/usr/local/bin/ming-permissions")
SCREEN = Path("/home/mingtester/.cache/meeting-permissions27.png")
DATA = dict(app_id="wemeetapp", package="wemeet", desktop=DESKTOP, kind="ordinary",
            from_system_deb=True, flatpak_launcher=False, control_count=0,
            limit_visible=True, real_login=False, device_capture=False)
STAGES = ("resource", "entry", "panel", "picker", "selected", "captured", "ordinary")


def require(condition, reason="privacy-boundary"):
    if not condition:
        raise RuntimeError(reason)


def capture_size(w, h, depth):
    # The X11 compositor can assign a real GTK RGBA window a depth of
    # 32 even when the root uses 24. Both have four bytes per pixel here.
    require(400 <= w <= 1280 and 320 <= h <= 800 and depth in (24, 32), "scope-size")
    return 4*w*h


def widgets(node):
    yield node
    item=node.get_first_child()
    while item:
        yield from widgets(item)
        item=item.get_next_sibling()


def read_window(center):
    # An XID-specific read, only from the mapped permission window. Never
    # capture the root, another window, login screen or any authorization UI.
    import gi
    gi.require_version("GdkX11","4.0")
    from gi.repository import GdkX11
    from Xlib import X,display
    from PIL import Image
    require(center.get_mapped() and center.is_active() and not center.get_visible_dialog(), 'scope-focus')
    surface=center.get_surface()
    require(isinstance(surface,GdkX11.X11Surface), 'scope-surface')
    xid=surface.get_xid()
    conn=display.Display()
    try:
        win=conn.create_resource_object("window",xid)
        prop=win.get_full_property(conn.intern_atom("_NET_WM_PID"),X.AnyPropertyType)
        require(prop is not None and list(prop.value)==[os.getpid()], 'scope-pid')
        geometry=win.get_geometry()
        w,h=geometry.width,geometry.height
        size=capture_size(w,h,geometry.depth)
        frame=win.get_image(0,0,w,h,X.ZPixmap,0xffffffff)
        require(frame and len(frame.data)==size, "scope-pixels")
        image=Image.frombytes("RGB",(w,h),frame.data,"raw","BGRX")
        require(image.convert("L").entropy()>0.1, "scope-empty")
        with SCREEN.open("xb") as out:
            image.save(out,format="PNG")
        return hashlib.sha256(SCREEN.read_bytes()).hexdigest()
    finally:
        conn.close()


class Boundary:
    def __init__(self, app, owned):
        import gi
        gi.require_version("Gtk","4.0")
        gi.require_version("Adw","1")
        from gi.repository import Gio
        require(os.getuid()==os.geteuid()>=1000 and Path.home()==SCREEN.parents[1]
                and Path("/sys/class/dmi/id/product_name").read_text().strip()=="MingQAVendor"
                and not Path("/run/live/medium").exists() and not os.path.lexists(SCREEN), 'scope-guard')
        self.stage="entry"
        path=Path("/usr/share/applications")/DESKTOP
        entry=Gio.DesktopAppInfo.new(DESKTOP)
        require(entry and entry.should_show(), "scope-hidden")
        require(entry.get_filename()==str(path) and str(path) in owned, "scope-entry")
        real=path.resolve(strict=True)
        require((real==path or (str(real).startswith("/opt/wemeet/") and str(real) in owned))
                and real.is_file() and real.stat().st_uid==0 and not real.stat().st_mode & 0o022, "scope-target")
        require(not entry.get_string("X-Flatpak")
                and "flatpak" not in (entry.get_executable() or "").lower(), "scope-flatpak")
        self.display_name=entry.get_display_name()
        self.launch_sha=hashlib.sha256(path.read_bytes()).hexdigest()
        self.stage="panel"
        panel=runpy.run_path(str(SOURCE),run_name="ming_qa_vendor_privacy")
        self.center=panel["Center"](app)
        self.center.present()
        self.stage="picker"
        self.selection=None
        self.ready=None

    def tick(self):
        from gi.repository import Adw,Gtk
        center=self.center
        if not center.get_mapped() or not center.box.get_sensitive() or not center.body.get_first_child():
            return None
        if self.selection is None:
            matches=[(index,row) for index,row in enumerate(center.entries) if row[1]=="wemeetapp"]
            require(len(matches)==1, "scope-membership")
            require(matches[0][1]==("ordinary","wemeetapp",self.display_name), "scope-kind")
            self.selection=matches[0][1]
            center.picker.set_selected(matches[0][0])
            self.stage="selected"
            return None
        if center.selected!=self.selection or not center.is_active():
            return None
        elements=list(widgets(center.body))
        rows=[w for w in elements if isinstance(w,Adw.ActionRow) and w.get_mapped()
              and w.get_title()==self.display_name and "不能单独阻止" in (w.get_subtitle() or "")
              and "无法监控" in w.get_subtitle()]
        if not rows:
            return None
        require(len(rows)==1 and not any(isinstance(w,(Gtk.DropDown,Gtk.Switch,Gtk.CheckButton,Gtk.ToggleButton))
                                         for w in elements), "scope-controls")
        require(not any(isinstance(w,Gtk.Button) and w.get_label() in ("拒绝","允许","撤回","恢复询问")
                        for w in elements), 'scope-button')
        if self.ready is None:
            self.ready=time.monotonic()
            return None
        if time.monotonic()-self.ready<.6:
            return None
        digest=read_window(center)
        self.stage="captured"
        center.close()
        return dict(DATA,entry_sha256=self.launch_sha,window_sha256=digest)


def package_window(pid, owned):
    uid=os.getuid()
    require(str(pid).isdigit() and 1000<=uid==os.geteuid())
    proc=Path("/proc")/str(pid)
    target=os.readlink(proc/"exe")
    require(proc.stat().st_uid==uid and target in owned and target.startswith("/opt/wemeet/")
            and Path(target).resolve(strict=True)==Path(target))
    return dict(executable=target,package_window=True,shared_mount_namespace=(
        os.stat("/proc/self/ns/mnt").st_ino==os.stat(proc/"ns/mnt").st_ino))


def checked(row):
    require(type(row) is dict and set(row)==set(DATA)|{"entry_sha256","window_sha256","launches"})
    require(all(type(row[k]) is type(v) and row[k]==v for k,v in DATA.items()))
    require(all(re.fullmatch("[a-f0-9]{64}",row[k]) for k in ("entry_sha256","window_sha256")))
    require(type(row["launches"]) is list and len(row["launches"])==2)
    for app in row["launches"]:
        require(type(app) is dict and set(app)=={"executable","package_window","shared_mount_namespace"}
                and app["package_window"] is True and type(app["shared_mount_namespace"]) is bool
                and re.fullmatch(r"/opt/wemeet/[A-Za-z0-9_.+-]+(?:/[A-Za-z0-9_.+-]+)*",app["executable"])
                and not set(Path(app["executable"]).parts) & {".",".."})
    return row
