"""Ming 电源页。仅在页面显示时采集，切换档位必须来自用户操作。"""

import os
from pathlib import Path
import re
import subprocess
import threading


SUPPLIES = Path("/sys/class/power_supply")
PROFILES = {
    "power-saver": ("节能", "减少耗电，适合使用电池时延长续航。"),
    "balanced": ("均衡", "兼顾日常响应和续航。"),
    "performance": ("性能", "优先保证性能，可能增加发热和耗电。"),
}
LIMITS = {
    "high-operating-temperature": "温度过高，散热后再试。",
    "lap-detected": "检测到电脑放在腿上，请将电脑放到平稳的桌面。",
    "low-battery": "电量过低，请接通电源。",
}
POWER_INPUTS = {"mains", "usb", "usb_c", "usb_pd", "usb_pd_drp", "usb_dcp", "usb_cdp",
                "usb_aca", "wireless", "apple_brick_id"}
BATTERY_STATES = {
    "charging": "充电中", "discharging": "放电中", "not charging": "未在充电", "full": "已充满",
}


def run_profile(*args):
    try:
        process = subprocess.run(
            ["/usr/bin/powerprofilesctl", *args], stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, errors="replace",
            env={**os.environ, "LC_ALL": "C", "TERM": "dumb", "NO_COLOR": "1"},
            timeout=45 if args[0] == "set" else 4)
        return process.returncode, process.stdout, process.stderr
    except FileNotFoundError:
        return 127, "", ""
    except PermissionError:
        return 126, "", ""
    except subprocess.TimeoutExpired:
        return 124, "", ""
    except OSError:
        return 1, "", ""


def command_error(code, output):
    if not code:
        return ""
    if code == 127:
        return "此系统未安装电源模式工具。"
    if code == 124:
        return "电源服务响应超时，请刷新以确认实际模式。"
    detail = output.casefold()
    if code == 126 or any(key in detail for key in (
            "not authorized", "not authorised", "notauthorized", "accessdenied",
            "permission denied", "authentication", "cancelled", "canceled")):
        return "未取得切换电源模式的权限。请检查授权后重试。"
    if "inhibit" in detail or "not available" in detail:
        return "此模式当前受到设备或系统限制，请刷新后重试。"
    return "无法访问电源模式服务，请检查服务和设备支持情况。"


def parse_profiles(output):
    """只接受已知的模式标题，不把驱动名、属性或终端输出作为命令参数。"""
    options = {}
    current = None
    for line in output.splitlines():
        name = re.fullmatch(r"\s*\*?\s*([\w-]+):\s*", line)
        if name:
            key = name.group(1)
            current = options.setdefault(key, {"blocked": False, "reason": ""}) if key in PROFILES else None
            continue
        prop, _, value = line.partition(":")
        if current is None:
            continue
        prop, value = prop.strip().lower(), value.strip().lower()
        if prop not in ("inhibited", "degraded", "performanceinhibited", "performancedegraded"):
            continue
        if value in ("", "no", "false", "none", "0"):
            continue
        if prop.endswith("inhibited"):
            current["blocked"] = True
        current["reason"] = LIMITS.get(value, "设备或系统正在限制此模式。")
    return {key: options[key] for key in PROFILES if key in options}


def read_profiles(runner=run_profile):
    code, output, error = runner("list")
    options = parse_profiles(output) if not code else {}
    if not options:
        return {"options": {}, "active": None, "error": command_error(code, error or output)
                or "当前设备未提供受支持的电源模式。"}
    code, value, error = runner("get")
    active = value.strip()
    if code or active not in options:
        return {"options": options, "active": None, "error": command_error(code, error or value)
                or "尚未确认当前电源模式，请刷新后再切换。"}
    return {"options": options, "active": active, "error": ""}


def change_profile(name, runner=run_profile):
    """切换前复核硬件限制，切换后无论命令成功或失败都重新读回。"""
    if name not in PROFILES:
        raise ValueError("不支持的电源模式")
    state = read_profiles(runner)
    option = state["options"].get(name)
    if state["error"]:
        return state
    if not option or option["blocked"]:
        state["error"] = option["reason"] if option else "此模式已不可用。"
        return state
    if state["active"] == name:
        return state
    code, output, error = runner("set", name)
    state = read_profiles(runner)
    if code:
        state["error"] = command_error(code, error or output)
    elif state["active"] != name and not state["error"]:
        state["error"] = "电源模式未按预期切换，已显示系统当前使用的模式。"
    return state


def _text(path):
    try:
        return path.read_text(encoding="ascii").strip().lower()
    except (OSError, UnicodeError):
        return ""


def _number(path, maximum=10**15):
    raw = _text(path)
    if raw.isdecimal() and len(raw) <= 16:
        number = int(raw)
        if number <= maximum:
            return number
    return None


