"""Bounded, read-only diagnostics using Linux kernel counters and services."""
from dataclasses import dataclass
from pathlib import Path
import json
import os
import re
import shutil
import subprocess
import time


def size(value):
    if value is None:
        return "未知"
    for suffix in ("B", "KiB", "MiB", "GiB", "TiB"):
        if value < 1024 or suffix == "TiB":
            return f"{value:.1f} {suffix}" if suffix != "B" else f"{value} B"
        value /= 1024


def read(path):
    try:
        return path.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return ""


@dataclass(frozen=True)
class Process:
    pid: int
    start: int
    name: str
    uid: int
    state: str
    rss: int
    ticks: int

    @property
    def identity(self):
        return (self.pid, self.start, self.uid, self.name)

    @property
    def status(self):
        return {"R": "运行中", "S": "休眠", "D": "等待 I/O", "T": "已暂停",
                "t": "调试暂停", "Z": "等待回收", "I": "空闲"}.get(self.state, self.state)


def process(folder):
    try:
        # The comm field can contain spaces or right parentheses.
        line = read(folder / "stat")
        first, last = line.index("("), line.rindex(")")
        fields = line[last+1:].split()
        pid = int(folder.name)
        if int(line[:first].strip()) != pid:
            return None
        name = "".join(c for c in line[first+1:last] if c.isprintable()) or "未知"
        return Process(pid, int(fields[19]), name, folder.stat().st_uid, fields[0],
                       int(fields[21]) * os.sysconf("SC_PAGE_SIZE"), int(fields[11]) + int(fields[12]))
    except (ValueError, IndexError, OSError):
        return None


@dataclass(frozen=True)
class Sample:
    timestamp: float
    total: int
    busy: int
    memory: int
    available: int
    swap: int
    disk: int
    free: int
    incoming: int
    outgoing: int
    processes: dict


def sample(home, include_processes=False, proc=Path("/proc")):
    mem = {key: int(value) * 1024 for key, value in
           re.findall(r"^(\w+):\s+(\d+) kB", read(proc / "meminfo"), re.M)}
    cpu = re.match(r"^cpu\s+([\d ]+)", read(proc / "stat"))
    counts = list(map(int, cpu[1].split()[:8])) if cpu else []
    total = sum(counts)
    busy = total - sum(counts[3:5])
    received = sent = 0
    for line in read(proc / "net/dev").splitlines():
        dev, _, fields = line.partition(":")
        values = fields.split()
        if dev.strip() != "lo" and len(values) >= 9 and values[0].isdigit() and values[8].isdigit():
            received += int(values[0])
            sent += int(values[8])
    try:
        disk, _, free = shutil.disk_usage(home)
    except OSError:
        disk = free = 0
    processes = {}
    if include_processes:
        for folder in proc.glob("[0-9]*"):
            if folder.name.isdecimal():
                task = process(folder)
                if task:
                    processes[task.pid] = task
    return Sample(time.monotonic(), total, busy, mem.get("MemTotal", 0),
                  mem.get("MemAvailable", mem.get("MemFree", 0)),
                  mem.get("SwapTotal", 0) - mem.get("SwapFree", 0), disk, free, received, sent, processes)


def percentage(value, total):
    return min(100, max(0, round(value * 100 / total))) if total > 0 else None


def load(old, new):
    if not old:
        return None, None, None, {}
    elapsed = new.timestamp - old.timestamp
    ticks = new.total - old.total
    cpu = percentage(new.busy - old.busy, ticks)
    usage = {}
    for pid, item in new.processes.items():
        previous = old.processes.get(pid)
        if previous and previous.identity == item.identity:
            usage[pid] = percentage(item.ticks - previous.ticks, ticks)
    down, up = [max(0, int((now - prev) / elapsed)) if elapsed > 0 else None for prev, now in (
        (old.incoming, new.incoming), (old.outgoing, new.outgoing))]
    return cpu, down, up, usage


def explanation(snapshot, cpu, task=None, share=None):
    """Strict numeric allowlist for a user-previewed Ming Search query."""
    values = []
    if cpu is not None:
        values.append(f"整机 CPU {int(cpu)}%")
    if snapshot.memory:
        used = percentage(snapshot.memory - snapshot.available, snapshot.memory)
        values.append(f"内存占用 {used}%")
    if task:
        if share is not None:
            values.append(f"所选进程 CPU {int(share)}%")
        values.append(f"所选进程常驻内存 {int(task.rss / 2**20)} MiB")
    elif snapshot.disk:
        values.append(f"个人磁盘剩余 {int(snapshot.free / 2**20)} MiB")
    return "请通俗解释这些资源读数，给出能手动检查的建议。" + "，".join(values)


def network(sys=Path("/sys/class"), proc=Path("/proc")):
    active = sum(read(p / "operstate") == "up" for p in (sys / "net").glob("*") if p.name != "lo")
    route = any(len(parts) > 3 and parts[1] == "00000000"
                and re.fullmatch("[a-fA-F0-9]{1,8}", parts[3]) and int(parts[3], 16) & 1
                for parts in (line.split() for line in read(proc / "net/route").splitlines()))
    if not active:
        return "未检测到已连接的网卡"
    return f"{active} 个接口已连接 · " + ("有 IPv4 默认路由" if route else "未见 IPv4 默认路由")


