#!/usr/bin/python3 -I
"""Read systemd's clock state, request bounded updates and preserve manual mode.

No public socket, client-supplied commands, alternate roots or arbitrary paths.
Time data is obtained from local services. The NTP daemon owns network access.
"""
import datetime
import fcntl
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time

TIMEDATE = "/usr/bin/timedatectl"
SERVICE = "systemd-timesyncd.service"
MARK = Path("/run/systemd/timesync/synchronized")
SAVED = Path("/var/lib/ming-time27/last-sync")
LOCK = Path("/run/ming-time27")
ENV = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C", "SYSTEMD_PAGER": "cat"}
WAIT = 45


class ClockError(RuntimeError):
    pass


def command(*argv, timeout=3):
    try:
        response = subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                  stderr=subprocess.DEVNULL, timeout=timeout,
                                  env=ENV, cwd="/", universal_newlines=True, errors="replace")
    except (OSError, subprocess.TimeoutExpired):
        return None
    return response.stdout.strip() if response.returncode == 0 else None


def props(text):
    return dict(row.split("=", 1) for row in (text or "").splitlines() if "=" in row)


def timestamp(path):
    try:
        value = int(path.stat().st_mtime) if path == MARK else int(path.read_text("ascii").strip())
        return value if 0 < value < 4102444800 else None
    except (ValueError, OSError):
        return None


def clock_properties():
    return props(command(TIMEDATE, "show", "-p", "Timezone", "-p", "LocalRTC", "-p", "NTP",
                         "-p", "CanNTP", "-p", "NTPSynchronized"))


def valid_zone(zone):
    if not isinstance(zone, str) or not re.fullmatch(r'[A-Za-z0-9_+-]+(?:/[A-Za-z0-9_+-]+){0,3}', zone):
        return False
    if zone in ("UTC", "Etc/UTC"):
        return True
    try:
        return any(len(row) >= 3 and row[2] == zone for row in
                   (line.split() for line in Path("/usr/share/zoneinfo/zone.tab").read_text().splitlines()
                    if not line.startswith("#")))
    except OSError:
        return False


def classify(data, active, connected, current, last, source, now):
    """Only positive systemd confirmation and a fresh boot marker qualify."""
    auto = data.get("NTP") == "yes"
    confirmed = data.get("NTPSynchronized") == "yes"
    fresh = current is not None and -3 <= now-current < 3600*2
    if data.get("NTPSynchronized") not in ("yes", "no") or data.get("NTP") not in ("yes", "no"):
        state = "dbus_unavailable"
    elif data.get("CanNTP") == "no":
        state = "unsupported"
    elif not auto and not active:
        state = "manual"
    elif not active:
        state = "service_inactive"
    elif not connected:
        state = "waiting_network"
    elif confirmed and fresh:
        state = "synced"
    elif not source:
        state = "waiting_server"
    else:
        state = "checking"
    return {"state": state, "synchronized": state == "synced", "automatic": auto,
            "network": "online" if connected else "offline", "service": "active" if active else "inactive",
            "last_sync": current if current is not None else last,
            "timezone": data.get("Timezone") or "", "local_rtc": data.get("LocalRTC") == "yes",
            "source": source, "confirmed": confirmed}


def snapshot():
    data = clock_properties()
    active = command("/usr/bin/systemctl", "is-active", SERVICE, timeout=2) == "active"
    connectivity = command("/usr/bin/nmcli", "-g", "STATE", "general", "status", timeout=2)
    connected = bool(connectivity and connectivity.startswith("connected"))
    source = ""
    if active:
        remote = props(command(TIMEDATE, "show-timesync", "-p", "ServerName", "-p", "ServerAddress", timeout=2))
        name = remote.get("ServerName") or remote.get("ServerAddress") or ""
        if re.fullmatch(r'[A-Za-z0-9._:%-]{1,253}', name):
            source = name
    return classify(data, active, connected, timestamp(MARK), timestamp(SAVED), source, time.time())


