"""Native Ming Files actions in a single, marked, offline installed guest."""
import hashlib
import json
import os
from pathlib import Path
import pwd
import runpy
import stat
import subprocess
import sys
import time

HOME = Path("/home/ming")
WORK = HOME/".cache/storage-check"
QA = Path("/usr/lib/ming-os")
READY = Path("/run/ming-gui-storage")
FILES = Path("/usr/local/bin/ming-files")
TEXT = b"Ming storage synthetic data - original content\r\n"
EVENTS = ("desktop", "detach", "attach", "rejoined", "locked", "dirty", "ntfs", "vfat", "editor", "back", "exfat", "sata", "done")


def check(condition):
    if not condition:
        raise RuntimeError("storage GUI assertion")


def guard():
    dmi = Path("/sys/class/dmi/id")
    check(sys.flags.isolated and sys.dont_write_bytecode
          and (dmi/"sys_vendor").read_text().strip()=="QEMU"
          and (dmi/"product_name").read_text().strip()=="MingQAStorage"
          and os.listdir("/sys/class/net")==["lo"] and not Path("/run/live/medium").exists()
          and Path("/etc/ming-ota-slot").read_text().strip()=="A")
    # Only the root helper may read the DMI serial. The desktop waits for
    # its private, root-owned /run witness before interacting with any GUI.
    if os.geteuid()==0:
        check((dmi/"product_serial").read_text().strip()=="returned")
    else:
        check(os.geteuid()==1000)
    config = QA/"qa-fixture.json"
    for path in (config, FILES, QA/"storage-gui.py"):
        check(path.resolve(strict=True)==path and path.is_file() and path.stat().st_uid == 0
              and not path.stat().st_mode & 0o022)
    build = json.loads(Path("/etc/ming-os-build.json").read_bytes())
    fixture = json.loads(config.read_bytes())
    check(build["version"] == fixture["version"] in ("27.0.1", "27.0.2") and build["profile"] == "release-candidate"
          and build["build_id"] == fixture["build"] and build["source_commit"] == fixture["commit"]
          and fixture["files"] is True)


def setup(user, mark):
    """Only a synthetic SATA sample and read-only NVMe pre-mount. No authorization policy change."""
    guard()
    check(os.getuid() == os.geteuid() == 0 and user.pw_uid == 1000 and user.pw_name == "ming")
    sata = Path("/mnt/rejoined")
    check(sata.is_mount() and set(os.listdir(sata)) <= {"lost+found"})
    with (sata/"Evidence.txt").open("xb") as stream:
        stream.write(TEXT)
        os.fchmod(stream.fileno(), 0o444)
        stream.flush()
        os.fsync(stream.fileno())
    # The NVMe is entirely read-only at QEMU level. Never mount an unknown
    # partition or request authentication for a system-disk UDisks action.
    disk = Path("/sys/class/block/nvme0n1")
    part = Path("/dev/nvme0n1p1")
    limit = time.monotonic()+25
    while not part.exists() and time.monotonic() < limit:
        time.sleep(.2)
    mark("nvme")
    check(part.is_block_device() and part.resolve(strict=True)==part)
    check(int((disk/"size").read_text())*512==216*1024**2)
    check((disk/"device/serial").read_text().strip()=="ExTest")
    flags=(disk/"ro").read_text().strip()
    check(flags in ("0","1"))
    mark("nsro" if flags=="1" else "nsrw")
    # QEMU's read-only image can still present a writable namespace to
    # Linux. Accept only a byte-exact, known synthetic image. No host block
    # device, namespace flag, filesystem or partition is changed here.
    synthetic=Path("/dev/nvme0n1")
    check(synthetic.is_block_device() and synthetic.resolve(strict=True)==synthetic)
    dev=synthetic.stat().st_rdev
    check(Path("/sys/dev/block",f"{os.major(dev)}:{os.minor(dev)}").resolve(strict=True)==disk.resolve(strict=True))
    wanted=json.loads((QA/"qa-fixture.json").read_bytes())["legacy_sha256"]
    with synthetic.open("rb") as fp:
        check(os.fstat(fp.fileno()).st_rdev==dev and hashlib.file_digest(fp,"sha256").hexdigest()==wanted)
    mark("hashok")
    actual = os.stat(part).st_rdev
    node = Path("/sys/dev/block", f"{os.major(actual)}:{os.minor(actual)}").resolve(strict=True)
    check(node.parent == disk.resolve(strict=True) and (node/"partition").read_text().strip()=="1"
          and int((node/"size").read_text())*512==64*1024**2 and int((node/"start").read_text())==2048)
    check(subprocess.check_output(["blkid","-p","-s","TYPE","-o","value",part],timeout=5).strip()==b"exfat")
    point = Path("/mnt/QAArchive")
    point.mkdir()
    opts = f"ro,nodev,nosuid,noexec,nosymfollow,uid={user.pw_uid},gid={user.pw_gid},fmask=0177,dmask=0077"
    subprocess.run(["mount","-t","exfat","-o",opts,part,point],check=True,timeout=15)
    check(point.stat().st_dev == actual and os.statvfs(point).f_flag & os.ST_RDONLY)
    check((point/"Evidence.txt").read_bytes()==TEXT)
    with READY.open("xb") as receipt:
        receipt.write(b"returned\n")
        os.fchmod(receipt.fileno(),0o644)
    mark("ready")
    # This root relay never reads a guest-supplied command, path or message.
    # It only reports the existence of fixed, empty progress markers.
    deadline = time.monotonic()+295
    for event in EVENTS:
        while time.monotonic() < deadline:
            for key in (event, "failed"):
                marker = WORK/key
                if not os.path.lexists(marker):
                    continue
                info = marker.lstat()
                check(marker.resolve(strict=True)==marker and info.st_uid==user.pw_uid
                      and stat.S_ISREG(info.st_mode) and not info.st_size and info.st_nlink==1)
                mark(key)
                if key=="failed":
                    return
                break
            else:
                time.sleep(.12)
                continue
            break
        else:
            mark("failed")
            return


