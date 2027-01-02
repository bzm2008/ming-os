"""Apply live notification policy using the shared DND marker and settings."""
from .dock_settings27 import sync_dnd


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
