"""A read-only view of the same volumes in the installer and first-run guide."""
import json
import re
import subprocess
import threading


def disk_rows(data):
    if data.get("schema") != 1 or data.get("error"):
        raise ValueError("inventory unavailable")
    rows = []
    for disk in data["disks"]:
        name = disk["path"]
        if not re.fullmatch(r"/dev/[A-Za-z0-9]+", name):
            raise ValueError("invalid disk name")
        bus = disk["transport"].upper()
        if bus == "UNKNOWN":
            bus = "接口未知"
        table = disk["partition_table"].upper()
        if table == "UNKNOWN":
            table = "未读取到分区表"
        kind = "可移除" if disk["removable"] else "固定"
        rows.append((True, f"{name}   ·   {bus}   ·   {kind}", disk["size"], table))
        for volume in data["volumes"]:
            if volume["disk"] != name:
                continue
            fs = volume["filesystem"].upper() or "格式未知"
            rows.append((False, f'{volume["path"]}   ·   {fs}', volume["size"], volume["reason"]))
    return rows


def inventory():
    result = subprocess.run(["/usr/local/bin/ming-storage-plan", "inventory"],
                            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL, check=True, timeout=7)
    if len(result.stdout) > 1024 * 1024:
        raise ValueError("inventory too large")
    return disk_rows(json.loads(result.stdout))


def disk_button(Gtk, GLib):
    """Only enumerate on demand. Never block the wizard or trigger a mount."""
    button = Gtk.MenuButton(label="查看磁盘")
    panel = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10,
                    margin_top=10, margin_bottom=10, margin_start=10, margin_end=10)
    heading = Gtk.Box(spacing=8)
    status = Gtk.Label(xalign=0, hexpand=True, wrap=True)
    status.add_css_class("heading")
    refresh = Gtk.Button(icon_name="view-refresh-symbolic", tooltip_text="重新检测磁盘")
    heading.append(status)
    heading.append(refresh)
    panel.append(heading)
    scroll = Gtk.ScrolledWindow(min_content_width=264, min_content_height=186,
                                max_content_height=328, propagate_natural_height=True,
                                hscrollbar_policy=Gtk.PolicyType.NEVER)
    content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
    scroll.set_child(content)
    panel.append(scroll)
    note = Gtk.Label(label="仅查看设备信息。请按设备名和容量核对目标盘，保留原有资料分区。",
                     wrap=True, max_width_chars=32, xalign=0)
    note.add_css_class("dim-label")
    panel.append(note)
    popover = Gtk.Popover(child=panel)
    button.set_popover(popover)
    serial = 0

    def finish(ticket, rows):
        if ticket != serial or not popover.get_visible():
            return GLib.SOURCE_REMOVE
        refresh.set_sensitive(True)
        if rows is None:
            status.set_text("无法读取磁盘信息")
            content.append(Gtk.Label(label="请检查磁盘连接与访问权限，再重新检测。",
                                     xalign=0, wrap=True, max_width_chars=32))
        elif not rows:
            status.set_text("尚未发现磁盘")
            content.append(Gtk.Label(label="请确认存储控制器与设备连接。", xalign=0, wrap=True))
        else:
            count = sum(1 for is_disk, *_ in rows if is_disk)
            status.set_text(f"检测到 {count} 块磁盘")
            for is_disk, title, size, reason in rows:
                line = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3,
                               margin_start=0 if is_disk else 12, margin_top=6)
                name = Gtk.Label(label=f"{title}   ·   {GLib.format_size(size)}",
                                 xalign=0, wrap=True, max_width_chars=32)
                if is_disk:
                    name.add_css_class("heading")
                line.append(name)
                detail = Gtk.Label(label=reason, xalign=0, wrap=True, max_width_chars=32)
                detail.add_css_class("dim-label")
                line.append(detail)
                content.append(line)
        return GLib.SOURCE_REMOVE

    def scan(ticket):
        try:
            rows = inventory()
        except (OSError, ValueError, KeyError, TypeError, AttributeError, subprocess.SubprocessError):
            rows = None
        GLib.idle_add(finish, ticket, rows)

    def reload(*_):
        nonlocal serial
        serial += 1
        status.set_text("正在检测磁盘…")
        refresh.set_sensitive(False)
        while content.get_first_child():
            content.remove(content.get_first_child())
        threading.Thread(target=scan, args=(serial,), daemon=True).start()

    refresh.connect("clicked", reload)
    popover.connect("show", reload)
    return button
