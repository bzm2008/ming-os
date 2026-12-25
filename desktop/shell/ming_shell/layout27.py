"""Ming 27 底栏。所有尺寸均为 GTK 逻辑像素，X11 边界再转换。"""

from dataclasses import dataclass

from . import dock_model as model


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

    def strut(self, scale=1):
        x, _, _, h = self.left
        end = self.right[0] + self.right[2]
        return [0, 0, 0, (h + self.inset) * scale] + [0] * 6 + [x * scale, end * scale - 1]


def layout(monitor, count):
    x, y, width, height = monitor
    minimal = width < 720
    compact = width < 1160 or height < 680
    if minimal:
        edge, inset, h, left, right, icon, gap = 5, 7, 48, 42, 88, 30, 5
    elif compact:
        edge, inset, h, left, right, icon, gap = 10, 10, 56, 130, 188, 36, 8
    else:
        edge, inset, h, left, right, icon, gap = 22, 19, 68, 179, 287, 44, 16
    lo = edge + left + edge
    hi = width - edge - right - edge
    # 两端留白和分隔线。中心区先居中，必要时向左平移让出状态栏。
    extra = 8 if minimal else 14 if compact else 33
    capacity = max(1, (hi - lo - extra) // (icon + gap))
    middle = extra + min(max(count, 1), capacity) * (icon + gap)
    start = min(max(lo, (width - middle) // 2), hi - middle)
    bottom = y + height - h - inset
    return Layout((x + edge, bottom, left, h), (x + start, bottom, middle, h),
                  (x + width - edge - right, bottom, right, h),
                  icon, gap, capacity, inset, compact, minimal)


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