def until(predicate, seconds=20):
    from gi.repository import GLib
    end = time.monotonic()+seconds
    context = GLib.MainContext.default()
    while time.monotonic() < end:
        for _ in range(20):
            if not context.pending():
                break
            context.iteration(False)
        result = predicate()
        if result:
            return result
        time.sleep(.03)
    raise TimeoutError("missing GUI observation")


def settle(delay):
    end = time.monotonic()+delay
    until(lambda: time.monotonic() >= end, delay+4)


def signal(name):
    check(name in (*EVENTS, "failed"))
    (WORK/name).touch(mode=0o600, exist_ok=False)
    settle(1.7)


def desktop():
    from gi.repository import Gio
    import ab_guest
    screen = ab_guest.Screen()
    entry = Gio.DesktopAppInfo.new("ming-files.desktop")
    check(entry and entry.get_filename()=="/usr/share/applications/ming-files.desktop"
          and entry.get_executable() in ("ming-files", str(FILES)))
    prior = screen.ids(screen.root, "CLIENT_LIST")
    check(entry.launch([], None))
    win, proc = until(lambda:screen.find("files", prior))
    until(lambda:screen.active(win) and ab_guest.painted(screen.pixels(win)))
    check(proc.is_running() and ab_guest.owns("files", proc.cmdline()))
    signal("desktop")
    check(screen.active(win) and screen.display.intern_atom("WM_DELETE_WINDOW") in (win.get_wm_protocols() or []))
    ab_guest.run_command("/usr/bin/wmctrl", "-ic", hex(win.id))
    until(lambda:win.id not in screen.ids(screen.root, "CLIENT_LIST"))


def descendants(widget):
    yield widget
    child = widget.get_first_child()
    while child:
        yield from descendants(child)
        child = child.get_next_sibling()


def labels(widget):
    from gi.repository import Gtk
    return [child.get_text() for child in descendants(widget) if isinstance(child, Gtk.Label) and child.get_mapped()]


def dialog(win, volume, accept):
    from gi.repository import Adw, Gtk
    def find():
        for item in Gtk.Window.list_toplevels():
            if isinstance(item, Adw.MessageDialog) and item.get_transient_for()==win and item.get_mapped():
                return item
    prompt = until(find)
    check(prompt.get_heading()=="只读打开此分区？" and volume["path"] in prompt.get_body()
          and volume["reason"] in prompt.get_body() and prompt.get_response_label("open")=="只读打开"
          and prompt.get_default_response()=="cancel")
    if not accept:
        check("未确认" in prompt.get_body())
        signal("dirty")
    key = "open" if accept else "cancel"
    label = prompt.get_response_label(key)
    button, = [child for child in descendants(prompt) if isinstance(child, Gtk.Button) and
               child.get_mapped() and (child.get_label()==label or label in labels(child))]
    check(button.get_sensitive())
    button.emit("clicked")
    until(lambda:not prompt.get_mapped())


def row_for(win, name):
    if win._disk_loading or win._disk_again or not win._disk_snapshot:
        return None
    row = win.sidebar.get_first_child()
    while row:
        item = getattr(row, "disk_entry", None)
        if item and item["path"]==name:
            return row
        row = row.get_next_sibling()
    return None


