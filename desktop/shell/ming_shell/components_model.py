# 职责：components.* 组件开关的读取与规整（纯函数，零 gi / 零 D-Bus）。
#       契约 §2.5 components：launcher/osd/notifications/topbar/dock/desktop_icons。
# 契约：docs/design/ming-desktop-config-schema.md
#         `:425-438` components 组件可见性
#         `:429` components.launcher（关闭后 Win 键无响应）
#         `:430` components.osd
#         `:431` components.notifications
#         `:432` components.topbar（与 topbar.enabled 同步，后者为真相）
#         `:433` components.dock（与 dock.visible 同步，后者为真相）
#         `:434` components.desktop_icons
#         `:435` components.screensaver_inhibit
# 状态：M3 第 6 步（契约缺口补齐：components.* 总开关）
# 负责人：ming-shell（桌面外壳）
#
# --- 为什么单独一个文件而不是塞进 shell_model ---
#
# shell_model.py 已经 784 行（包含 ShowDesktop / SetDockVisible / ShowOSD 的
# 全部决策逻辑）。components.* 是"组件启用判断"，语义上是更早的一层
# （_attach_* 调用，不是 D-Bus 方法），单独一个文件便于：
#   ① 测试时不用依赖 shell_model 的 ShellState
#   ② 复用到 OOBE / ming-settings 的"这个开关关了，入口要置灰"逻辑
#
# --- 契约 `:437-438` 的真相源规则 ---
#
# `components.topbar` 与 `topbar.enabled` 重复、`components.dock` 与 `dock.visible`
# 重复。契约明确"以 settings.json 为准（shell.json 是缓存视图）"。
# 本模块只读 `components.*`，不管真相源合并 —— 那是调用方的事（app_gtk.py
# 的 _attach_* 里先判 components.launcher，再判其它条件）。


def _section(settings, name):
    """安全取 settings[name]，失败返回空字典（调用方按"键缺失"处理）。"""
    if not isinstance(settings, dict):
        return {}
    section = settings.get(name)
    return section if isinstance(section, dict) else {}


def _as_bool(value, default):
    """把契约值规整成 bool。非 bool 类型一律回退 default（用户手改坏了）。"""
    return bool(value) if isinstance(value, bool) else default


def component_enabled(settings, component_name, default=True):
    """读 `components.<component_name>`，规整成 bool，缺失/非法回退默认值。
    
    契约 `:425-436`：components.launcher / osd / notifications / topbar / dock /
    desktop_icons / screensaver_inhibit，全部是 `b`（boolean）。
    
    参数：
      settings       — 完整 settings 字典（包含所有 section）
      component_name — 键名（不含 `components.` 前缀），如 "launcher"
      default        — 缺失/非法时的回退值（默认 True）
    
    返回：True / False（**只有**这两个值，不会是 truthy 的其它类型）。
    
    为什么 default=True：契约里除 `desktop_icons`（`:434` 默认 false）外，
    其余组件默认全部启用。调用方需要 False 时显式传 default=False。
    """
    components = _section(settings, "components")
    value = components.get(component_name)
    return _as_bool(value, default)


def launcher_enabled(settings):
    """`components.launcher`（契约 `:429`，默认 true）。
    
    契约明确：关闭后 Win 键无响应（仅企业模式）。
    """
    return component_enabled(settings, "launcher", default=True)


def osd_enabled(settings):
    """`components.osd`（契约 `:430`，默认 true）。
    
    OSD 提示（音量/亮度）。
    """
    return component_enabled(settings, "osd", default=True)


def notifications_enabled(settings):
    """`components.notifications`（契约 `:431`，默认 true）。
    
    通知守护总开关。关闭后 notify-send 无处可去（org.freedesktop.Notifications 不导出）。
    """
    return component_enabled(settings, "notifications", default=True)


def dock_enabled(settings):
    """`components.dock`（契约 `:433`，默认 true）。
    
    ⚠ 契约 `:437-438`：与 `dock.visible` 同步，后者为真相。
    调用方需自行合并两个开关（两个都开才真的显示）。
    """
    return component_enabled(settings, "dock", default=True)


def desktop_icons_enabled(settings):
    """`components.desktop_icons`（契约 `:434`，默认 false）。
    
    桌面图标层（开启后创建 _NET_WM_WINDOW_TYPE_DESKTOP 窗口）。
    """
    return component_enabled(settings, "desktop_icons", default=False)


def screensaver_inhibit_enabled(settings):
    """`components.screensaver_inhibit`（契约 `:435`，默认 true）。
    
    允许应用抑制锁屏（视频播放器等）。
    """
    return component_enabled(settings, "screensaver_inhibit", default=True)
