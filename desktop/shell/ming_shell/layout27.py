"""Ming 27 底栏。所有尺寸均为 GTK 逻辑像素，X11 边界再转换。"""

from dataclasses import dataclass
import math
import re

from . import dock_model as model


LAYOUTS = ("split", "classic", "unified")


def layout_name(options):
    value = options.get("layout") if isinstance(options, dict) else None
    return value if value in LAYOUTS else "split"


SIZE_MODES = ("auto", "compact", "normal", "large", "custom")


def text_factor(value):
    if type(value) not in (float, int) or not math.isfinite(value):
        return 1.0
    return min(2.0, max(1.0, float(value)))


def text_styles(css, factor):
    """Apply only to typography. Do not scale the same px a second time."""
    factor=text_factor(factor)
    if factor==1:
        return css
    def replace(match):
        number=int(match.group(1))
        # The large decorative wallpaper clock is not a reading control.
        return f"font-size: {number * factor:g}px" if number<50 else match[0]
    adjusted=re.sub(r"font-size:\s*([0-9]+)px",replace,css)
    adjusted += (f"\n.ming27 .control27, .ming27 .control27 button {{ font-size: {14*factor:g}px; }}"
                 f"\n.ming27 .control27 .tile .detail {{ font-size: {12*factor:g}px; }}")
    if factor>=1.5:
        adjusted+="""
.ming27 .control27 .tile { padding: 6px 9px; }
.ming27 .control27 .meter { padding: 3px 8px; }
.ming27 .start-footer { padding: 10px 20px; }
.ming27 .power-actions { padding: 10px 0 16px; }
.ming27 .power-panel { padding: 22px 24px; }
"""
    return adjusted


def preferences(options):
    """旧设置中心只写 icon_size。无显式偏好时才启用智能尺寸。"""
    options = options if isinstance(options, dict) else {}
    size, opacity = options.get("icon_size"), options.get("opacity")
    mode = options.get("size_mode")
    if mode not in SIZE_MODES:
        mode = "custom" if type(size) is int else "auto"
    size = max(32, min(96, size)) if type(size) is int else 38
    opacity = max(35, min(100, opacity)) if type(opacity) is int else 94
    return dict(size_mode=mode, icon_size=size, opacity=opacity)


@dataclass(frozen=True)
class Layout:
    left: tuple
    middle: tuple
    right: tuple
    icon: int
    gap: int
    capacity: int
    inset: int
    compact: bool
    minimal: bool
    monitor: tuple
    text_scale: float = 1.0
    mode: str = "split"

    @property
    def joined(self):
        return self.mode != "split"

    @property
    def surface(self):
        """The app window owns the whole frame in either continuous mode."""
        if not self.joined:
            return self.middle
        x, y, _, height = self.left
        return x, y, self.right[0] + self.right[2] - x, height

    @property
    def rectangles(self):
        return (self.surface,) if self.joined else (self.left, self.middle, self.right)

    @property
    def stride(self):
        return self.icon + self.gap

    @property
    def reserve(self):
        return self.left[3] + self.inset

    @property
    def middle_y(self):
        return self.left[1] + self.left[3] // 2

    @property
    def hit(self):
        return 48 if self.icon >= 44 and not self.compact else 44

    @property
    def start(self):
        x, _, width, _ = self.left
        if self.minimal:
            return x + width // 2, self.middle_y
        step = 2 if self.compact else 4
        return x + (width - 2 * self.hit - 3 * step) // 2, self.middle_y

    @property
    def overview(self):
        if not self.minimal:
            return self.left[0] + self.left[2] - (self.start[0] - self.left[0]), self.middle_y

    @property
    def control(self):
        # 网络、电量、时间均可打开，选取不受电池与更新提醒影响的时钟。
        return self.right[0] + self.right[2] - (38 if self.minimal else 75), self.middle_y

    @property
    def safe_edge(self):
        return 16 if self.joined else max(16, self.left[0] - self.monitor[0])

    @property
    def panel_left(self):
        # Align Start to the actual button group, independently of popup width.
        return max(self.safe_edge, min(self.left[0] - self.monitor[0],
                                      self.monitor[2] - self.safe_edge - self.panel_width))

    @property
    def panel_width(self):
        return min(round(536+244*(self.text_scale-1)), self.monitor[2] - 2 * self.safe_edge)

    @property
    def panel_bottom(self):
        return self.reserve + 14

    @property
    def power(self):
        return (self.monitor[0] + self.panel_left + self.panel_width - 64,
                self.monitor[1] + self.monitor[3] - self.panel_bottom - 31)

    def center(self, index, separator_before=8):
        """中段第 index 项的逻辑坐标。无分隔线或设置不在默认位置时传 None 或实际序号。"""
        x, _, width, _ = self.middle
        count = (width - self.extra) // self.stride
        if not 0 <= index < count:
            raise IndexError(index)
        split = not self.compact and separator_before is not None and 0 < separator_before < count
        left = (self.extra - (12 if split else 0)) // 2
        if split and index >= separator_before:
            left += 12
        return x + left + index * self.stride + self.stride // 2, self.middle_y

    @property
    def extra(self):
        return 8 if self.minimal else 14 if self.compact else 26

    @property
    def center_width(self):
        return min(round(372+262*(self.text_scale-1)), self.monitor[2] - 2 * self.safe_edge)

    def popup_offset(self, anchor, width):
        """anchor 位于状态段内部，弹层左右安全边距以当前显示器为准。"""
        end = self.monitor[0] + self.monitor[2] - self.safe_edge
        if self.mode == "unified":
            end = min(end, max(self.right[0] + self.right[2],
                               self.monitor[0] + self.safe_edge + width))
        return round(end - width / 2 - self.right[0] - anchor)

    def strut(self, scale=1):
        x, _, _, h = self.left
        end = self.right[0] + self.right[2]
        return [0, 0, 0, (h + self.inset) * scale] + [0] * 6 + [x * scale, end * scale - 1]


