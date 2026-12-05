#!/usr/bin/env python3
# 职责：OSD 的**纯逻辑** —— 请求解析 / kind 归一化 / 数值格式化 / 音量步进 /
#       亮度步进。零 GTK、零 X、零文件 IO —— 可任何平台单测。
# 契约：docs/design/ming-desktop-dbus-api.md §1.6（ShowOSD 的 kind 冻结表与取值域）
#       docs/design/ming-desktop-config-schema.md §1.11（shell.osd_volume_* 步长）
# 状态：M7 —— 此前 osd.py 是骨架注释、apply_show_osd 恒 False。本文件是它的逻辑层。
# 负责人：ming-shell（桌面外壳）
#
# 为什么逻辑要单独成文件：
#   OSD 的错法很贵 —— 音量键按下去屏幕上什么都不出，用户以为键盘坏了。
#   而"该不该出、出什么数字、连按是刷新还是闪烁"全是纯算术，能穷举。
#   呈现层（osd.py）只负责建窗口和画。

#: 契约 §1.11 `shell.osd_volume_up` / `osd_volume_down` 的步长（百分比）。
#: 契约原文："音量 +5" / "音量 −5"。
VOLUME_STEP = 5

#: 契约 §1.11 `shell.osd_brightness_up` 的步长。契约原文："亮度 +10"。
BRIGHTNESS_STEP = 10

VOLUME_MIN = 0
VOLUME_MAX = 100
BRIGHTNESS_MIN = 0
BRIGHTNESS_MAX = 100

#: WM 通过 `$XDG_RUNTIME_DIR/ming/osd-request` 送来的**动作**名（不是 Settings1 的 kind）。
#: 两者不同：kind 是"显示什么"（契约 §1.6 的 11 种），动作是"用户按了什么"。
#: WM 只知道自己抓到了哪个键，不知道当前音量 —— 所以它送动作，shell 自己算数值。
OSD_ACTION_VOLUME_UP = "volume-up"
OSD_ACTION_VOLUME_DOWN = "volume-down"
OSD_ACTION_VOLUME_MUTE = "volume-mute"
OSD_ACTION_BRIGHTNESS_UP = "brightness-up"
OSD_ACTION_BRIGHTNESS_DOWN = "brightness-down"

#: 动作 → 显示用的 kind（契约 §1.6 的冻结名）。
#: 注意 `volume-mute` 落到 `volume-muted`（bool），其余是百分比 kind。
ACTION_KINDS = {
    OSD_ACTION_VOLUME_UP: "volume",
    OSD_ACTION_VOLUME_DOWN: "volume",
    OSD_ACTION_VOLUME_MUTE: "volume-muted",
    OSD_ACTION_BRIGHTNESS_UP: "brightness",
    OSD_ACTION_BRIGHTNESS_DOWN: "brightness",
}


def clamp_percent(value, low=0, high=100):
    """把数值钳到 [low, high]，并转成 int。

    为什么钳而不报错：这里处理的是**物理按键**。用户把音量加到 100 还继续按，
    正确行为是"停在 100 继续显示 100"，不是报 InvalidArgument。
    （对外的 D-Bus `ShowOSD` 仍然严格校验越界 —— 那是调用方 bug，见 shell_model。
     两者的区别：D-Bus 是程序在调，按键是人手在按。）
    """
    try:
        n = int(value)
    except (TypeError, ValueError):
        return low
    if n < low:
        return low
    if n > high:
        return high
    return n


def step_volume(current, delta=VOLUME_STEP):
    """当前音量 → 加减一步之后的音量（钳在 0–100）。

    `current is None`（读不到音量，例如 pactl 缺失）按 0 处理 ——
    至少"按了有反应"，而不是整条链路静默。
    """
    base = 0 if current is None else current
    return clamp_percent(clamp_percent(base) + int(delta),
                         VOLUME_MIN, VOLUME_MAX)


def step_brightness(current, delta=BRIGHTNESS_STEP):
    """亮度步进，同 step_volume 的口径。"""
    base = 0 if current is None else current
    return clamp_percent(clamp_percent(base) + int(delta),
                         BRIGHTNESS_MIN, BRIGHTNESS_MAX)


