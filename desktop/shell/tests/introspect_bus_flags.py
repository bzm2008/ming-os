#!/usr/bin/env python3
"""Introspect Gio.BusNameOwnerFlags 在当前 GTK/PyGObject 环境中的实际成员。

用于验证 GTK 4.4.1 / PyGObject 3.40.1 是否有 REPLACE_EXISTING。
"""
import sys

try:
    import gi
    gi.require_version('Gio', '2.0')
    from gi.repository import Gio, GLib

    print("=" * 70)
    print("GTK/PyGObject 环境信息")
    print("=" * 70)

    try:
        gi.require_version('Gtk', '4.0')
        from gi.repository import Gtk
        print(f"GTK 版本: {Gtk.get_major_version()}.{Gtk.get_minor_version()}.{Gtk.get_micro_version()}")
    except:
        print("GTK 版本: 无法获取")

    try:
        print(f"GLib 版本: {GLib.MAJOR_VERSION}.{GLib.MINOR_VERSION}.{GLib.MICRO_VERSION}")
    except:
        print("GLib 版本: 无法获取")

    try:
        import gi
        print(f"PyGObject 版本: {gi.__version__}")
    except:
        print("PyGObject 版本: 无法获取")

    print("\n" + "=" * 70)
    print("Gio.BusNameOwnerFlags 可用成员")
    print("=" * 70)

    members = []
    for attr in dir(Gio.BusNameOwnerFlags):
        if not attr.startswith('_'):
            try:
                value = getattr(Gio.BusNameOwnerFlags, attr)
                if isinstance(value, int):
                    members.append((attr, value))
            except:
                pass

    members.sort(key=lambda x: x[1])
    for name, value in members:
        print(f"  {name:25s} = {value:3d} (0x{value:02x})")

    print("\n" + "=" * 70)
    print("关键标志存在性检查")
    print("=" * 70)
    flags_to_check = [
        'NONE',
        'ALLOW_REPLACEMENT',
        'REPLACE',
        'REPLACE_EXISTING',
        'DO_NOT_QUEUE'
    ]

    for flag_name in flags_to_check:
        exists = hasattr(Gio.BusNameOwnerFlags, flag_name)
        status = "✓ 存在" if exists else "✗ 不存在"
        print(f"  {flag_name:25s} {status}")

    print("\n" + "=" * 70)
    print("组合标志测试")
    print("=" * 70)

    # 测试组合
    if hasattr(Gio.BusNameOwnerFlags, 'DO_NOT_QUEUE'):
        do_not_queue = Gio.BusNameOwnerFlags.DO_NOT_QUEUE
        print(f"DO_NOT_QUEUE = {do_not_queue}")

        if hasattr(Gio.BusNameOwnerFlags, 'REPLACE'):
            replace = Gio.BusNameOwnerFlags.REPLACE
            combined = do_not_queue | replace
            print(f"DO_NOT_QUEUE | REPLACE = {combined} (推荐用于 GTK 4.4+)")

        if hasattr(Gio.BusNameOwnerFlags, 'REPLACE_EXISTING'):
            replace_existing = Gio.BusNameOwnerFlags.REPLACE_EXISTING
            combined = do_not_queue | replace_existing
            print(f"DO_NOT_QUEUE | REPLACE_EXISTING = {combined} (旧版)")

    print("\n" + "=" * 70)
    print("结论")
    print("=" * 70)

    has_replace = hasattr(Gio.BusNameOwnerFlags, 'REPLACE')
    has_replace_existing = hasattr(Gio.BusNameOwnerFlags, 'REPLACE_EXISTING')

    if has_replace and not has_replace_existing:
        print("✓ GTK 4.4+ 标准环境：使用 REPLACE")
    elif has_replace_existing:
        print("✓ 旧版环境：使用 REPLACE_EXISTING")
    else:
        print("✗ 异常环境：REPLACE 和 REPLACE_EXISTING 都不存在")

except ImportError as e:
    print(f"错误：无法导入 PyGObject: {e}")
    print("\n请安装 PyGObject:")
    print("  Ubuntu/Debian: sudo apt-get install python3-gi")
    print("  Fedora: sudo dnf install python3-gobject")
    sys.exit(1)
except Exception as e:
    print(f"错误: {e}")
    import traceback
    traceback.print_exc()
    sys.exit(1)
