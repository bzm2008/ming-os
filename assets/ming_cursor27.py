#!/usr/bin/python3 -IB
"""Apply only pointer appearance to a single Ming desktop session."""
import json
import os
from pathlib import Path
import subprocess

THEMES = ("MingJade", "Adwaita")
SIZES = (16, 24, 32, 36, 48, 64, 96)
APPLY = "/usr/local/lib/ming-os/ming-cursors27/apply-session"


def read(data, theme="MingJade", size=24):
    def value(key, default):
        section, name = key.split(".")
        fields = data.get(section, {})
        if not isinstance(fields,dict):
            raise ValueError("无法读取指针设置。")
        return data.get(key,fields.get(name,default))
    current = value("appearance.cursor_theme",theme)
    base = value("appearance.cursor_size",size)
    if type(base) is not int or not 8 <= base <= 256 or current not in THEMES:
        raise ValueError("保留已有的指针配置。")
    scale = value("care.cursor_scale", 1.5)
    enabled = value("care.enabled",False) is True
    if not enabled or type(scale) not in (int,float) or not 1 <= scale <= 2:
        scale = 1
    return current, base, min(256,int(base * scale+.5))


def interface():
    from gi.repository import Gio
    source = Gio.SettingsSchemaSource.get_default()
    schema = source.lookup("org.gnome.desktop.interface",True) if source else None
    if schema and schema.has_key("cursor-theme") and schema.has_key("cursor-size"):
        return Gio.Settings.new_full(schema,None,None)
    return None


def defaults(settings):
    if settings is None:
        return THEMES[0],24
    # Respect an existing user-set theme (including third-party choices) on upgrade.
    selection = settings.get_user_value("cursor-theme")
    return (selection.get_string() if selection else THEMES[0], settings.get_int("cursor-size"))


def sync(data, *, apply=APPLY):
    if os.geteuid()==0 or os.getuid()!=os.geteuid() or not os.environ.get("DISPLAY"):
        raise ValueError("需要本机图形会话。")
    settings=interface()
    theme,base,size=read(data,*defaults(settings))
    if not Path("/usr/share/icons",theme,"cursors","left_ptr").is_file():
        raise ValueError("找不到所选指针主题。")
    subprocess.run([apply,theme,str(size)], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                   stderr=subprocess.DEVNULL, timeout=5, check=True)
    if settings:
        # Never overwrite the base value with a care-mode multiplier. It would
        # compound across logins and alter the user's original pointer size.
        if settings.get_string("cursor-theme")!=theme:
            if not settings.set_string("cursor-theme",theme):
                raise ValueError("当前主题由管理员管理。")
        if settings.get_int("cursor-size")!=base and not settings.set_int("cursor-size",base):
            raise ValueError("当前指针大小由管理员管理。")
        from gi.repository import Gio
        Gio.Settings.sync()
        if settings.get_string("cursor-theme")!=theme or settings.get_int("cursor-size")!=base:
            raise ValueError("未能确认指针设置。")
    return theme,size


def main():
    path=Path(os.environ.get("XDG_CONFIG_HOME") or Path.home()/".config")/"ming/settings.json"
    try:
        data={}
        if path.exists():
            if not path.is_file() or path.is_symlink() or path.stat().st_size>1024**2:
                return 1
            data=json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data,dict):
            return 1
        sync(data)
    except (OSError, ValueError, subprocess.SubprocessError, ImportError):
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