def parse_request(text):
    """解析 WM 送来的请求文件内容 → `(action, extra)` 或 `(None, 原因)`。

    格式（WM 侧 wm.c 的 `osd_write_request` 与本函数是同一份约定）：
        <action>\\n
    只认 ACTION_KINDS 里的五个动作。**空文件 / 未知动作一律返回 None** ——
    WM 写坏一次不能让 shell 崩，也不能让它显示一个凭空的数字。

    末尾 `\\r` / 空白会被裁掉（编辑器或工具可能加）。
    """
    if not isinstance(text, str):
        return None, "请求不是文本"
    line = text.strip().splitlines()[0].strip() if text.strip() else ""
    if not line:
        return None, "请求为空"
    if line not in ACTION_KINDS:
        return None, "未知动作 %r" % (line,)
    return line, ""


def kind_for_action(action):
    """动作 → 契约 §1.6 的 kind；未知动作返回 None。"""
    return ACTION_KINDS.get(action)


def format_percent(value):
    """百分比 kind 的显示文本。钳过再格式，绝不显示 105% 或 -3%。"""
    return "%d%%" % clamp_percent(value)


def label_for(kind, value):
    """`(kind, value)` → 显示文本。未知 kind 返回空串（呈现层据此不画文字）。

    `volume-muted` 的 value 是 bool（契约 §1.6）：True = 已静音。
    """
    if kind in ("volume", "brightness"):
        return format_percent(value)
    if kind == "volume-muted":
        return "已静音" if bool(value) else format_percent(0)
    if kind == "workspace":
        try:
            return "工作区 %d" % (int(value) + 1)
        except (TypeError, ValueError):
            return ""
    if kind in ("caps-lock", "num-lock"):
        return ("已开启" if bool(value) else "已关闭")
    if kind == "airplane":
        return ("飞行模式已开启" if bool(value) else "飞行模式已关闭")
    if kind == "night-light":
        return ("夜灯已开启" if bool(value) else "夜灯已关闭")
    if kind == "care-mode":
        return ("关怀模式已开启" if bool(value) else "关怀模式已关闭")
    return ""


def title_for(kind):
    """`kind` → 标题（图标位置旁的一行小字）。"""
    return {
        "volume": "音量",
        "volume-muted": "音量",
        "brightness": "亮度",
        "workspace": "工作区",
        "keyboard-layout": "键盘布局",
        "airplane": "飞行模式",
        "night-light": "夜灯",
        "caps-lock": "大写锁定",
        "num-lock": "数字锁定",
        "care-mode": "关怀模式",
    }.get(kind, "")


def icon_name_for(kind, value=None):
    """`kind` → 主题图标名（symbolic）。未知 kind 返回通用信息图标。

    **不内嵌位图**：走主题图标名，与 panel.py 的做法一致（避免硬编码资源路径）。
    """
    if kind == "volume":
        v = clamp_percent(value if value is not None else 0)
        if v == 0:
            return "audio-volume-muted-symbolic"
        if v < 34:
            return "audio-volume-low-symbolic"
        if v < 67:
            return "audio-volume-medium-symbolic"
        return "audio-volume-high-symbolic"
    if kind == "volume-muted":
        return ("audio-volume-muted-symbolic" if bool(value)
                else "audio-volume-high-symbolic")
    if kind == "brightness":
        return "display-brightness-symbolic"
    if kind == "workspace":
        return "preferences-desktop-workspaces-symbolic"
    if kind == "keyboard-layout":
        return "input-keyboard-symbolic"
    if kind == "airplane":
        return "airplane-mode-symbolic"
    if kind == "night-light":
        return "night-light-symbolic"
    if kind in ("caps-lock", "num-lock"):
        return "input-keyboard-symbolic"
    if kind == "care-mode":
        return "preferences-desktop-accessibility-symbolic"
    return "dialog-information-symbolic"


#: OSD 停留时长（毫秒）。契约未规定；2 秒是"看得清又不挡事"的经验值。
#: 连按时**重置**而不是叠加 —— 见 osd.py 的 show()。
VISIBLE_MS = 2000


def should_fade_out(elapsed_ms):
    """到点该不该收。抽成纯函数是为了让"2 秒"这条能被单测钉住。"""
    return int(elapsed_ms) >= VISIBLE_MS