def activate(win, name, disks):
    def selected():
        row = row_for(win,name)
        if row and not win.pending_query and win.operation_token is None and win.is_active():
            return row
    row = until(selected)
    check(row.get_activatable() and row.grab_focus())
    settle(.35)
    row = until(selected)
    item = row.disk_entry
    check(disks.sidebar_title(item) in labels(row) and item["reason"] in row.get_tooltip_text())
    row.emit("activate")
    return item


HANDLERS = {
    "org.gnome.TextEditor.desktop": ("gnome-text-editor",),
    "libreoffice-writer.desktop": ("soffice.bin",),
    "firefox-esr.desktop": ("firefox-esr",),
    "ming-browser.desktop": ("firefox-esr",),
}


def open_text(win, sample):
    """Double-click the actual displayed file label. Never launch a chosen reader ourselves."""
    from gi.repository import Gio
    import ab_guest
    from Xlib import X

    file = Gio.File.new_for_path(str(sample))
    def association():
        app = file.query_default_handler(None)
        check(app and app.get_id() in HANDLERS)
        desktop = Path(app.get_filename())
        check(desktop.parent == Path("/usr/share/applications") and desktop.name == app.get_id()
              and desktop.resolve(strict=True).stat().st_uid == 0)
        return app.get_id()

    handler = association()
    check(os.statvfs(sample).f_flag & os.ST_RDONLY and sample.read_bytes() == TEXT)
    before = win.model.current_uri
    def label():
        rows = [widget for widget in descendants(win) if widget.get_mapped()
                and getattr(widget,"file_object",None) and getattr(widget,"name_label",None)
                and widget.file_object.item.uri == sample.as_uri() and not widget.file_object.item.is_directory
                and widget.name_label.get_text() == "Evidence.txt"]
        if len(rows) == 1 and not win.pending_query and win.is_active():
            return rows[0].name_label
    item = until(label)
    ok, box = item.compute_bounds(win)
    screen = ab_guest.Screen()
    old = screen.ids(screen.root,"CLIENT_LIST")
    xid = win.get_surface().get_xid()
    check(ok and screen.ids(screen.root,"ACTIVE_WINDOW")==[xid] and xid in old)
    left = box.get_x()+min(32,box.get_width()/2)
    top = box.get_y()+box.get_height()/2
    check(195 < left < win.get_width() and 55 < top < win.get_height())
    ab_guest.run_command("/usr/bin/xdotool","mousemove","--window",str(xid),str(int(left)),str(int(top)))
    settle(.35)
    check(screen.ids(screen.root,"ACTIVE_WINDOW")==[xid] and item.get_mapped()
          and item.get_text()=="Evidence.txt" and win.model.current_uri==before)
    ab_guest.run_command("/usr/bin/xdotool","click","--repeat","2","--delay","110","1")

    # Reading a read-only file through the desktop association may leave focus
    # on a transient that has just closed. Bind the *document* X client to
    # the real same-user Writer process through XRes, not the modal's focus.
    from owner_guest import peer_status
    import psutil
    from Xlib import error as xerror
    check(handler=="libreoffice-writer.desktop")
    def launched():
        writers = []
        for process in psutil.process_iter(["pid","uids","name"]):
            try:
                if not process.info["uids"] or process.info["uids"].real!=os.getuid():
                    continue
                if process.exe() and Path(process.exe()).resolve()==Path("/usr/lib/libreoffice/program/soffice.bin"):
                    writers.append(process.pid)
            except (OSError,psutil.Error):
                continue
        if not writers:
            return None
        matches=subprocess.run(["/usr/bin/xdotool","search","--onlyvisible","--name","Evidence[.]txt"],
                               stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,timeout=3)
        found=set(screen.ids(screen.root,"CLIENT_LIST"))
        if matches.returncode==0:
            found.update(int(v) for v in matches.stdout.splitlines() if v.isdigit())
        for ident in found:
            if ident in old:
                continue
            current=screen.display.create_resource_object("window",ident)
            try:
                if current.get_attributes().map_state!=X.IsViewable:
                    continue
                prop=current.get_full_property(screen.display.intern_atom("_NET_WM_NAME"),0)
                title=bytes(prop.value).decode("utf-8",errors="replace") if prop else ""
                if "Evidence.txt" not in "".join(title.split()):
                    result=subprocess.run(["/usr/bin/xdotool","getwindowname",str(ident)],
                                          stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,timeout=3)
                    if result.returncode or b"Evidence.txt" not in b"".join(result.stdout.split()):
                        continue
                geometry=current.get_geometry()
                if geometry.width<900 or geometry.height<560:
                    continue
                for pid in writers:
                    if (peer_status(ident,pid)=="verified" or screen.ids(current,"WM_PID")==[pid]) and ab_guest.process(pid):
                        return current
            except (OSError,psutil.Error,xerror.XError):
                continue
    reader=until(launched,30)
    # The first-run overlay is closed on the host only when it has been
    # positively identified over our test document.
    settle(4)
    ab_guest.run_command("/usr/bin/xdotool","mousemove","1180","655")
    settle(.9)
    check(launched()==reader and ab_guest.painted(screen.pixels(reader)))
    signal("editor")
    until(lambda:reader.id not in screen.ids(screen.root,"CLIENT_LIST"),25)
    if not win.is_active():
        win.present()
    until(lambda:win.is_active() and screen.ids(screen.root,"ACTIVE_WINDOW")==[xid])
    check(before==win.model.current_uri and association()==handler and label() and sample.read_bytes()==TEXT)
    signal("back")
    return handler