def remember():
    stamp = timestamp(MARK)
    if stamp is None or clock_properties().get("NTPSynchronized") != "yes":
        return
    if not -3 <= time.time()-stamp < 7200 or timestamp(SAVED) == stamp:
        return
    SAVED.parent.mkdir(mode=0o755, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", dir=SAVED.parent, delete=False) as stream:
        stream.write(str(stamp)+"\n")
        os.fchmod(stream.fileno(), 0o644)
    os.replace(stream.name, SAVED)


def require_ok(*args):
    if command(*args, timeout=8) is None:
        raise ClockError("系统未能完成此操作，请查看时间服务状态。")


def validate_local(value):
    if not re.fullmatch(r'20[2-9][0-9]-[01][0-9]-[0-3][0-9] [0-2][0-9]:[0-5][0-9]:[0-5][0-9]', value):
        raise ClockError("请输入 2020 至 2099 年间的完整日期和时间。")
    try:
        dt = datetime.datetime.strptime(value, "%Y-%m-%d %H:%M:%S")
        valid = datetime.datetime.fromtimestamp(dt.timestamp()) == dt
        if not valid or dt.replace(fold=0).timestamp() != dt.replace(fold=1).timestamp():
            raise ValueError
    except (ValueError, OverflowError, OSError):
        raise ClockError("此日期或当地时间无效，请检查日期和夏令时。") from None
    return dt


def requested(action, param, state):
    if action == "zone":
        if not valid_zone(param):
            raise ClockError("请选择系统支持的时区。")
        require_ok(TIMEDATE, "set-timezone", param)
        if clock_properties().get("Timezone") != param:
            raise ClockError("无法核对新的时区。")
    elif action == "set":
        if state["state"] != "manual":
            raise ClockError("请先关闭网络自动校时。")
        if state["timezone"] != param[0]:
            raise ClockError("时区已变化，请刷新后重试。")
        expected = validate_local(param[1])
        require_ok(TIMEDATE, "set-time", param[1])
        if abs(time.time()-expected.timestamp()) > 12:
            raise ClockError("系统时间与设定值不同，请检查硬件时钟。")
    elif action in ("on", "off"):
        require_ok(TIMEDATE, "set-ntp", "true" if action == "on" else "false")
        for _ in range(10):
            data = clock_properties()
            if data.get("NTP") == ("yes" if action == "on" else "no"):
                return
            time.sleep(.2)
        raise ClockError("无法确认网络校时已切换，请重新检查。")


def sync(state, background, path=LOCK):
    if state["network"] != "online":
        if background:
            return
        raise ClockError("网络尚未就绪，联网后会再试。")
    if state["state"] in ("dbus_unavailable", "unsupported"):
        if background:
            return
        raise ClockError("无法连接系统时间服务。")
    enabled = command("/usr/bin/systemctl", "is-enabled", SERVICE) == "enabled"
    if not state["automatic"] and not enabled:
        if background:
            return
        raise ClockError("已选择手动设置，请先启用网络自动校时。")
    now = time.clock_gettime(getattr(time,"CLOCK_BOOTTIME",time.CLOCK_MONOTONIC))
    if background:
        if state["synchronized"]:
            return
        try:
            previous = float((path / "attempt").read_text())
        except (OSError, ValueError):
            previous = -500.0
        if 0 <= now-previous < 50:
            return
        (path / "attempt").write_text(str(now))
    # Restart only our configured service, never change a different time provider.
    if not enabled and state["service"] != "active":
        if background:
            return
        raise ClockError("设备可能由其他时间服务管理，请检查自动校时设置。")
    require_ok("/usr/bin/systemctl", "restart" if state["service"] == "active" else "start", SERVICE)
    if background:
        return
    before = state.get("last_sync")
    end = time.monotonic()+WAIT
    while time.monotonic() < end:
        current = timestamp(MARK)
        if current and current != before and clock_properties().get("NTPSynchronized") == "yes":
            remember()
            return
        time.sleep(min(1.5, max(0.0, end-time.monotonic())))
    raise ClockError("仍未收到时间服务器确认。请检查联网认证、DNS 和网络时间服务，系统会继续尝试。")


def main(args):
    if args == ["status", "--json"]:
        print(json.dumps(snapshot(), ensure_ascii=False))
        return 0
    if os.geteuid() != 0 or not args:
        raise ClockError("需要通过设置中心授权。")
    forms = {"zone": 2, "set": 3, "on": 1, "off": 1, "sync": 1, "event": 1, "record": 1}
    action = args[0]
    if len(args) != forms.get(action):
        raise ClockError("无效的操作。")
    if action == "record":
        remember()
        return 0
    LOCK.mkdir(mode=0o700, exist_ok=True)
    with (LOCK / "active").open("a") as stream:
        try:
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            if action == "event":
                return 0
            raise ClockError("另一项时间设置正在进行，请稍后再试。") from None
        state = snapshot()
        if action in ("sync", "event"):
            sync(state, action == "event", LOCK)
        elif state["state"] == "dbus_unavailable":
            raise ClockError("系统时间服务暂不可用。")
        else:
            requested(action, args[1:] if action == "set" else (args[1] if len(args)>1 else None), state)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main(sys.argv[1:]))
    except ClockError as exc:
        print(str(exc), file=sys.stderr)
        raise SystemExit(1)
    except OSError:
        print("无法访问系统服务，请稍后重试。", file=sys.stderr)
        raise SystemExit(1)
