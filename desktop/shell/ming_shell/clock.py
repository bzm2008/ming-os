# 职责：顶栏时钟的**纯逻辑** —— 格式化（跟随 locale）与刷新节拍计算。
#       拆出来是为了能在没有 GTK / 没有 X 的机器上单测（macOS 上即可跑）。
# 契约：docs/design/ming-desktop-config-schema.md（§2 shell.json 的 panel.* 键）
# 状态：M3 第 1 步（每秒更新；秒数是否显示留给 panel.clock.show_seconds）
# 负责人：ming-shell（桌面外壳）
#
# 为什么用 strftime("%X") 而不是手写 "%H:%M"：
#   %X 是 **locale 的时间表示**（glibc 里由 LC_TIME 决定）。中文/日文 locale
#   下是 "14:03:22"，en_US 下是 "02:03:22 PM"。任务书要求"格式跟随 locale"，
#   所以必须走 %X（以及 %p 判断是否要单独显示上下午），不能写死 24 小时制。
import time

# 每秒刷新。用 GLib.timeout_add 的毫秒值。
TICK_MS = 1000


def locale_time_format(with_seconds=True):
    """返回当前 locale 的时间格式串。"""
    return "%X" if with_seconds else "%H:%M"


def format_now(timestamp=None, with_seconds=True, use_locale=True):
    """把时间戳格式化成顶栏显示文本。

    timestamp=None 时取当前时间。use_locale=False 时退化为 "%H:%M"
    （用于 locale 数据缺失、%X 返回空串的极端情形）。
    """
    if timestamp is None:
        timestamp = time.time()
    tm = time.localtime(timestamp)
    if use_locale:
        text = time.strftime(locale_time_format(with_seconds), tm)
        if text:
            return text
    return time.strftime("%H:%M" if not with_seconds else "%H:%M:%S", tm)


def ampm_marker(timestamp=None):
    """返回 locale 的上下午标记（如 "AM"/"PM"/"上午"）；locale 无此概念返回 ""。

    只在 %X 已经包含 AM/PM 时返回空串，避免重复显示。
    """
    if timestamp is None:
        timestamp = time.time()
    tm = time.localtime(timestamp)
    marker = time.strftime("%p", tm)
    if not marker:
        return ""
    full = time.strftime(locale_time_format(True), tm)
    if marker in full:
        return ""          # %X 已含标记，不要重复
    return marker


def seconds_until_next_tick(timestamp=None):
    """距离下一个整秒还有多少毫秒（用于把刷新对齐到秒边界）。"""
    if timestamp is None:
        timestamp = time.time()
    remainder = timestamp - int(timestamp)
    return max(1, int(round((1.0 - remainder) * 1000)))


def tick_text(previous, timestamp=None, with_seconds=True):
    """返回 (new_text, changed)。纯函数，便于单测"时钟真的在走"。"""
    new_text = format_now(timestamp, with_seconds=with_seconds)
    return new_text, new_text != previous