def layout(monitor, count, options=None, text_scale=1.0):
    x, y, width, height = monitor
    prefs = preferences(options)
    text_scale = text_factor(text_scale)
    mode = prefs["size_mode"]
    if mode == "auto":
        mode = "compact" if width < 1160 or height < 680 else "normal"
    minimal = width < 720
    icon = {"compact": 32, "normal": 38, "large": 44}.get(mode, prefs["icon_size"])
    compact = minimal or icon < 36 or width < 960
    if minimal:
        edge, inset, h, left, right, icon, gap = 6, 8, 48, 48, 114, 30, 14
    elif compact:
        edge, inset, left, right = 12, 12, 148, 222
        h, gap = max(52, icon + 20), 12
    elif icon >= 44:
        edge, inset, h, left, right, gap = 20, 16, icon + 24, 176, 268, 12
    else:
        edge, inset, h, left, right, gap = 20, 16, icon + 22, 160, 252, 12
    if not minimal and text_scale>1:
        # Keep ten default icons at 1024 as long as their 44 px hit
        # areas still fit. Small layouts recover the space from the gaps.
        spare = max(0,width - left - right - 4*edge - 26 - 10*(icon+gap))
        right += min(round((text_scale-1)*42),spare)
    style = layout_name(options)
    if style == "classic":
        edge = inset = 0
    gutter = edge if style == "split" else 0
    lo = edge + left + gutter
    hi = width - edge - right - gutter
    # 两端留白和分隔线。中心区先居中，必要时向左平移让出状态栏。
    extra = 8 if minimal else 14 if compact else 26
    capacity = max(1, (hi - lo - extra) // (icon + gap))
    middle = extra + min(max(count, 1), capacity) * (icon + gap)
    start = min(max(lo, (width - middle) // 2), hi - middle)
    if style == "classic":
        start = left
    elif style == "unified":
        edge = (width - left - right - middle) // 2
        start = edge + left
    right_x = start + middle if style == "unified" else width - edge - right
    bottom = y + height - h - inset
    return Layout((x + edge, bottom, left, h), (x + start, bottom, middle, h),
                  (x + right_x, bottom, right, h),
                  icon, gap, capacity, inset, compact, minimal, monitor, text_scale, style)


def fold(items, capacity):
    """只折叠显示，不改固定顺序。保留原有“更多”的全部子项。"""
    if len(items) <= capacity:
        return items
    kept = items[:capacity - 1]
    hidden = []
    for item in items[capacity - 1:]:
        hidden.extend(item.folded if item.overflow else [item])
    return kept + [model.DockItem(
        key=model.OVERFLOW_KEY, app_id=model.OVERFLOW_KEY, name="更多",
        icon="view-more-symbolic", count=len(hidden), overflow=True, folded=hidden)]