def files():
    # Second launch uses the shipped application itself in this GI process,
    # without altering any application callbacks, drives, styles or policies.
    ns = runpy.run_path(str(FILES), run_name="ming_qa_storage_files")
    disks = ns["DISKS"]
    instance = ns["MingFilesApplication"](new_window=True)
    check(instance.register(None) and not instance.get_is_remote())
    instance.activate()
    win = until(instance.get_active_window)
    until(lambda:win.get_mapped() and win._disk_snapshot and not win._disk_loading)
    def usb():
        snap = win._disk_snapshot
        if not snap or win._disk_loading:
            return []
        return [disk for disk in snap.disks if disk["size"]==128*1024**2 and disk["transport"]=="usb"]
    old, = until(usb)
    until(lambda:row_for(win, old["path"]+"1") and row_for(win,old["path"]+"2"))
    old_seq = win._disk_snapshot.identity[old["path"]+"1"][0]
    check(old["removable"] and old_seq)
    if json.loads((QA/"qa-fixture.json").read_bytes())["version"] == "27.0.2":
        parts = [v for v in win._disk_snapshot.volumes if v["disk"] == old["path"]]
        check(len(parts) == 5 and not any(v["mountpoint"] for v in parts))
    signal("detach")
    until(lambda:win._disk_snapshot and not win._disk_loading and not usb() and
          row_for(win,old["path"]+"1") is None)
    signal("attach")
    disk, = until(usb)
    path = disk["path"]
    until(lambda:row_for(win,path+"1") and row_for(win,path+"2"))
    check(win._disk_snapshot.identity[path+"1"][0] != old_seq and disk["removable"])
    check((Path("/sys/class/block")/Path(path).name/"ro").read_text().strip()=="1")
    signal("rejoined")
    lock = activate(win,"/dev/nvme0n1p4",disks)
    check(lock["state"]=="encrypted" and lock["filesystem"]=="bitlocker" and not lock["can_mount"])
    until(lambda:any("加密卷" in text for text in labels(win)), 3)
    signal("locked")
    for part in ("2", "3"):
        item = until(lambda:row_for(win,"/dev/nvme0n1p"+part)).disk_entry
        check(item["filesystem"]=="ntfs" and item["state"]=="available" and not item["mountpoint"]
              and "未确认" in item["reason"])
    dirty = activate(win,"/dev/nvme0n1p3",disks)
    dialog(win, dirty, False)
    mount, = [v for v in win._disk_snapshot.volumes if v["mountpoint"]=="/mnt/rejoined"]
    check(mount["filesystem"]=="ext4" and any(d["path"] == mount["disk"] and
          d["transport"] in ("ata","sata") for d in win._disk_snapshot.disks))
    for tag, node in (("ntfs", path+"1"), ("vfat", path+"2"), ("exfat","/dev/nvme0n1p1"), ("sata",mount["path"])):
        item = activate(win, node, disks)
        if tag in ("ntfs", "vfat"):
            check(item["can_mount"] and not item["mountpoint"])
            dialog(win, item, True)
        def opened():
            row = row_for(win, node)
            if not row or win.pending_query or win.operation_token:
                return
            location = row.disk_entry["mountpoint"]
            if (location and win.model.current_uri==Path(location).as_uri() and
                    "Evidence.txt" in labels(win) and Path(location) in win._disk_guards):
                return row
        row = until(opened, 36)
        current = row.disk_entry
        point = Path(current["mountpoint"])
        check(current["filesystem"]==("ext4" if tag=="sata" else tag))
        if tag!="sata":
            check(current["state"]=="readonly" and point in win._readonly_points
                  and os.statvfs(point).f_flag & os.ST_RDONLY)
        if tag=="ntfs":
            check("检测到休眠文件头" in current["reason"])
            check(current["reason"] in row.get_tooltip_text())
            # A completed mount rebuilds and scrolls the sidebar. Move the
            # actual scroller before taking coordinates; repeatedly resolve
            # the device row rather than retaining its pre-refresh widget.
            from gi.repository import Gtk
            def visible():
                target = row_for(win,node)
                if not target or not win.is_active() or not target.get_mapped():
                    return
                pane = win.sidebar.get_ancestor(Gtk.ScrolledWindow)
                ok, rect = target.compute_bounds(win)
                sized, area = pane.compute_bounds(win)
                if not ok or not sized or rect.get_height()<10 or area.get_height()<100:
                    return
                y = rect.get_y()+rect.get_height()/2
                middle = area.get_y()+area.get_height()/2
                if y < area.get_y()+15 or y > area.get_y()+area.get_height()-15:
                    adj=pane.get_vadjustment()
                    adj.set_value(max(adj.get_lower(),min(adj.get_upper()-adj.get_page_size(),
                                                          adj.get_value()+y-middle)))
                    return
                picked=win.pick(rect.get_x()+42, y, Gtk.PickFlags.DEFAULT)
                if picked and (picked==target or picked.is_ancestor(target)):
                    return target,rect
            row,rect=until(visible,8)
            check(row.disk_entry["path"]==node and "检测到休眠文件头" in row.get_tooltip_text()
                  and win.is_active() and 0<rect.get_y()+rect.get_height()/2<win.get_height())
            subprocess.run(["/usr/bin/xdotool", "mousemove", "--window", str(win.get_surface().get_xid()),
                            str(int(rect.get_x()+42)), str(int(rect.get_y()+rect.get_height()/2))],
                           check=True, timeout=4)
            settle(1.2)
        sample = point/"Evidence.txt"
        check(sample.resolve(strict=True)==sample and sample.is_file() and sample.stat().st_dev==point.stat().st_dev
              and sample.read_bytes()==TEXT)
        if tag=="vfat":
            check((point/"Documents/Evidence.txt").read_bytes()==TEXT)
        signal(tag)
        if tag=="vfat":
            handler = open_text(win, sample)
    win.close()
    until(lambda:not win.get_mapped())
    return dict(passed=True, files_desktop=True, handler=handler, row_double_click=True,
                association_unchanged=True, returned_to_files=True, ntfs=True, vfat=True, exfat=True, ext4=True, hotplug=True,
                sata=True, bitlocker=True, hibernation=True, dirty_unmounted_unknown=True,
                readonly_mount_dialogs=2, nvme_exfat_premounted_readonly=True,
                content_sha256=hashlib.sha256(TEXT).hexdigest())


