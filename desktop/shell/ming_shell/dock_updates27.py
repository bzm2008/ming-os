"""只读取调度器的公开摘要，不发起检查，不使用缓存内的命令、URL 或标记。"""

from dataclasses import dataclass
import json
import os
from pathlib import Path
import stat
import time


MAX_BYTES = 256 * 1024
UPDATE_CENTER = "/usr/local/bin/ming-updates"


def cache_path():
    return Path.home() / ".cache" / "ming-update" / "summary-v1.json"


@dataclass(frozen=True)
class Summary:
    badge: str
    title: str
    details: "tuple[str, ...]"
    snoozed_until: int


def _label(value):
    if not isinstance(value, str):
        return ""
    return "".join(c for c in value if c.isprintable())[:60].strip()


def parse(data):
    if not isinstance(data, dict) or type(data.get("schema")) is not int or data["schema"] != 1:
        return None
    count = data.get("count")
    restart = data.get("restart_required") is True
    if type(count) is not int or count < 0 or (not count and not restart):
        return None
    version = _label(data.get("system_version"))
    apps = data.get("apps")
    if (not isinstance(apps, list) or count != len(apps) + bool(version)
            or any(not isinstance(app, dict) for app in apps)):
        return None
    details = []
    if version:
        details.append("系统版本　" + version)
    if apps:
        names = [_label(a.get("label")) or _label(a.get("name")) for a in apps[:3]]
        details.append("、".join(filter(None, names)) + (" 等" if len(apps) > 3 else ""))
    if restart and Path("/run/ming-rollback-required").exists():
        title = "重启后返回上一版系统"
        details.append("本次升级未通过启动检查，请先保存工作。")
    elif restart:
        title = "重启后更新生效"
        details.append("请先保存正在处理的工作。")
    elif version:
        title = ("系统和 %d 个应用可更新" % len(apps)) if apps else "系统可更新"
    else:
        title = "%d 个应用可更新" % count
    status = data.get("status")
    if status in ("offline", "partial", "error"):
        details.append({"offline": "网络不可用", "partial": "部分来源不可用",
                        "error": "检查失败"}[status] + "，请在更新中心重试。")
        checked = data.get("checked_at")
        if type(checked) is int and 0 < checked <= 253402300799:
            details.append(time.strftime("上次检查　%m月%d日 %H:%M", time.localtime(checked)))
    elif status == "checking":
        details.append("正在检查，当前显示上次结果。")
    elif not restart and not version:
        details.append("无需重启电脑")
    until = data.get("snoozed_until")
    return Summary("!" if restart else str(count) if count < 100 else "99+",
                   title, tuple(filter(None, details)), until if type(until) is int else 0)


def read_summary(path):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                return None
            raw = stream.read(MAX_BYTES + 1)
        if len(raw) <= MAX_BYTES:
            return parse(json.loads(raw.decode("utf-8")))
    except (ValueError, OSError, RecursionError, OverflowError):
        pass
    return None
