"""D-Bus 相关的跨版本兼容工具函数。

GTK 4.4 / PyGObject 3.40.1 兼容性支持。
"""


def get_bus_name_owner_flags(gio_module, do_not_queue=True, replace=True, log_func=None):
    """获取跨版本兼容的 BusNameOwnerFlags 组合。

    GTK 4.4+ / PyGObject 3.40.1 使用标准的 REPLACE；
    某些旧版本使用非标准的 REPLACE_EXISTING 别名。

    Args:
        gio_module: Gio 模块（gi.repository.Gio）
        do_not_queue: 是否设置 DO_NOT_QUEUE（冲突时立即失败而不排队）
        replace: 是否设置 REPLACE（支持 --replace，替换现有所有者）
        log_func: 可选的日志函数，用于记录使用了哪个 flag

    Returns:
        int or Gio.BusNameOwnerFlags: flags 的组合；Gio 模块可用时返回真实 enum。
    """
    flags_type = gio_module.BusNameOwnerFlags
    flags = getattr(flags_type, 'NONE', 0)

    if do_not_queue:
        flags |= gio_module.BusNameOwnerFlags.DO_NOT_QUEUE

    if replace:
        if hasattr(gio_module.BusNameOwnerFlags, 'REPLACE'):
            # GLib 2.26+ 标准名称（GTK 4.4.1 / PyGObject 3.40.1）
            flags |= gio_module.BusNameOwnerFlags.REPLACE
            if log_func:
                log_func("使用 REPLACE flag")
        elif hasattr(gio_module.BusNameOwnerFlags, 'REPLACE_EXISTING'):
            # 某些 PyGObject 版本的别名
            flags |= gio_module.BusNameOwnerFlags.REPLACE_EXISTING
            if log_func:
                log_func("使用 REPLACE_EXISTING flag（旧版别名）")
        else:
            if log_func:
                log_func("警告：REPLACE flag 不可用，仅使用 DO_NOT_QUEUE")

    return flags