def _battery(entry, index):
    percent = _number(entry / "capacity", 100)
    health = None
    # energy_* 单位为微瓦时，charge_* 单位为微安时，禁止跨单位计算。
    for unit in ("energy", "charge"):
        full = _number(entry / (unit + "_full"))
        if not full:
            continue
        if percent is None:
            now = _number(entry / (unit + "_now"), full)
            if now is not None:
                percent = round(now * 100 / full)
        design = _number(entry / (unit + "_full_design"))
        if health is None and design and full <= 2 * design:
            health = round(full * 100 / design)
    status = _text(entry / "status")
    level = _text(entry / "capacity_level")
    return dict(index=index, percent=percent, health=health, cycles=_number(entry / "cycle_count", 65534),
                status=BATTERY_STATES.get(status, "充放电状态未知"), level=level)


def read_supplies(root=SUPPLIES):
    """逐块展示系统电池。外接鼠标、耳机等设备的电量不计入。"""
    try:
        entries = sorted(Path(root).iterdir())
    except OSError:
        return {"batteries": [], "external": None, "error": "无法读取系统电源信息。"}
    batteries, inputs = [], []
    unreadable = False
    for entry in entries:
        if _text(entry / "scope") == "device" or _text(entry / "present") == "0":
            continue
        kind = _text(entry / "type")
        if kind == "battery":
            batteries.append(_battery(entry, len(batteries) + 1))
        elif kind in POWER_INPUTS:
            inputs.append(_number(entry / "online", 2))
        elif not kind:
            unreadable = True
    external = True if any(inputs) else False if inputs and None not in inputs else None
    return dict(batteries=batteries, external=external,
                error="部分电源设备暂时无法读取。" if unreadable else "")


def supply_title(info):
    if info["external"] is True:
        return "已接通外部电源"
    if any(b["status"] == "放电中" for b in info["batteries"]):
        return "正在使用电池"
    if info["external"] is False:
        return "未接通外部电源"
    if any(b["status"] == "充电中" for b in info["batteries"]):
        return "正在充电"
    return "供电状态未知"


def low_battery_notice(info):
    if info["external"] is True:
        return ""
    warnings = []
    for battery in info["batteries"]:
        if battery["status"] in ("已充满", "充电中"):
            continue
        value = battery["percent"]
        level = battery["level"]
        critical = value <= 5 if value is not None else level == "critical"
        low = value <= 15 if value is not None else level == "low"
        if critical or low:
            warnings.append((critical, battery["index"]))
    if not warnings:
        return ""
    critical, index = max(warnings)
    if critical:
        return f"电池 {index} 电量极低，请保存工作并尽快接通电源。"
    return f"电池 {index} 电量偏低，请及时接通电源。"


def battery_details(battery):
    health, cycles = battery["health"], battery["cycles"]
    condition = f"{health}%" if health is not None else "未提供"
    count = f"{cycles} 次" if cycles is not None else "未提供"
    return f"{battery['status']}    健康度 {condition}    循环 {count}"


