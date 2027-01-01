"""与设置中心共享设置文件、锁和原子写入协议。"""
import fcntl
import json
import os
from pathlib import Path
import tempfile

from .dock_updates27 import cache_path
from .oobe_launch import settings_path


def write_dock_option(name, value):
    write_dock_options({name: value})


def write_dock_options(options):
    """编辑面板一次保存大小、透明度和排序，避免监听到不完整的中间状态。"""
    _write_options("dock", options)


def write_dnd(enabled):
    _write_options("notifications", {"dnd": enabled})


def _write_options(section, options):
    path = Path(settings_path())
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    lock = os.open(str(path) + ".lock", os.O_CREAT | os.O_RDONLY | os.O_NOFOLLOW, 0o600)
    with os.fdopen(lock, "r") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            data = {}
        if not isinstance(data, dict) or not isinstance(data.get(section, {}), dict):
            raise ValueError("无法识别现有设置")
        data.setdefault(section, {}).update(options)
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False, mode="w",
                                         encoding="utf-8") as stream:
            temp = Path(stream.name)
            try:
                json.dump(data, stream, ensure_ascii=False, indent=2, allow_nan=False)
                stream.flush()
                os.fsync(stream.fileno())
                os.replace(temp, path)
            finally:
                temp.unlink(missing_ok=True)


def apply_dnd(service, settings):
    """接入首次登录、设置中心热更新。定时规则沿用通知服务的时间窗口。"""
    if service:
        config = settings.get("notifications")
        config = config if isinstance(config, dict) else {}
        schedule = config.get("dnd_schedule")
        options = dict(dnd=config.get("dnd") is True,
                       dnd_schedule=schedule if isinstance(schedule, list) else (),
                       history_size=config.get("history_size", 200))
        if hasattr(service, "apply_settings"):
            service.apply_settings(options)
        else:
            service.model.configure(**options)
    return sync_dnd(service)


def sync_dnd(service):
    """只有勿扰生效时才保留标记，调度者据此推迟提醒。"""
    marker = cache_path().with_name("dnd")
    active = bool(service and service.model.is_dnd_active())
    try:
        if active:
            marker.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            if not marker.exists():
                marker.touch(mode=0o600, exist_ok=False)
        else:
            marker.unlink(missing_ok=True)
    except OSError:
        # 缓存不可写也必须保留通知服务自己的勿扰策略。
        pass
    return active
