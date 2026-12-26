"""多任务视图的筛选、分页和布局，不依赖 GTK 或显示服务器。"""

from dataclasses import dataclass

from . import dock_model


PAGE_SIZE = 4


@dataclass(frozen=True)
class Task:
    xid: int
    title: str
    app_id: str
    icon: str
    closable: bool


def eligible(window, current, workspace, hidden, excluded):
    if not window.xid or window.xid in excluded or not dock_model.is_dockable(window):
        return False
    if hidden or workspace not in (None, current, 0xffffffff):
        return False
    private = {"ming-lock", "ming-greeter", "ming-lightdm-greeter", "ming-shell"}
    return not ({window.wm_instance.lower(), window.wm_class.lower()} & private)


def decode_title(data):
    if not isinstance(data, bytes):
        return ""
    return " ".join(data.split(b"\0")[0].decode("utf-8", "replace").split())[:256]


def task_for(window, title, entries, closable, application_id=""):
    """只在读过窗口标题和应用标识之后，才排除完全无名的辅助窗口。"""
    app_id = dock_model.resolve_app(window.wm_instance, window.wm_class, entries) or application_id.strip()
    entry = entries.get(app_id)
    caption = title.strip() or window.title.strip()
    if not caption and entry:
        caption = entry.display_name
    caption = caption or window.wm_class or window.wm_instance or app_id
    if not caption:
        return None
    return Task(window.xid, caption, app_id, entry.icon if entry else "", closable)


def task_size(width, height, reserved):
    """以 465 × 308 为上限，底部让出三段栏；两行标题各留 48px。"""
    tile_width = max(128, min(465, (width - 114) // 2))
    tile_height = max(64, min(308, (height - reserved - 180) // 2))
    return tile_width, tile_height


def browse(selected, count, delta):
    if not count:
        return 0
    if abs(delta) == PAGE_SIZE:
        page = min((count - 1) // PAGE_SIZE, max(0, selected // PAGE_SIZE + delta // PAGE_SIZE))
        return min(count - 1, page * PAGE_SIZE + selected % PAGE_SIZE)
    return (selected + delta) % count