class EnergyPage:
    """GTK 组件和模拟设备使用相同的采集接口，默认不启动后台常驻服务。"""

    def __init__(self, window, box, *, runner=run_profile, root=SUPPLIES):
        import gi
        gi.require_version("Gtk", "4.0")
        gi.require_version("Adw", "1")
        from gi.repository import Adw, GLib, Gtk
        self.Gtk, self.Adw, self.GLib = Gtk, Adw, GLib
        self.window, self.box = window, box
        self.runner, self.root = runner, root
        self.timer = None
        self.busy = False
        self.generation = 0
        self.options, self.mode_rows, self.battery_rows = {}, {}, []
        self.active = None

        header = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        header.add_css_class("ming-time-card")
        line = Gtk.Box(spacing=10)
        self.supply = Gtk.Label(label="正在读取电源状态", xalign=0, hexpand=True, wrap=True)
        self.supply.add_css_class("title-2")
        line.append(self.supply)
        self.refresh = Gtk.Button(label="刷新", valign=Gtk.Align.CENTER)
        self.refresh.connect("clicked", lambda *_: self._start())
        line.append(self.refresh)
        header.append(line)
        self.summary = Gtk.Label(xalign=0, wrap=True)
        header.append(self.summary)
        self.meter = Gtk.ProgressBar(visible=False)
        header.append(self.meter)
        box.append(header)

        self.low = Adw.Banner(title="", revealed=False, visible=False)
        box.append(self.low)
        self.profiles = Adw.PreferencesGroup(title="电源模式")
        box.append(self.profiles)
        self.note = Gtk.Label(xalign=0, wrap=True, visible=False)
        box.append(self.note)
        self.batteries = Adw.PreferencesGroup(title="电池信息")
        box.append(self.batteries)
        self.batteries.set_visible(False)
        other = Adw.PreferencesGroup(title="其他选项")
        if Path("/run/systemd/sleep.conf.d/30-ming-virtual-standby.conf").is_file():
            other.add(Adw.ActionRow(title="虚拟机待机",
                subtitle="已为当前虚拟机选择兼容待机。唤醒时请在虚拟机管理器中轻按电源键，避免强制断电。"))
        row = Adw.ActionRow(title="合上笔记本盖子", subtitle="在高级设置中查看和调整合盖行为。")
        lid = Gtk.Button(label="高级设置", valign=Gtk.Align.CENTER)
        lid.connect("clicked", lambda *_: window.navigate_to_page("高级设置"))
        row.add_suffix(lid)
        row.set_activatable_widget(lid)
        other.add(row)
        box.append(other)
        box.connect("map", self._map)
        box.connect("unmap", self._unmap)
        if box.get_mapped():
            self._map()

    def _map(self, *_):
        if self.timer is None:
            self.timer = self.GLib.timeout_add_seconds(30, self._tick)
            self._start()

    def _unmap(self, *_):
        self.generation += 1
        if self.timer is not None:
            self.GLib.source_remove(self.timer)
            self.timer = None

    def _tick(self):
        self._start()
        return True

    def _sensitivity(self):
        self.refresh.set_sensitive(not self.busy)
        for name, (_, button) in self.mode_rows.items():
            button.set_sensitive(not self.busy and self.active is not None and
                                 name != self.active and not self.options[name]["blocked"])

    def _start(self, requested=None):
        if self.busy or self.timer is None:
            return
        if requested is not None and (requested not in self.options or self.options[requested]["blocked"]
                                      or self.active in (None, requested)):
            return
        self.busy = True
        generation = self.generation
        self._sensitivity()
        if requested:
            self._message("正在等待系统确认，请根据提示完成授权。")

        def worker():
            try:
                profiles = (change_profile(requested, self.runner) if requested
                            else read_profiles(self.runner))
            except (OSError, subprocess.SubprocessError, ValueError):
                profiles = dict(options={}, active=None, error="无法读取电源模式，请稍后刷新。")
            supplies = read_supplies(self.root)
            self.GLib.idle_add(self._finish, generation, requested, profiles, supplies,
                               priority=self.GLib.PRIORITY_DEFAULT)

        try:
            threading.Thread(target=worker, name="ming-energy", daemon=True).start()
        except RuntimeError:
            self.busy = False
            self._sensitivity()
            self._message("暂时无法读取设备，请稍后刷新。")

    def _message(self, message):
        self.note.set_text(message)
        self.note.set_visible(bool(message))

    def _finish(self, generation, requested, profiles, supplies):
        self.busy = False
        if self.timer is None:
            return False
        if generation != self.generation:
            self._start()
            return False
        self._show_supplies(supplies)
        self._show_modes(profiles)
        message = profiles["error"]
        if not message and requested:
            message = f"已确认当前模式为{PROFILES[self.active][0]}。"
        self._message(message)
        self._sensitivity()
        return False

    def _show_modes(self, state):
        self.active = state["active"]
        self.options = state["options"]
        if tuple(self.options) != tuple(self.mode_rows):
            for row, _ in self.mode_rows.values():
                self.profiles.remove(row)
            self.mode_rows.clear()
            for name in self.options:
                row = self.Adw.ActionRow(title=PROFILES[name][0], use_markup=False)
                button = self.Gtk.Button(valign=self.Gtk.Align.CENTER)
                button.connect("clicked", lambda _, target=name: self._start(target))
                row.add_suffix(button)
                self.profiles.add(row)
                self.mode_rows[name] = row, button
        for name, (row, button) in self.mode_rows.items():
            option = self.options[name]
            note = PROFILES[name][1]
            if option["reason"]:
                note += "  " + option["reason"]
            row.set_subtitle(note)
            active = name == self.active
            button.set_label("当前" if active else "受限" if option["blocked"] else "切换")
            button.set_tooltip_text(("当前使用" if active else "切换到") + PROFILES[name][0] + "模式")
            (row.add_css_class if active else row.remove_css_class)("ming-time-sync-ok")

    def _show_supplies(self, info):
        batteries = info["batteries"]
        notice = low_battery_notice(info)
        self.low.set_visible(bool(notice))
        self.low.set_title(notice)
        self.low.set_revealed(bool(notice))
        self.supply.set_text(supply_title(info))
        level = batteries[0]["percent"] if len(batteries) == 1 else None
        if level is not None:
            self.meter.set_fraction(level / 100)
            self.summary.set_text(f"剩余 {level}%   ·   {batteries[0]['status']}")
        elif batteries:
            self.summary.set_text(f"检测到 {len(batteries)} 块系统电池")
        else:
            self.summary.set_text(info["error"] or "未检测到系统电池。")
        self.meter.set_visible(level is not None)
        self.batteries.set_visible(bool(batteries))
        self.batteries.set_description(
            info["error"] + "健康度按满充容量与设计容量的比值估算。本页在电量降至 15% 时提示，5% 时提醒保存工作。")
        while len(self.battery_rows) > len(batteries):
            self.batteries.remove(self.battery_rows.pop())
        for index, battery in enumerate(batteries):
            if index >= len(self.battery_rows):
                row = self.Adw.ActionRow(use_markup=False)
                self.batteries.add(row)
                self.battery_rows.append(row)
            value = battery["percent"]
            percent = f"{value}%" if value is not None else "电量未知"
            self.battery_rows[index].set_title(f"电池 {battery['index']}   ·   {percent}")
            self.battery_rows[index].set_subtitle(battery_details(battery))