def devices(sys=Path("/sys/class")):
    results = []
    for title, path, pattern in (
        ("网卡", "net", "*"), ("蓝牙", "bluetooth", "hci*"), ("显卡", "drm", "card[0-9]*"),
        ("音频", "sound", "card*"), ("摄像头", "video4linux", "video*"), ("打印机", "usbmisc", "lp*")
    ):
        nodes = sorted(p for p in (sys / path).glob(pattern) if p.name != "lo" and "-" not in p.name)
        drivers = set()
        for node in nodes:
            if (node / "device/driver").is_symlink():
                drivers.add((node / "device/driver").resolve().name)
        if title == "打印机":
            detail = f"{len(nodes)} 个 USB 打印接口" if nodes else "未发现 USB 打印接口，网络打印机不在此次检查范围内"
        else:
            detail = f"{len(nodes)} 个接口" if nodes else "暂未发现设备接口"
        if drivers:
            detail += " · " + "、".join(sorted(drivers))
        results.append((title, detail))
    return results


def disk_status(objects):
    statuses = []
    for entry in objects.values():
        ata = entry.get("org.freedesktop.UDisks2.Drive.Ata", {})
        if not ata.get("SmartEnabled") or not ata.get("SmartUpdated"):
            continue
        if ata.get("SmartFailing") is True:
            statuses.append("SMART 报告异常，请先备份")
        elif ata.get("SmartFailing") is False:
            statuses.append("SMART 暂未报告故障")
    return " · ".join(statuses) or "暂无 SMART 数据，无法判定硬盘健康"


def smart():
    try:
        from gi.repository import Gio
        bus = Gio.bus_get_sync(Gio.BusType.SYSTEM, None)
        result = bus.call_sync("org.freedesktop.UDisks2", "/org/freedesktop/UDisks2",
                               "org.freedesktop.DBus.ObjectManager", "GetManagedObjects",
                               None, None, Gio.DBusCallFlags.NO_AUTO_START, 1500, None)
        return disk_status(result.unpack()[0])
    except Exception:
        return disk_status({})


def pending_packages(run):
    """Fixed status labels only. Never display maintainer text from dpkg --audit."""
    default = "发现待处理的软件包，安装前请先检查。"
    command = ["/usr/bin/dpkg-query", "-W", "-f=${Package}\\t${db:Status-Abbrev}\\n"]
    try:
        result = run(command, timeout=8, check=False, capture_output=True)
        if result.returncode or len(result.stdout) > 4 * 1024**2:
            return default
        rows = result.stdout.decode("ascii").splitlines()
    except (OSError, UnicodeError, subprocess.TimeoutExpired):
        return default
    states = {"H": "安装中断", "U": "等待配置", "F": "配置中断",
              "W": "等待关联任务", "t": "待处理触发器"}
    entries = []
    for row in rows:
        parts = row.split("\t")
        if len(parts) != 2 or not re.fullmatch(r"[a-z0-9][a-z0-9.+-]{1,159}", parts[0]):
            return default
        name, flags = parts
        if not re.fullmatch(r"[uihrp][ncHUFtWi][ R]", flags):
            return default
        problem = "需要重新安装" if flags[2] == "R" else states.get(flags[1])
        if flags[0] in "rp" and flags[1] in "HUF" and flags[2] != "R":
            problem = "卸载中断"
        if problem:
            entries.append((name, problem))
    if not entries:
        return default
    sample = "、".join("%s（%s）" % (name, detail) for name, detail in entries[:3])
    return "发现 %d 个待处理软件包。%s。请先保存工作，完成正在进行的安装。若问题持续，请从商店的“失败与帮助”查看记录。" % (
        len(entries), sample)


def audit(run=subprocess.run):
    security = "无法确认防火墙状态，可在设置中核对"
    packages = "无法检查软件包，请稍后重试"
    try:
        result = run(["/usr/bin/dpkg", "--audit"], timeout=8, check=False, capture_output=True)
        if result.returncode == 0:
            packages = pending_packages(run) if result.stdout.strip() else "未发现未完成配置的软件包"
    except (OSError, subprocess.TimeoutExpired):
        pass
    try:
        result = run(["/usr/local/sbin/ming-security-control", "status", "--json"],
                     timeout=10, check=False, capture_output=True)
        if result.returncode == 0:
            status = json.loads(result.stdout)
            firewall = status["firewall"]
            if firewall["effective"]:
                security = "防火墙已生效"
            elif not firewall["configured"]:
                security = "防火墙配置为关闭"
            if status["security_updates"]["effective"]:
                security += " · 自动安全更新已启用"
    except (OSError, ValueError, TypeError, KeyError, subprocess.TimeoutExpired):
        pass
    return packages, security
