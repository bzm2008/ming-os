"""Graphical controls for the Ming system clock. No network calls from this page."""
from pathlib import Path
import time

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, GLib, Gtk


REGIONS = {"Asia/Shanghai": "中国标准时间 · 北京、上海", "Asia/Urumqi": "乌鲁木齐",
           "Asia/Hong_Kong": "香港", "Asia/Macau": "澳门", "Asia/Taipei": "台北",
           "Asia/Tokyo": "东京", "Asia/Singapore": "新加坡", "Europe/London": "伦敦",
           "America/New_York": "纽约", "America/Los_Angeles": "洛杉矶", "UTC": "协调世界时"}
STATES = {
    "synced": ("已校准", "系统已收到网络时间确认。"),
    "manual": ("手动设置", "自动校时已关闭。需要联网校准时，请先打开开关。"),
    "service_inactive": ("校时服务未运行", "如果使用了其他时间服务，请先检查其状态。"),
    "unsupported": ("未找到时间服务", "请在系统修复中检查自动校时组件。"),
    "dbus_unavailable": ("系统通信暂不可用", "请稍后刷新，或重新登录。"),
    "waiting_network": ("等待网络连接", "联网后会重新检查。离线时仍可手动设定日期与时间。"),
    "waiting_server": ("正在查找时间源", "如果一直未能连接，请检查网络认证、DNS 和时间服务器。"),
    "checking": ("等待校时确认", "若长时间无响应，请检查网络是否允许 NTP 授时。"),
    "failed": ("暂时无法读取状态", "请刷新重试。"),
}


def zones():
    try:
        names = {row[2] for row in (line.split() for line in
                 Path("/usr/share/zoneinfo/zone.tab").read_text().splitlines()
                 if not line.startswith("#")) if len(row) >= 3}
    except OSError:
        names = set()
    return list(REGIONS) + sorted(names.difference(REGIONS))


def clock_date(local):
    """Use the local UTC offset. CST and other abbreviations can be ambiguous."""
    day = time.strftime("%Y 年 %m 月 %d 日", local)
    offset = time.strftime("%z", local)
    if offset in ("+0000", "-0000"):
        return day + "    UTC"
    if len(offset) == 5 and offset[0] in "+-" and offset[1:].isdigit():
        return day + "    UTC" + offset[:3] + ":" + offset[3:]
    return day


def button(name, callback, strong=False):
    widget = Gtk.Button(label=name, valign=Gtk.Align.CENTER)
    if strong:
        widget.add_css_class("suggested-action")
    widget.connect("clicked", lambda _button: callback())
    return widget


def text_row(title, note="", suffix=None):
    row = Adw.ActionRow(title=title, subtitle=note, use_markup=False)
    if suffix:
        row.add_suffix(suffix)
    return row