def main():
    guard()
    check(os.getuid()==os.geteuid()==1000 and pwd.getpwuid(1000).pw_name=="ming"
          and HOME==Path.home()==HOME.resolve(strict=True) and WORK.parent.resolve()==WORK.parent)
    os.umask(0o077)
    WORK.mkdir(mode=0o700)
    try:
        sys.path.insert(0, str(QA))
        import gi
        gi.require_version("Gtk", "4.0")
        gi.require_version("Adw", "1")
        gi.require_version("GdkX11", "4.0")
        from gi.repository import Adw, GdkX11
        Adw.init()
        until(lambda:READY.is_file() and not READY.stat().st_uid, 45)
        check(READY.resolve(strict=True)==READY and READY.stat().st_nlink==1 and
              READY.stat().st_mode & 0o777 == 0o644 and READY.read_bytes()==b"returned\n")
        settle(8)
        census = subprocess.check_output(["/usr/local/bin/ming-storage-plan","inventory"], timeout=15)
        check(0 < len(census) <= 65536)
        with (WORK/"inventory.json").open("xb") as output:
            output.write(census)
        desktop()
        report = files()
        with (WORK/"result.json").open("x") as stream:
            json.dump(report, stream)
            stream.flush()
            os.fsync(stream.fileno())
        signal("done")
    except Exception as error:
        import traceback
        line = [f.lineno for f in traceback.extract_tb(error.__traceback__) if f.filename==__file__]
        with (WORK/"error.json").open("x") as out:
            json.dump(dict(line=line[-4:]),out)
        (WORK/"failed").touch(mode=0o600,exist_ok=False)
        # Give the host a bounded chance to capture the last synthetic
        # file-manager scene before process teardown removes its surfaces.
        time.sleep(2.0)
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