class ClockPage:
    def __init__(self, window, box, snapshot, task, invoke, helper):
        self.window, self.box = window, box
        self.snapshot, self.task, self.invoke, self.helper = snapshot, task, invoke, helper
        self.loading = self.busy = self.editing = False
        self.timer = None
        self.next_probe = 0
        self.current = None
        self.zone_names = zones()
        header = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3, margin_top=2, margin_bottom=2)
        header.add_css_class("ming-time-card")
        self.clock = Gtk.Label(xalign=0)
        self.clock.add_css_class("ming-time-clock")
        self.date = Gtk.Label(xalign=0, wrap=True)
        header.append(self.clock)
        header.append(self.date)
        box.append(header)
        self.server = Adw.PreferencesGroup(title="网络校时")
        self.refresh = button("刷新", self.probe)
        self.server.set_header_suffix(self.refresh)
        self.auto = Adw.SwitchRow(title="自动设置时间", subtitle="联网和唤醒时检查时间，保留所选时区。")
        self.auto.connect("notify::active", self.toggle)
        self.server.add(self.auto)
        self.now = button("立即同步", lambda: self.change(["sync"]), True)
        self.status = text_row("正在读取时间状态", "", self.now)
        self.server.add(self.status)
        self.last = text_row("最近成功校时", "尚无记录")
        self.server.add(self.last)
        box.append(self.server)
        location = Adw.PreferencesGroup(title="时区", description="旅行或双系统时间不同时，请先核对时区。")
        self.zones = Adw.ComboRow(title="所在地区", enable_search=True, use_markup=False)
        self.zone_model = Gtk.StringList.new([self.zone_label(z) for z in self.zone_names])
        self.zones.set_model(self.zone_model)
        location.add(self.zones)
        self.zone_btn = button("应用时区", self.apply_zone)
        self.zone_info = text_row("当前时区", "", self.zone_btn)
        location.add(self.zone_info)
        box.append(location)
        self.manual = Adw.PreferencesGroup(title="手动设置", description="请先关闭自动校时。时间变化可能影响提醒和网页登录。")
        self.input = Adw.EntryRow(title="当地时间  YYYY-MM-DD HH:MM:SS")
        self.manual.add(self.input)
        self.write = button("设置时间", self.set_time)
        self.manual.add(text_row("按当前时区设置", "不会自动修改硬件时钟的 UTC 或本地时间约定。", self.write))
        box.append(self.manual)
        self.note = Gtk.Label(xalign=0, wrap=True)
        self.note.add_css_class("dim-label")
        box.append(self.note)
        self.sensitive()
        self.box.connect("map", self.mapped)
        self.box.connect("unmap", self.unmapped)

    def zone_label(self, name):
        return (REGIONS[name]+"  ·  "+name) if name in REGIONS else name

    def mapped(self, *_):
        if not self.timer:
            self.next_probe = 0
            self.timer = GLib.timeout_add_seconds(1, self.tick)
            self.tick()

    def unmapped(self, *_):
        if self.timer:
            GLib.source_remove(self.timer)
            self.timer = None

    def tick(self):
        here = time.localtime()
        self.clock.set_text(time.strftime("%H:%M:%S", here))
        self.date.set_text(clock_date(here))
        if time.monotonic() >= self.next_probe:
            self.probe()
        return True

    def sensitive(self):
        data = self.current or {}
        usable = not self.busy and data.get("state") not in (None, "dbus_unavailable", "failed")
        manual = usable and data.get("state") == "manual"
        self.auto.set_sensitive(usable and data.get("state")!="unsupported")
        self.now.set_sensitive(usable and data.get("state") not in ("manual","unsupported","waiting_network"))
        self.zones.set_sensitive(usable)
        self.zone_btn.set_sensitive(usable)
        self.manual.set_sensitive(manual)
        self.refresh.set_sensitive(not self.busy and not self.loading)

    def probe(self):
        if self.loading or self.busy:
            return False
        self.loading = True
        self.sensitive()

        def done(result, error):
            self.loading = False
            if self.busy or self.box.get_root() is not self.window:
                return False
            data = result if isinstance(result,dict) else {"state":"failed"}
            initial = self.current or {}
            self.current = data
            time.tzset()
            zone = data.get("timezone") or ""
            if zone and initial.get("timezone") != zone:
                if zone not in self.zone_names:
                    self.zone_names.append(zone)
                    self.zone_model.append(zone)
                self.zones.set_selected(self.zone_names.index(zone))
            state = data.get("state")
            self.next_probe = time.monotonic() + (8 if state in ("waiting_network","waiting_server","checking") else 30)
            self.editing = True
            self.auto.set_active(data.get("automatic") is True)
            self.editing = False
            title, message = STATES.get(state, STATES["failed"])
            self.status.set_title(title)
            self.status.set_subtitle(message)
            stamp = data.get("last_sync")
            if type(stamp) is int and 0 < stamp < 4102444800:
                latest = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(stamp))
            else:
                latest = "同步时间暂不可用" if state == "synced" else "尚无成功记录"
            if data.get("source"):
                latest += "    当前时间源  " + str(data["source"])
            self.last.set_subtitle(latest)
            rtc = "硬件时钟采用本地时间" if data.get("local_rtc") else "硬件时钟采用 UTC"
            self.zone_info.set_subtitle((zone + "    " + rtc) if zone else "尚未读取到时区")
            if not self.input.get_text() or (initial.get("state")!="manual" and state=="manual"):
                self.input.set_text(time.strftime("%Y-%m-%d %H:%M:%S"))
            self.sensitive()
            return False
        self.task(self.snapshot, done)
        return False

    def toggle(self, control, _prop):
        if self.editing or not self.current:
            return
        wanted = control.get_active()
        self.editing = True
        control.set_active(self.current.get("automatic") is True)
        self.editing = False
        if wanted != self.current.get("automatic"):
            self.change(["on" if wanted else "off"])

    def apply_zone(self):
        index = self.zones.get_selected()
        if 0 <= index < len(self.zone_names):
            target = self.zone_names[index]
            if target == (self.current or {}).get("timezone"):
                self.note.set_label("已采用所选时区。")
                return
            self.change(["zone", target])

    def set_time(self):
        import datetime
        text = self.input.get_text().strip()
        try:
            when = datetime.datetime.strptime(text, "%Y-%m-%d %H:%M:%S")
            if not (2020 <= when.year <= 2099) or when.strftime("%Y-%m-%d %H:%M:%S")!=text:
                raise ValueError
        except ValueError:
            self.window.toast("请按 2026-12-26 09:30:00 的格式输入有效时间。", "warning")
            return
        zone = (self.current or {}).get("timezone")
        if not zone:
            return
        dialog = Adw.AlertDialog(heading="更改系统时间？", body="将按 %s 设置为 %s。请核对日期和时区。" % (zone,text))
        dialog.add_response("cancel","取消")
        dialog.add_response("apply","确认设置")
        dialog.set_default_response("cancel")
        dialog.set_close_response("cancel")
        dialog.connect("response",lambda _dialog,action:self.change(["set",zone,text]) if action=="apply" else None)
        dialog.present(self.window)

    def change(self, args):
        if self.busy:
            return
        self.busy = True
        self.sensitive()
        self.status.set_title("正在等待授权和确认")
        self.status.set_subtitle("请稍候，系统会重新读取实际状态。")
        self.note.set_text("")

        def done(rc, _output, error):
            self.busy = False
            if self.box.get_root() is not self.window:
                return False
            message = "授权已取消。" if rc in (126,127) else (error or "无法完成时间设置。")
            self.note.set_text(message if rc else "已完成，正在核对系统状态。")
            if rc:
                self.window.toast(message,"warning")
            self.probe()
            return False
        self.invoke(["pkexec",self.helper,*args], timeout=85, on_done=done)
