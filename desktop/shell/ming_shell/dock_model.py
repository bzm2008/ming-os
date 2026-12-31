# 职责：dock 的**全部纯逻辑** —— .desktop 解析、WM_CLASS → 应用解析、运行中窗口
#       分组（同 class 多窗口合并）、dock 项排序、点击激活决策、多窗口循环切换、
#       _NET_ACTIVE_WINDOW 高亮判定、角标文本规则、dock 项的像素布局与 strut。
#       **本文件不 import gi / 不读文件 / 不建窗口 / 不连 X** —— 因此 macOS 与
#       CI 上能跑，gpuhome 停机时也照样能验证策略。
# 契约：docs/design/ming-desktop-config-schema.md
#         §1.4 dock.*（visible/position/icon_size/hide_mode/hide_delay/show_delay/
#              autohide_zone/zoom/zoom_max/magnification/indicator_style/
#              show_running/show_workspaces/show_trash/show_separator/pinned/max_items）
#         §2.3 dock 布局（pinned a(ss) / pinned_version / recent / hidden_overflow，
#              默认固定项 6 条，launcher 不可移除，失效 .desktop 保留但置灰）
#         §5.2 color-dock-bg、§5.6 shadow-dock、§5.8 z-dock、§5.5 size-dock-item
#       docs/design/ming-desktop-ewmh-matrix.md
#         §2.2 _NET_CLIENT_LIST（manage 序，**不随激活重排**）
#         §2.3 _NET_CLIENT_LIST_STACKING（真实叠放序，b63577b 起读 query_tree）
#         §2.4 _NET_ACTIVE_WINDOW
#         §5.9 _NET_WM_ICON 回退链与"唯一占位图标"
#         §6.4 WM_CLASS 匹配优先级
# 状态：M3 第 2 步（dock 的策略层；GTK 呈现在 dock.py）
# 负责人：ming-shell（桌面外壳）
#
# --- 为什么策略与 GTK 必须分开（沿用通知守护的结论，不是洁癖）---
#
# 1) 验收环境不齐：macOS 上没有 X server、没有 PyGObject；gpuhome 余额不足。
#    策略层要是长在 Gtk.Window 上，这一整块就**一条都测不了**。
# 2) dock 的 bug 全在策略里：分组写错 → 同一个应用出现 5 个图标；排序写错 →
#    图标顺序每次点击都在跳（用户无法形成肌肉记忆）；循环切换不回绕 → 最后一个
#    窗口成为死路（正好是我们要修的"没有入口"缺陷的翻版）。这些都能用纯函数钉死。
# 3) dock 是**最基本**的应用入口：复盘确认 shell 崩溃时用户没有任何启动入口，
#    且 Win 键链路（xcb_grab_key）从未接上。策略层能单测 = 这条生命线能回归。
#
# --- 三条用户明确要求怎么落到这里 ---
#
# ① 不做 plank 的"鼠标划过放大"：契约 §1.4 有 dock.zoom/zoom_max/magnification，
#    本实现**保留键位兼容但默认关闭**（见 DEFAULT_SETTINGS 的 zoom=False），
#    且布局函数 layout_items() 不提供任何"按 hover 位置插值尺寸"的入口 ——
#    没有这个函数，呈现层就不可能偷偷做出放大动效（老机器卡）。
# ② 间距/圆角/hover 高亮走令牌：模型只吃**数值**（item_size/spacing 由调用方从
#    tokens.json 取），本文件不出现任何像素常量作为"设计值"；_FALLBACK 只在
#    令牌缺失时兜底。见 tokens.py:get_size 与 dock.py 的 build_stylesheet()。
# ③ 同应用多窗口合并成一个图标 + 角标数字：见 group_windows() / DockItem.count
#    与 badge_text()。
import os
import shlex

# ---------------------------------------------------------------------------
# 常量：契约 §2.3 冻结的默认固定项（首次登录写入，顺序即显示顺序）
# ---------------------------------------------------------------------------
# (app_id, desktop_file)。launcher 始终第一项且不可移除（Set 时返回
# InvalidArgument），这里用 UNREMOVABLE_APP_IDS 表达同一条规则。
DEFAULT_PINNED = (
    ("os.ming.app.launcher", "ming-launcher.desktop"),
    ("os.ming.app.files", "ming-files.desktop"),
    ("os.ming.app.browser", "ming-browser.desktop"),
    ("os.ming.app.terminal", "ming-terminal.desktop"),
    ("os.ming.app.store", "ming-store.desktop"),
    ("os.ming.app.settings", "ming-settings.desktop"),
)
UNREMOVABLE_APP_IDS = ("os.ming.app.launcher",)

# 契约 §2.3 的 pinned 结构版本（升级时迁移）。
PINNED_VERSION = 1

# 契约 §1.4 的范围（校验用；越界回退默认值，不崩溃）。
ICON_SIZE_MIN, ICON_SIZE_MAX, ICON_SIZE_DEFAULT = 32, 96, 48
MAX_ITEMS_MIN, MAX_ITEMS_MAX, MAX_ITEMS_DEFAULT = 4, 24, 12
POSITIONS = ("bottom", "left", "right")
HIDE_MODES = ("never", "intellihide", "autohide")
INDICATOR_STYLES = ("dot", "bar", "underline", "none")

# 契约 §1.4 全部 dock.* 键的默认值（**settings.json**，用户偏好）。
# 逐条对应契约表格；测试 test_dock_model.py 里有一条用例把这些键与契约原文对齐。
DEFAULT_SETTINGS = {
    "visible": True,
    "position": "bottom",
    "icon_size": ICON_SIZE_DEFAULT,
    "hide_mode": "intellihide",
    "hide_delay": 300,
    "show_delay": 120,
    "autohide_zone": 4,
    # ⚠ 与契约默认值**不同**：契约写 true，这里默认 False。
    # 依据是用户的明确要求"不做 plank 那种鼠标划过放大（老机器卡）"。
    # 键保留（契约兼容、设置页仍可开），但出厂默认关。见文件头 ①。
    "zoom": False,
    "zoom_max": 140,
    "magnification": 0,
    "indicator_style": "dot",
    "show_running": True,
    "show_workspaces": False,
    "show_trash": True,
    "show_separator": True,
    "max_items": MAX_ITEMS_DEFAULT,
}

# 角标上限：>99 显示 "99+"。理由见 badge_text()。
BADGE_MAX = 99

# 点击决策的四种结果。
ACTION_LAUNCH = "launch"
ACTION_ACTIVATE = "activate"
ACTION_CYCLE = "cycle"
ACTION_NONE = "none"

# dock 项所属区（决定分隔线与排序）。
REGION_PINNED = "pinned"
REGION_RUNNING = "running"
REGION_TRASH = "trash"

# 右键菜单动作（呈现层按这些字符串分派，不自己判断能不能做）。
MENU_PIN = "pin"
MENU_UNPIN = "unpin"
MENU_NEW_WINDOW = "new-window"
MENU_CLOSE_ALL = "close-all"
MENU_OPEN_TRASH = "open-trash"

# 回收站的启动约定：呈现层见到这个 argv 就用 Gio 打开 trash://，
# 不依赖某个具体的文件管理器可执行文件是否存在。
TRASH_EXEC = ("gio", "open", "trash://")

# 回收站项的固定 key / 图标名（契约 §1.4 show_trash 默认 true）。
TRASH_KEY = "os.ming.app.trash"
TRASH_ICON = "user-trash-symbolic"

# 契约 §5.9：**唯一一个**占位图标（"不得有多种占位"）。
PLACEHOLDER_ICON = "application-x-executable-symbolic"


# ---------------------------------------------------------------------------
# .desktop 解析（契约 §2.3 引用 .desktop；字段语义见 Desktop Entry Spec）
# ---------------------------------------------------------------------------
class DesktopEntry:
    """一个 .desktop 文件的只读视图。

    `app_id` 是 dock 的**主键**：settings 的 dock.pinned 与 shell.json 的
    dock.pinned 都按它索引（契约 §2.3）。本类不读文件 —— 文本由调用方传入。
    """

    __slots__ = ("app_id", "desktop_file", "name", "generic_name", "icon",
                 "exec_argv", "startup_wm_class", "no_display", "terminal",
                 "type", "missing_name", "missing_icon", "hidden",
                 "keywords", "only_show_in", "not_show_in", "categories", "try_exec",
                 "source_digest", "declared_type")

    def __init__(self, app_id=None, desktop_file=None, name="", generic_name="",
                 icon="", exec_argv=None, startup_wm_class="", no_display=False,
                 terminal=False, type_="Application", hidden=False,
                 keywords=None, only_show_in=None, not_show_in=None, categories=None, try_exec=""):
        self.app_id = app_id or ""
        self.desktop_file = desktop_file or ""
        self.name = name
        # 契约 §5.9 回退链要求"缺 Icon 时用占位图标"，所以两个 missing_*
        # 标志必须被显式记录，而不是用空字符串让上层去猜。
        self.missing_name = not bool(name)
        self.missing_icon = not bool(icon)
        self.generic_name = generic_name
        self.icon = icon or PLACEHOLDER_ICON
        self.exec_argv = list(exec_argv or [])
        self.startup_wm_class = startup_wm_class or ""
        self.no_display = no_display
        self.terminal = terminal
        self.type = type_
        # --- 启动器需要的三个字段（M3 第 4 步新增；dock 不读，保持向后兼容）---
        # Hidden=true：规范语义是"该条目已被删除/屏蔽"，与 NoDisplay（存在但
        # 不该出现在菜单里）**不是**同一件事，所以必须分开记，不能合并成一个
        # "不可见"位（契约 §1.1 的过滤要求两者都排，但排的理由不同）。
        self.hidden = bool(hidden)
        # Keywords 是分号分隔的本地化关键词列表（规范：`Keywords=edit;text;`）。
        # 空串 → []（不是 [""]），否则搜索会匹配到每一个条目。
        self.keywords = list(keywords or [])
        # OnlyShowIn / NotShowIn 是桌面环境过滤（规范）。契约没要求启动器按它们
        # 过滤，但**必须解析出来**，否则呈现层会自己 split，两处规则就分叉了。
        self.only_show_in = list(only_show_in or [])
        self.not_show_in = list(not_show_in or [])
        self.categories = list(categories or [])
        self.try_exec = try_exec
        self.source_digest = None
        self.declared_type = type_

    @property
    def display_name(self):
        """给用户看的名字：Name 缺失时退到 GenericName，再退到 app_id 尾段。"""
        if self.name:
            return self.name
        if self.generic_name:
            return self.generic_name
        return app_id_tail(self.app_id) or self.app_id

    def __repr__(self):                          # 便于失败信息可读
        return "<DesktopEntry %s name=%r icon=%r>" % (
            self.app_id, self.name, self.icon)


def app_id_tail(app_id):
    """`os.ming.app.files` → `files`（契约 §6.4 的"文件名（去 .desktop）"一级）。"""
    if not app_id:
        return ""
    return str(app_id).rsplit(".", 1)[-1]


def desktop_stem(desktop_file):
    """`ming-files.desktop` → `ming-files`；也接受绝对路径。"""
    if not desktop_file:
        return ""
    base = os.path.basename(str(desktop_file))
    if base.endswith(".desktop"):
        base = base[:-len(".desktop")]
    return base


# Exec 行里的字段码（Desktop Entry Spec §The Exec key）。
# %i 单独处理（展开成两个参数 --icon <icon>），其余直接丢弃。
_FIELD_CODES_SINGLE = set("fFuUdDnNickvm")
_FIELD_CODE_ICON = "i"


def parse_exec(text):
    """把 `Exec=` 的值解析成 argv（去掉字段码）。

    `ming-files %U` → ["ming-files"]；`sh -c "a b" %f` → ["sh", "-c", "a b"]。
    畸形（引号不闭合）时回退到朴素空白切分 —— 绝不抛异常（T-ICC-14 的同款要求）。
    """
    text = (text or "").strip()
    if not text:
        return []
    try:
        parts = shlex.split(text)
    except ValueError:
        parts = text.split()
    argv = []
    for part in parts:
        if part.startswith("%") and len(part) == 2:
            code = part[1]
            if code == _FIELD_CODE_ICON:
                # %i 展开成两个参数：--icon <Icon 值>。没有 Icon 时整段省略。
                continue
            if code in _FIELD_CODES_SINGLE:
                continue
            if code == "%":
                argv.append("%")
                continue
        argv.append(part)
    return argv


def parse_desktop(text, app_id=None, desktop_file=None):
    """解析 .desktop 文本 → DesktopEntry。

    只认 `[Desktop Entry]` 组（后续组如 `[Desktop Action new-window]` 忽略：
    dock 不需要动作列表）。键名大小写不敏感（规范如此）。
    缺 Name → missing_name=True；缺 Icon → missing_icon=True 且 icon 取占位。
    """
    fields = {}
    in_main = False
    for raw in (text or "").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("[") and line.endswith("]"):
            group = line[1:-1].strip()
            in_main = (group == "Desktop Entry")
            continue
        if not in_main:
            continue
        if "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip().lower()
        # 同名键取**第一次**出现（规范：后面的重复键应被忽略）。
        if key not in fields:
            fields[key] = value.strip()

    if not fields:
        # 空文件 / 没有 [Desktop Entry] 组：仍然返回一个对象（缺 Name/Icon 的
        # 组合），让上层按"已失效"处理，而不是让调用方处理 None。
        return DesktopEntry(app_id=app_id, desktop_file=desktop_file)

    entry = DesktopEntry(
        app_id=app_id or desktop_stem(desktop_file),
        desktop_file=desktop_file or "",
        name=fields.get("name", ""),
        generic_name=fields.get("genericname[zh_cn]") or fields.get("genericname[zh]")
                     or fields.get("genericname", ""),
        icon=fields.get("icon", ""),
        exec_argv=parse_exec(fields.get("exec", "")),
        startup_wm_class=fields.get("startupwmclass", ""),
        no_display=_as_bool(fields.get("nodisplay", "")),
        terminal=_as_bool(fields.get("terminal", "")),
        type_=fields.get("type", "Application") or "Application",
        hidden=_as_bool(fields.get("hidden", "")),
        keywords=parse_list(fields.get("keywords", "")) + parse_list(
            fields.get("keywords[zh_cn]") or fields.get("keywords[zh]", "")),
        categories=parse_list(fields.get("categories", "")),
        try_exec=fields.get("tryexec", ""),
        only_show_in=parse_list(fields.get("onlyshowin", "")),
        not_show_in=parse_list(fields.get("notshowin", "")),
    )
    entry.declared_type = fields.get("type", "")
    return entry


def parse_list(text):
    """分号分隔的列表键（`Keywords=edit;text;`）→ list[str]。

    规范要点（Desktop Entry Spec §List Values）：
      · 分隔符是 `;`，**尾随分号必须有**（`a;b;`），所以 split 后要丢掉空段
      · 转义 `\\;` 表示字面分号（少见，但畸形文件里会出现）
    空串 → []（**不是** [""]）：否则每个条目都会"匹配"空关键词。
    """
    text = (text or "").strip()
    if not text:
        return []
    # 先把转义的分号换成占位符，split 后再换回来（避免被当分隔符）。
    _ESCAPED = "\x00SEMI\x00"
    text = text.replace("\\;", _ESCAPED)
    parts = [part.strip().replace(_ESCAPED, ";") for part in text.split(";")]
    return [part for part in parts if part]


# bool 键的字符串字面量（大小写不敏感）。契约 §0.4 的 `b` 类型在 JSON 里是
# 真正的 boolean，但 settings.json 可能被人手改成 "false" / "0" / "off"，
# 也可能来自 D-Bus 的字符串参数 —— bool("false") 是 True，用户以为关了其实开着，
# 这是**最坏的一类 bug**（静默反向）。所以所有 b 键统一走 _as_bool 解析。
_TRUE_LITERALS = ("true", "1", "yes", "on")
_FALSE_LITERALS = ("false", "0", "no", "off", "")


def _as_bool(value, default=False):
    """把任意值解析成 bool（**不**用 bool() 的"非空即真"语义）。

    True/False 原样；数字按 0/非 0；字符串按 _TRUE_LITERALS / _FALSE_LITERALS
    （大小写不敏感、去首尾空白）；其它无法识别的值 → default（契约 §0.1
    "读到未知值 → 回退默认值，不崩溃"）。
    """
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    if isinstance(value, (int, float)):
        return value != 0
    text = str(value).strip().lower()
    if text in _TRUE_LITERALS:
        return True
    if text in _FALSE_LITERALS:
        return False
    return default


def entry_from_pinned(app_id, desktop_file):
    """固定项但 .desktop 不存在时的占位条目（契约 §2.3）。

    契约原文：**保留条目**但在 UI 上显示为"已失效"（灰色 + 可移除），
    **不**自动删除（用户可能只是暂时卸载，重装后应恢复）。
    所以这里返回的对象 missing_name/missing_icon 都是 True，且 exec_argv 为空
    —— 点击它会得到 ACTION_NONE（见 decide_click），不会去执行不存在的文件。
    """
    return DesktopEntry(app_id=app_id, desktop_file=desktop_file)


# ---------------------------------------------------------------------------
# WM_CLASS → 应用解析（契约 §6.4 的优先级链）
# ---------------------------------------------------------------------------
def normalize_wm_class(instance, klass):
    """规整 WM_CLASS 的两个字符串，处理三种畸形（契约 §6.4 边界）。

    输入可能是：正常双串 ("ming-files", "Ming-Files")；只有一个串（畸形，
    规范要求两个 `\\0` 结尾的串）；或其中一个为空。
    返回 (instance, klass)，两者都是 str（可能为空串）。
    """
    def _clean(value):
        if value is None:
            return ""
        if isinstance(value, (bytes, bytearray)):
            value = bytes(value).decode("utf-8", "replace")
        # WM_CLASS 里可能夹着 NUL 残留（ctypes 读回来的常见形态）。
        return str(value).replace("\x00", "").strip()

    instance, klass = _clean(instance), _clean(klass)
    # 畸形：只给了一个串 → 按规范"instance 小写、class 首字母大写"的惯例，
    # 把它当 class（显示用），instance 同值。
    if instance and not klass:
        return instance, instance
    if klass and not instance:
        return klass, klass
    return instance, klass


def _entry_match_keys(entry):
    """一个条目的候选匹配键，按契约 §6.4 的优先级分层。

    返回 [(priority, key)]，priority 越小越优先：
      0 = StartupWMClass（.desktop 里显式声明，最高优先）
      1 = .desktop 文件名（去 .desktop）
      2 = app_id 尾段（如 os.ming.app.files → files）
    """
    # 六个工具只能经 _tool_app 认领窗口。共享类、文件名和 photos 等
    # 通用短名都不能单独证明某个页面正在运行。
    if entry.startup_wm_class == "ming-tools" and entry.app_id in _TOOL_IDS:
        return []
    keys = []
    if entry.startup_wm_class:
        keys.append((0, entry.startup_wm_class))
    stem = desktop_stem(entry.desktop_file)
    if stem:
        keys.append((1, stem))
    tail = app_id_tail(entry.app_id)
    if tail:
        keys.append((2, tail))
    return keys


# 六个入口共用一个 GTK 窗口。只识别 ui.py 的固定页面名，不根据文件名、
# 标题片段、固定顺序或启动先后推测当前页面。
MING_TOOL_PAGES = {
    "便签与待办 · 铭笺": "notes",
    "日历提醒 · 铭记": "calendar",
    "照片 · 铭览": "photos",
    "视频 · 铭影": "video",
    "压缩解压 · 铭解": "archive",
    "打印扫描 · 铭印": "print",
}
_TOOL_IDS = frozenset("os.ming.app." + page for page in MING_TOOL_PAGES.values())


def is_ming_tools(instance, klass):
    return instance == "ming-tools" and klass in ("ming-tools", "Ming-tools", "os.ming.Tools")


def _tool_app(title, entries):
    page = MING_TOOL_PAGES.get(title)
    if page:
        app_id = "os.ming.app." + page
        argv = ["/usr/local/bin/ming-tools", "--page", page]
        if page in ("photos", "video", "archive"):
            argv.append("--")
        for entry in _ordered_entries(entries):
            if (entry.app_id == app_id and entry.name == title
                    and os.path.basename(entry.desktop_file) == "ming-" + page + ".desktop"
                    and entry.startup_wm_class == "ming-tools" and entry.exec_argv == argv
                    and entry.type == "Application" and not entry.hidden and not entry.no_display):
                return app_id
    # 入口未安装、不可用或标题未知时仍然可切回窗口，不能命中字典序首项。
    return "wmclass:ming-tools"


def resolve_app(instance, klass, entries):
    """把 (WM_CLASS.instance, WM_CLASS.class) 映射到 app_id（契约 §6.4）。

    优先级（逐级降级，全部失败也不抛）：
      1. StartupWMClass 精确（对 class 或 instance 任一命中）
      2. class 精确匹配（.desktop 文件名 / app_id 尾段）
      3. instance 精确匹配（同上）
      4. 以上三者的大小写不敏感版本
      5. 兜底：`wmclass:<class 小写>` —— 契约要求"不得因为匹配失败就不显示窗口"，
         且"失败则用 WM_CLASS.class 原样显示"。兜底 key 稳定，所以同一个
         未知应用的多窗口仍然会被**合并成一个** dock 项（分组不依赖匹配成功）。

    entries 可以是 {app_id: DesktopEntry} 或 DesktopEntry 的序列。遍历顺序
    固定（按 app_id 排序），保证同一输入永远得到同一结果。
    """
    instance, klass = normalize_wm_class(instance, klass)
    candidates = _ordered_entries(entries)
    if not klass and not instance:
        return ""

    # 契约的匹配顺序是"先 class 后 instance"，但 StartupWMClass 单独最高。
    # ⚠ 扫描顺序：**priority 在外层、case_sensitive 在内层**。
    # 反过来（case_sensitive 在外层）会让"大小写敏感的 1/2 层"压过
    # "大小写不敏感的 0 层" —— 例如 StartupWMClass=Navigator 与文件名
    # navigator.desktop 竞争时，后者会抢先命中，与"0 层永远压过 1/2 层"矛盾。
    # 正确的语义是：**同一个 priority 层内**才分大小写敏感/不敏感两轮，
    # 全部层扫完才降级到下一个 priority。
    for target, priority in ((klass, 0), (instance, 0),
                             (klass, 1), (klass, 2),
                             (instance, 1), (instance, 2)):
        if not target:
            continue
        for case_sensitive in (True, False):
            for entry in candidates:
                for key_priority, key in _entry_match_keys(entry):
                    if key_priority != priority:
                        continue
                    hit = (key == target) if case_sensitive else (
                        key.lower() == target.lower())
                    if hit:
                        return entry.app_id

    # 兜底（契约 §6.4）：用 WM_CLASS.class 原样显示，key 用其小写形式。
    return "wmclass:" + (klass or instance).lower()


def _ordered_entries(entries):
    """把 entries 规整成按 app_id 排序的列表（保证解析确定）。"""
    if not entries:
        return []
    if isinstance(entries, dict):
        items = [entries[key] for key in sorted(entries)]
    else:
        items = list(entries)
    return sorted(items, key=lambda e: e.app_id or "")


# ---------------------------------------------------------------------------
# 运行中的窗口（从 _NET_CLIENT_LIST + WM_CLASS 推导）
# ---------------------------------------------------------------------------
class WindowInfo:
    """一个 managed 窗口的只读视图（由 dock.py 从 X 读到后构造）。

    `window_type` / `skip_taskbar` 用于**展示层过滤**：契约 §2.2 明确
    "_NET_CLIENT_LIST 含全部 managed 窗口，任务栏过滤是 PAGER 的责任"
    （依据 window type 与 SKIP_TASKBAR），所以过滤在模型里做，不在 WM 里做。
    """

    __slots__ = ("xid", "wm_instance", "wm_class", "ming_tools", "title", "skip_taskbar",
                 "window_type", "has_icon")

    def __init__(self, xid, wm_instance="", wm_class="", title="",
                 skip_taskbar=False, window_type="", has_icon=False):
        self.xid = int(xid)
        # 单串会被 normalize_wm_class 补成双串，故必须先核实原始字段。
        self.ming_tools = is_ming_tools(wm_instance, wm_class)
        instance, klass = normalize_wm_class(wm_instance, wm_class)
        self.wm_instance = instance
        self.wm_class = klass
        self.title = title or ""
        self.skip_taskbar = bool(skip_taskbar)
        self.window_type = window_type or ""
        self.has_icon = bool(has_icon)

    def __repr__(self):
        return "<WindowInfo 0x%x %s>" % (self.xid, self.wm_class or "?")


# dock 不该显示的窗口类型（契约 §2.2 授权 PAGER 过滤；§5.9 的同款清单）。
_HIDDEN_WINDOW_TYPES = (
    "_NET_WM_WINDOW_TYPE_DOCK",
    "_NET_WM_WINDOW_TYPE_DESKTOP",
    "_NET_WM_WINDOW_TYPE_TOOLTIP",
    "_NET_WM_WINDOW_TYPE_NOTIFICATION",
    "_NET_WM_WINDOW_TYPE_DROPDOWN_MENU",
    "_NET_WM_WINDOW_TYPE_POPUP_MENU",
    "_NET_WM_WINDOW_TYPE_MENU",
    "_NET_WM_WINDOW_TYPE_COMBO",
    "_NET_WM_WINDOW_TYPE_SPLASH",
    "_NET_WM_WINDOW_TYPE_TOOLBAR",
    "_NET_WM_WINDOW_TYPE_UTILITY",
)


def is_dockable(window):
    """这个窗口是否应该在 dock 里占一项。

    排除：SKIP_TASKBAR（契约 §3.3 / T-STA-17）、以及本不该出现在任务栏的
    window type（dock/desktop/tooltip/菜单等）。
    **不排除**：iconify 的窗口（契约 §2.2：这是任务栏能看到最小化窗口的唯一依据）。
    """
    if window is None:
        return False
    if window.skip_taskbar:
        return False
    return window.window_type not in _HIDDEN_WINDOW_TYPES


# ---------------------------------------------------------------------------
# dock 项
# ---------------------------------------------------------------------------
class DockItem:
    """一个 dock 项 = 一个应用（可能对应多个窗口）。

    `count` 是同应用的窗口数（**这就是"多窗口合并成一个图标 + 角标数字"**）。
    `xids` 的顺序 = _NET_CLIENT_LIST 的顺序（见 group_windows 的说明）。
    """

    __slots__ = ("key", "app_id", "name", "icon", "count", "xids", "pinned",
                 "running", "active", "badge", "index", "first_seen", "region",
                 "desktop_file", "invalid", "exec_argv", "indicator", "overflow",
                 "folded")

    def __init__(self, key, app_id="", name="", icon=PLACEHOLDER_ICON, count=0,
                 xids=None, pinned=False, running=False, active=False,
                 index=-1, first_seen=-1, region=REGION_RUNNING,
                 desktop_file="", invalid=False, exec_argv=None,
                 indicator="none", overflow=False, folded=None):
        self.key = key
        self.app_id = app_id or key
        self.name = name
        self.icon = icon or PLACEHOLDER_ICON
        self.count = int(count)
        self.xids = list(xids or [])
        self.pinned = bool(pinned)
        self.running = bool(running)
        self.active = bool(active)
        # 角标文本：由 badge_text(count) 算出，1 个窗口时为空串（见该函数）。
        self.badge = badge_text(self.count)
        self.index = int(index)
        self.first_seen = int(first_seen)
        self.region = region
        self.desktop_file = desktop_file or ""
        self.invalid = bool(invalid)
        self.exec_argv = list(exec_argv or [])
        # 运行指示器（契约 §1.4 indicator_style，默认 dot）：由呈现层按
        # indicator_style 渲染，模型只给"是否运行"的事实。
        self.indicator = "on" if self.running else "none"
        # "更多"折叠项标记：decide_click 见到它就走 LAUNCH（打开折叠列表），
        # **绝不**按窗口数循环 —— 它的 count 是"被折叠的应用数"，不是窗口数。
        self.overflow = bool(overflow)
        # "更多"项携带被折叠的应用列表，呈现层点开时直接用，不用再算一遍。
        self.folded = list(folded or [])

    @property
    def window_count(self):
        """**真实**的窗口数 = len(xids)。

        `count` 是构造时传入的声明值（badge 用它），但 `xids` 才是数据的真相：
        两者可能不一致（外部构造、折叠项、呈现层笔误）。所有需要"有几个窗口"的
        决策都读这个属性，而不是 count —— 这样就不存在"按 count 算出索引、
        却用 xids 取窗口"的越界组合。
        """
        return len(self.xids)

    def __repr__(self):
        return "<DockItem %s count=%d pinned=%s badge=%r>" % (
            self.key, self.count, self.pinned, self.badge)


def badge_text(count):
    """角标文本规则（本实现的判断，理由如下）。

    返回值：0 或 1 个窗口 → ""（不显示）；2..99 → 数字；>99 → "99+"。

    为什么 1 个窗口**不**显示角标：
      · 运行指示器（契约 §1.4 indicator_style=dot 默认）已经在说"这个应用在跑"。
        再叠一个 "1" 是同一事实说两遍，每个单窗口应用都长出一个数字。
      · 角标是**偏离常态**的信号。常态就是 1 个窗口，所以角标只在 ≥2 时才携带
        用户还不知道的信息（"这里不止一个"）。
      · 契约 §1.7 的 notifications.badge_on_dock（未读角标）会复用同一个位置，
        两个语义挤在一起时，把"1"省掉能让未读角标更醒目。

    为什么 >99 封顶 "99+"：
      · 48px 图标（§5.5 size-dock-item 默认 48）上三位数会挤成不可读的小字；
      · 100 个窗口是异常态，精确数字没有决策价值，"99+" 传达"很多"即可；
      · 封顶也保证角标宽度有上界，布局不必为它留弹性空间。
    """
    count = int(count or 0)
    if count <= 1:
        return ""
    if count > BADGE_MAX:
        return "%d+" % BADGE_MAX
    return str(count)


def resolve_window_app(window, entries):
    """Keep Dock and overview icons in agreement for one multi-page window."""
    if window.ming_tools:
        return _tool_app(window.title, entries)
    return resolve_app(window.wm_instance, window.wm_class, entries)


def group_windows(windows, entries, *, show_running=True):
    """把窗口按应用分组 → (key → [WindowInfo]) 且保持**首次出现顺序**。

    顺序依据：_NET_CLIENT_LIST 是 **manage 序**且契约 §2.2 明文规定
    "顺序不得随激活/叠放变化而重排"。所以"首次出现"= 该应用最早那个窗口
    在 client list 里的位置 —— 无需任何持久状态，纯函数即可确定。
    （这也是为什么**不**用 _NET_CLIENT_LIST_STACKING 做循环基准：STACKING 每次
    raise 都重排，用它做基准会让"下一个窗口"每次都变成同一个，见
    decide_click 的注释。STACKING 只用于"谁是当前最上层"这类一次性判断。）

    返回 (groups, first_seen)，groups 是 dict（插入顺序 = 首次出现顺序），
    first_seen 是 key → 首次出现索引。
    """
    groups = {}
    first_seen = {}
    for index, window in enumerate(windows or []):
        if not is_dockable(window):
            continue
        key = resolve_window_app(window, entries)
        if not key:
            continue
        if key not in groups:
            groups[key] = []
            first_seen[key] = index
        groups[key].append(window)
    if not show_running:
        return {}, {}
    return groups, first_seen


def normalize_pinned(pinned):
    """规整 pinned 列表 → [(app_id, desktop_file)]。

    契约有两处 pinned：
      §1.4 settings.json `dock.pinned`   : `as`（只有 app_id）
      §2.3 shell.json  `dock.pinned`     : `a(ss)`（[app_id, desktop_file]）
    两种形态都接受（设置页写 as，外壳布局写 a(ss)），统一成 a(ss)。
    顺序**原样保留** —— 契约："顺序即显示顺序"。
    """
    result = []
    seen = set()
    for item in pinned or ():
        if isinstance(item, str):
            app_id, desktop_file = item, ""
        elif isinstance(item, (list, tuple)):
            app_id = item[0] if len(item) > 0 else ""
            desktop_file = item[1] if len(item) > 1 else ""
        else:
            continue
        app_id = str(app_id or "").strip()
        if not app_id or app_id in seen:
            continue
        seen.add(app_id)
        result.append((app_id, str(desktop_file or "").strip()))
    return result


def default_pinned():
    """契约 §2.3 冻结的默认固定项（首次登录写入的形态：a(ss)）。"""
    return list(DEFAULT_PINNED)


def _clamp_int(value, low, high, default):
    """把 value 钳进 [low, high]；无法解析时用 default（**default 也要被钳**，
    否则越界的 default 会把结果带出契约区间 —— 例如 zoom_max 的 default 若是 0，
    而契约下界是 110，兜底值本身就是非法值）。"""
    try:
        number = int(value)
    except (TypeError, ValueError):
        number = int(default)
    return max(low, min(high, number))


# 契约 §1.4 表格的**逐键**数值区间：(下界, 上界)。
# 不能统一用 0..2000 —— 四个键的区间各不相同，且三个键有非零下界：
#   hide_delay     0–2000   （唯一一个是 0..2000 的）
#   show_delay     0–1000
#   autohide_zone  1–16
#   zoom_max       110–180
#   magnification  0–200
_SETTING_RANGES = {
    "hide_delay": (0, 2000),
    "show_delay": (0, 1000),
    "autohide_zone": (1, 16),
    "zoom_max": (110, 180),
    "magnification": (0, 200),
}

# 契约 §1.4 的 b 类型键（全部走 _as_bool，绝不用 bool()）。
_SETTING_FLAGS = ("visible", "zoom", "show_running", "show_workspaces",
                  "show_trash", "show_separator")


def normalize_settings(settings):
    """把 settings.json 的 dock.* 规整成一份完整字典（缺键补默认、越界回退）。

    契约 §0.1："读到未知枚举值 → 回退默认值并记 warning，**不**崩溃"。
    这里不记 warning（纯逻辑层不碰日志），只保证返回的字典一定合法。
    """
    merged = dict(DEFAULT_SETTINGS)
    for key, value in (settings or {}).items():
        if key in merged:
            merged[key] = value
    merged["icon_size"] = _clamp_int(
        merged.get("icon_size"), ICON_SIZE_MIN, ICON_SIZE_MAX, ICON_SIZE_DEFAULT)
    merged["max_items"] = _clamp_int(
        merged.get("max_items"), MAX_ITEMS_MIN, MAX_ITEMS_MAX, MAX_ITEMS_DEFAULT)
    if merged.get("position") not in POSITIONS:
        merged["position"] = DEFAULT_SETTINGS["position"]
    if merged.get("hide_mode") not in HIDE_MODES:
        merged["hide_mode"] = DEFAULT_SETTINGS["hide_mode"]
    if merged.get("indicator_style") not in INDICATOR_STYLES:
        merged["indicator_style"] = DEFAULT_SETTINGS["indicator_style"]
    for flag in _SETTING_FLAGS:
        # ⚠ 不能用 bool()：bool("false") 是 True，用户以为关了其实开着。
        merged[flag] = _as_bool(merged.get(flag), DEFAULT_SETTINGS[flag])
    for number, (low, high) in _SETTING_RANGES.items():
        # 无法解析时的兜底值：0 在区间内就用 0（hide_delay/show_delay/
        # magnification 的既有行为，见 test_hide_delay_clamped_to_0_2000）；
        # 0 不在区间内（autohide_zone 1–16、zoom_max 110–180）则回退契约
        # 默认值 —— 否则 "abc" 会被钳成下界（1 / 110），那是合法值但不是默认值，
        # 与契约 §0.1"读到未知值 → 回退默认值"不符。
        fallback = 0 if low <= 0 <= high else DEFAULT_SETTINGS[number]
        merged[number] = _clamp_int(merged.get(number), low, high, fallback)
    return merged


def build_dock_items(pinned, windows, entries, active_xid=None, *,
                     settings=None, show_running=None, max_items=None,
                     show_trash=False):
    """构造 dock 项序列 —— **本模块的核心**。

    排序规则（任务书原文）：
      ① 固定项在前，按 settings 的 pinned 顺序；
      ② 运行中但未固定的项在后，按**首次出现顺序**（见 group_windows）；
      ③ 固定且运行中 → 仍留在固定区（不搬到后面），只是 count>0、running=True。

    max_items（契约 §1.4，默认 12）：超出时保留前 max_items-1 项，末尾补一个
    "更多"折叠项（kind=REGION_RUNNING + key=OVERFLOW_KEY），其 count = 被折叠的
    应用数，badge 显示该数。**固定项优先保留**（用户明确放上去的不能先消失）。

    返回 list[DockItem]，index 字段已按最终顺序填好。
    """
    settings = normalize_settings(settings)
    if show_running is None:
        show_running = settings["show_running"]
    limit = _clamp_int(
        max_items if max_items is not None else settings["max_items"],
        MAX_ITEMS_MIN, MAX_ITEMS_MAX, MAX_ITEMS_DEFAULT)

    pinned_pairs = normalize_pinned(pinned)
    groups, first_seen = group_windows(
        windows, entries, show_running=show_running)
    entry_map = {entry.app_id: entry for entry in _ordered_entries(entries)}

    items = []
    consumed = set()

    # -- ① 固定区（顺序即 pinned 顺序）------------------------------
    for app_id, desktop_file in pinned_pairs:
        entry = entry_map.get(app_id)
        invalid = entry is None
        if entry is None:
            # 契约 §2.3：.desktop 不存在 → 保留条目 + 置灰（invalid=True）。
            entry = entry_from_pinned(app_id, desktop_file)
        group = groups.get(app_id, [])
        consumed.add(app_id)
        items.append(DockItem(
            key=app_id,
            app_id=app_id,
            name=entry.display_name,
            icon=entry.icon,
            count=len(group),
            xids=[w.xid for w in group],
            pinned=True,
            running=bool(group),
            active=_is_active(group, active_xid),
            index=len(items),
            first_seen=first_seen.get(app_id, -1),
            region=REGION_PINNED,
            desktop_file=desktop_file or entry.desktop_file,
            invalid=invalid,
            exec_argv=entry.exec_argv,
        ))

    # -- ② 运行区（未固定的应用，按首次出现顺序）--------------------
    for key in groups:                     # dict 插入顺序 = 首次出现顺序
        if key in consumed:
            continue
        group = groups[key]
        entry = entry_map.get(key)
        if entry is not None:
            name, icon = entry.display_name, entry.icon
            exec_argv = entry.exec_argv
            desktop_file = entry.desktop_file
        else:
            # 匹配失败（契约 §6.4 兜底）：用 WM_CLASS 原样显示。
            window = group[0]
            name = window.wm_class or window.wm_instance or key
            icon = PLACEHOLDER_ICON
            exec_argv = []
            desktop_file = ""
        items.append(DockItem(
            key=key,
            app_id=key,
            name=name,
            icon=icon,
            count=len(group),
            xids=[w.xid for w in group],
            pinned=False,
            running=True,
            active=_is_active(group, active_xid),
            index=len(items),
            first_seen=first_seen.get(key, -1),
            region=REGION_RUNNING,
            desktop_file=desktop_file,
            invalid=False,
            exec_argv=exec_argv,
        ))

    # -- 回收站（契约 §1.4 show_trash，默认 true；呈现层显式传入）------
    if show_trash:
        items.append(trash_item(index=len(items)))

    # -- max_items 折叠（契约 §1.4：最多显示项数，含固定项）---------
    # ⚠ 折叠**只作用于未固定的运行中应用**：
    #   · 固定项永不折叠 —— 契约 §2.3 "launcher 不可从 pinned 移除"，固定项是
    #     用户明确放上去的入口，先消失的不能是它们（旧实现 items[:limit-1]
    #     恰好把固定区尾部折掉，与自己的 docstring 矛盾）。
    #   · 固定项本身就超 max_items 时**全部保留**（宁可超出也不折叠固定项）。
    #   · 回收站同理（系统项，不是"运行中的应用"）。
    # 这样"更多"项的数量只会来自运行区，语义单一。
    foldable = [i for i in items
                if not i.pinned and i.region == REGION_RUNNING]
    fixed = len(items) - len(foldable)
    if limit and len(items) > limit:
        keep_running = max(0, limit - fixed - 1)   # 留 1 个位置给"更多"
        if keep_running < len(foldable):
            kept, folded = [], []
            for item in items:
                # 固定项 / 回收站无条件保留；运行区按配额保留
                if item.pinned or item.region != REGION_RUNNING:
                    kept.append(item)
                elif len(kept) - fixed < keep_running:
                    kept.append(item)
                else:
                    folded.append(item)
            items = kept
            items.append(DockItem(
                key=OVERFLOW_KEY,
                app_id=OVERFLOW_KEY,
                name="更多",
                icon="view-more-symbolic",
                # count = 被折叠的**应用数**（badge 显示该数）。
                # xids 保持空 —— 折叠项不对应任何窗口，点击语义是"打开列表"，
                # 由 overflow=True 标记，decide_click 不会去取 xids。
                count=len(folded),
                xids=[],
                pinned=False,
                running=True,
                index=len(items),
                region=REGION_RUNNING,
                overflow=True,
                folded=folded,
            ))

    for position, item in enumerate(items):
        item.index = position
    return items


OVERFLOW_KEY = "os.ming.shell.dock.overflow"


def trash_item(index=-1):
    """回收站项（契约 §1.4 show_trash 默认 true）。

    app_id 用 `os.ming.app.trash`（与 §2.3 的 `os.ming.app.*` 命名一致），
    点击行为 = 启动文件管理器打开回收站（exec_argv 由呈现层补 realpath）。
    """
    return DockItem(
        key=TRASH_KEY,
        app_id=TRASH_KEY,
        name="回收站",
        icon=TRASH_ICON,
        count=0,
        pinned=False,
        running=False,
        index=index,
        region=REGION_TRASH,
        exec_argv=list(TRASH_EXEC),
    )


def _is_active(group, active_xid):
    if not group or active_xid is None:
        return False
    try:
        active = int(active_xid)
    except (TypeError, ValueError):
        return False
    if active == 0:
        return False
    return any(window.xid == active for window in group)


# ---------------------------------------------------------------------------
# 点击决策（无窗口→启动 / 1 窗口→激活 / 多窗口→循环切换）
# ---------------------------------------------------------------------------
class ClickDecision:
    """一次点击要做什么。呈现层只按 action 分派，不自己判断。"""

    __slots__ = ("action", "item_key", "window", "cycle_index", "cycle_total",
                 "reason", "exec_argv")

    def __init__(self, action, item_key="", window=None, cycle_index=-1,
                 cycle_total=0, reason="", exec_argv=None):
        self.action = action
        self.item_key = item_key
        self.window = window
        self.cycle_index = cycle_index
        self.cycle_total = cycle_total
        self.reason = reason
        self.exec_argv = list(exec_argv or [])

    def __repr__(self):
        return "<ClickDecision %s key=%s win=%s idx=%d/%d %s>" % (
            self.action, self.item_key, self.window, self.cycle_index,
            self.cycle_total, self.reason)


def next_cycle_index(last_index, count, active_index=None):
    """多窗口循环切换的下一个索引（**带回绕**）。

    规则：
      · count <= 0 → -1（没有窗口，不该走到这里）
      · count == 1 → 0
      · last_index 有效（0..count-1）→ (last_index + 1) % count
        —— 回绕是关键：最后一个窗口的"下一个"必须回到第 0 个。否则最后一个
        窗口成为死路，用户点 dock 没反应，正是"没有启动入口"缺陷的翻版。
      · last_index 无效（首次点击）→ 从 active_index 的下一个开始；若当前激活
        窗口不在本应用里（active_index=None），从 0 开始。
    """
    count = int(count or 0)
    if count <= 0:
        return -1
    if count == 1:
        return 0
    if isinstance(last_index, int) and 0 <= last_index < count:
        return (last_index + 1) % count
    if isinstance(active_index, int) and 0 <= active_index < count:
        return (active_index + 1) % count
    return 0


def decide_click(item, active_xid=None, last_index=-1):
    """点击某个 dock 项应该发生什么。

    · 无窗口（count==0）→ ACTION_LAUNCH（启动）
    · 1 个窗口          → ACTION_ACTIVATE（激活那个窗口）
    · 多个窗口          → ACTION_CYCLE（循环切换到下一个窗口）

    **多窗口为什么不弹列表**（这是本实现的判断）：
      · 弹列表需要**额外一个表面**：新窗口 + 键盘导航 + 点击外部关闭 + 焦点
        策略 + 工作区归属。在 2 GB 地板上这是一整块新风险面，而 M3 第 2 步的
        目标恰恰是"一个能用的 dock"——先把生命线接上。
      · 循环切换是任务栏的既有习惯（Windows 7+ 点任务栏图标就是切换/预览），
        用户不需要学习。
      · 循环**有回绕**，所以任何一个窗口都能到达；而弹列表的"跳转"能力在
        窗口数 ≤ 3 时并没有优势（点 1 次 vs 点 2 次）。
      · 弹列表可以在后续步骤以"右键菜单"形式加上，不改变本决策的语义
        （左键循环、右键列表），所以现在不做不会挡住将来。

    失效的固定项（.desktop 不存在）→ ACTION_NONE：契约要求保留并置灰，
    但绝不能去执行一个不存在的文件（那会变成静默失败或错误弹窗）。
    """
    if item is None:
        return ClickDecision(ACTION_NONE, reason="no-item")

    if item.invalid:
        return ClickDecision(ACTION_NONE, item_key=item.key,
                             reason="invalid-desktop")

    if item.region == REGION_TRASH:
        # 回收站：count 恒为 0，但"启动"语义是打开文件管理器。
        return ClickDecision(ACTION_LAUNCH if item.exec_argv else ACTION_NONE,
                             item_key=item.key, reason="trash",
                             exec_argv=item.exec_argv)

    # "更多"折叠项：count 是**被折叠的应用数**，xids 为空。
    # 它不对应任何窗口，点击语义只能是"打开折叠列表"（ACTION_LAUNCH）。
    # 必须先于下面的窗口数判断处理，否则 count>=2 会把它当多窗口应用去循环。
    if item.overflow or item.key == OVERFLOW_KEY:
        return ClickDecision(ACTION_LAUNCH, item_key=item.key,
                             reason="overflow",
                             exec_argv=item.exec_argv)

    # ⚠ 以下**只信 xids**：`count` 是构造时传入的声明值，`xids` 才是数据的真相。
    # 两者不一致时以 xids 为准（count=1 而 xids=[] 时按"没有窗口"处理，而不是
    # 去取 xids[0] 越界）。所有 xids 下标访问都在长度检查之后。
    total = len(item.xids)

    if total <= 0:
        if not item.exec_argv:
            return ClickDecision(ACTION_NONE, item_key=item.key,
                                 reason="no-window-no-exec")
        return ClickDecision(ACTION_LAUNCH, item_key=item.key,
                             exec_argv=item.exec_argv)

    if total == 1:
        return ClickDecision(ACTION_ACTIVATE, item_key=item.key,
                             window=item.xids[0], cycle_index=0,
                             cycle_total=1, reason="single-window")

    active_index = _index_of(active_xid, item.xids)
    index = next_cycle_index(last_index, total, active_index)
    if not 0 <= index < total:              # 防御：绝不越界取 xids[index]
        index = 0
    return ClickDecision(ACTION_CYCLE, item_key=item.key,
                         window=item.xids[index], cycle_index=index,
                         cycle_total=total, reason="multi-window")


def menu_actions(item):
    """右键菜单里该出现哪些动作，按显示顺序。

    · 回收站：只有"打开回收站"。
    · "更多"折叠项：没有菜单（它自己就是一个列表）。
    · 普通项：固定/取消固定、新开窗口（有启动命令时）、关闭全部（有窗口时）。
    · 失效的固定项（.desktop 丢了）：只留"取消固定"，不能再启动或关闭。
    · launcher 不可取消固定（契约 §2.3）。
    """
    if item is None or item.overflow or item.key == OVERFLOW_KEY:
        return []
    if item.region == REGION_TRASH:
        return [MENU_OPEN_TRASH]
    actions = []
    if item.pinned and item.app_id not in UNREMOVABLE_APP_IDS:
        actions.append(MENU_UNPIN)
    elif not item.pinned:
        actions.append(MENU_PIN)
    if not item.invalid and item.exec_argv:
        actions.append(MENU_NEW_WINDOW)
    if item.window_count > 0:
        actions.append(MENU_CLOSE_ALL)
    return actions


def pin_item(pinned, item):
    """把一个运行中的应用追加到固定列表末尾。已固定或没有 app_id 则原样返回。"""
    pairs = list(normalize_pinned(pinned))
    if item is None or not item.app_id or item.app_id in dict(pairs):
        return pairs
    return pairs + [(item.app_id, item.desktop_file or "")]


def unpin_item(pinned, app_id):
    """从固定列表移除一项。launcher 不可移除（契约 §2.3），返回原列表。"""
    pairs = list(normalize_pinned(pinned))
    if app_id in UNREMOVABLE_APP_IDS:
        return pairs
    return [pair for pair in pairs if pair[0] != app_id]


def reorder_pinned(pinned, moved_id, target_id):
    """把 moved_id 拖到 target_id 的位置上。

    只重排固定项；moved 或 target 不在固定列表里时原样返回（运行区的图标
    没有固定顺序，拖它没有意义）。
    """
    pairs = list(normalize_pinned(pinned))
    ids = [pair[0] for pair in pairs]
    if moved_id not in ids or target_id not in ids or moved_id == target_id:
        return pairs
    moved = pairs.pop(ids.index(moved_id))
    ids = [pair[0] for pair in pairs]
    pairs.insert(ids.index(target_id), moved)
    return pairs


def _index_of(xid, xids):
    """xid 在 xids 里的下标（找不到/为 0 → None）。"""
    if xid is None or not xids:
        return None
    try:
        target = int(xid)
    except (TypeError, ValueError):
        return None
    if target == 0:
        return None
    try:
        return xids.index(target)
    except ValueError:
        return None


# ---------------------------------------------------------------------------
# _NET_ACTIVE_WINDOW 变化时的响应（哪个 dock 项高亮）
# ---------------------------------------------------------------------------
def highlighted_key(active_xid, items):
    """当前应高亮的 dock 项 key；无高亮返回 None。

    _NET_ACTIVE_WINDOW 变一次就重算一次（不累积状态）：高亮是**派生值**，
    不是要维护的状态机 —— 这样即使漏掉一个事件，下一次点击也会自愈。
    """
    for item in items or ():
        if _is_active_xids(item.xids, active_xid):
            return item.key
    return None


def _is_active_xids(xids, active_xid):
    if not xids or active_xid is None:
        return False
    try:
        active = int(active_xid)
    except (TypeError, ValueError):
        return False
    if active == 0:
        return False
    return active in xids


def apply_active(items, active_xid):
    """把 active 标志刷到所有项上（就地修改并返回 items）。

    呈现层在 _NET_ACTIVE_WINDOW 变化时调一次；返回是否有变化，便于跳过重绘。
    """
    changed = False
    try:
        active = int(active_xid) if active_xid is not None else 0
    except (TypeError, ValueError):
        active = 0
    for item in items or ():
        now = _is_active_xids(item.xids, active)
        if item.active != now:
            item.active = now
            changed = True
    return changed


# ---------------------------------------------------------------------------
# 布局（纯函数：从左到右、居中、溢出、多显示器主屏）
# ---------------------------------------------------------------------------
class ItemSlot:
    """dock 项沿 dock 轴的矩形（像素）。呈现层直接拿去设 margin/size。"""

    __slots__ = ("index", "start", "size", "cross", "cross_size")

    def __init__(self, index, start, size, cross=0, cross_size=0):
        self.index = index
        self.start = start            # 沿 dock 轴（底栏 → x；左右栏 → y）
        self.size = size              # 沿 dock 轴的长度（= icon_size + padding）
        self.cross = cross            # 垂直于 dock 轴的偏移
        self.cross_size = cross_size

    def __eq__(self, other):
        return (isinstance(other, ItemSlot) and self.index == other.index
                and self.start == other.start and self.size == other.size)

    def __repr__(self):
        return "ItemSlot(%d, %d, %d)" % (self.index, self.start, self.size)


def layout_items(count, item_size, spacing, available, *, margin=0,
                 min_spacing=0):
    """沿 dock 轴排 count 个项，**居中**，放不下时压缩间距再溢出。

    返回 (slots, spacing_used, overflow)。

    规则：
      · 从左到右（或从上到下）顺序排，第 i 个的起点 = start + i*(size+spacing)
      · 总宽 < 可用宽 → 居中（两侧留白均分）
      · 总宽 > 可用宽 → **先压缩间距**到 min_spacing（不让图标重叠，这是硬约束：
        重叠的图标点不准，等于没有 dock）；仍放不下 → overflow=True，起点钳到
        margin（从左边开始排，右侧溢出被裁掉），由呈现层显示"更多"折叠项。
      · count <= 0 → ([], spacing, False)
    """
    count = int(count or 0)
    spacing = max(0, int(spacing or 0))
    item_size = max(1, int(item_size or 0))
    available = int(available or 0)
    margin = max(0, int(margin or 0))
    min_spacing = max(0, min(int(min_spacing or 0), spacing))

    if count <= 0:
        return [], spacing, False

    usable = max(0, available - 2 * margin)
    used = spacing
    needed = count * item_size + (count - 1) * used
    while needed > usable and used > min_spacing:
        used -= 1
        needed = count * item_size + (count - 1) * used

    overflow = needed > usable
    if overflow:
        start = margin
    else:
        start = margin + (usable - needed) // 2

    slots = [ItemSlot(i, start + i * (item_size + used), item_size)
             for i in range(count)]
    return slots, used, overflow


def dock_content_extent(count, item_size, spacing, *, margin=0):
    """胶囊沿排布轴的长度：项数 × 槽宽 + 间距 + 两侧内边距。

    count <= 0 时返回 0（没有内容就不占空间）。
    """
    count = int(count or 0)
    if count <= 0:
        return 0
    item_size = max(1, int(item_size or 0))
    spacing = max(0, int(spacing or 0))
    margin = max(0, int(margin or 0))
    return count * item_size + (count - 1) * spacing + 2 * margin


def dock_geometry(screen_x, screen_y, screen_width, screen_height, position,
                  thickness, *, inset=0, content_extent=None):
    """dock 窗口在**主显示器**上的矩形 (x, y, width, height)。

    契约 §1.4 `dock.position` ∈ {bottom, left, right}（不支持 top：避免与顶栏冲突）。
    多显示器：调用方传入的必须是**主显示器**的 geometry（Gdk.Monitor.is_primary()），
    不是 root 窗口的宽高 —— root 可能横跨所有屏，用 root 会让 dock 跑到副屏上
    （顶栏 panel.py 的 _screen_width() 已有同样的教训）。

    **胶囊外形**（2026-11-14 用户决定）：给了 `content_extent` 时，窗口只占内容
    那么长，沿排布轴居中，并离屏幕边缘留 `inset` 的空隙 —— 不再铺满整条边。
    不给时保持旧行为（铺满），这样旧调用方和旧测试不受影响。
    内容比屏幕还长时钳到屏幕内（inset 让位），由 layout_items 负责压缩与溢出。
    """
    screen_width = max(1, int(screen_width or 1))
    screen_height = max(1, int(screen_height or 1))
    thickness = max(1, min(int(thickness or 1),
                           screen_height if position in ("left", "right")
                           else screen_width))
    inset = max(0, int(inset or 0))
    x, y = int(screen_x or 0), int(screen_y or 0)

    if content_extent is None:
        if position == "left":
            return (x, y, thickness, screen_height)
        if position == "right":
            return (x + screen_width - thickness, y, thickness, screen_height)
        return (x + inset, y + screen_height - thickness,
                max(1, screen_width - 2 * inset), thickness)

    extent = max(1, int(content_extent or 1))
    if position == "left":
        span = min(extent, max(1, screen_height - 2 * inset))
        return (x + inset, y + (screen_height - span) // 2, thickness, span)
    if position == "right":
        span = min(extent, max(1, screen_height - 2 * inset))
        return (x + screen_width - thickness - inset,
                y + (screen_height - span) // 2, thickness, span)
    span = min(extent, max(1, screen_width - 2 * inset))
    return (x + (screen_width - span) // 2, y + screen_height - thickness - inset,
            span, thickness)


def dock_axis_extent(position, width, height):
    """dock 的"可排布长度"沿哪根轴、多长。

    bottom → 横向，长度 = width；left/right → 纵向，长度 = height。
    呈现层用它把 layout_items 的 available 传对。
    """
    if position in ("left", "right"):
        return int(height or 0)
    return int(width or 0)


def dock_thickness(icon_size, *, padding=None, border=1):
    """dock 条的厚度（= 图标 + 上下内边距 + 边框）。

    padding 缺省取 icon_size 的 1/4（48 → 12），这是一个**比例**而不是设计值：
    真正的间距/圆角仍从令牌取（见 dock.py 的 build_stylesheet）。
    """
    icon_size = max(1, int(icon_size or 0))
    if padding is None:
        padding = max(2, icon_size // 4)
    return icon_size + 2 * max(0, int(padding)) + 2 * max(0, int(border))


def strut_values(position, screen_width, screen_height, thickness,
                 *, monitor_x=0, monitor_y=0, occupied=None):
    """_NET_WM_STRUT_PARTIAL 的 12 个值（契约 §1.4 hide_mode 硬约束）。

    EWMH 顺序：left, right, top, bottom, left_start_y, left_end_y,
    right_start_y, right_end_y, top_start_x, top_end_x, bottom_start_x,
    bottom_end_x。

    hide_mode 的硬约束由调用方保证（never → 常写；intellihide/autohide →
    隐藏时**必须清零**；全屏期间无论何种模式都清零）。所以本函数只负责
    "显示时的值"，清零用 `strut_values(..., thickness=0)` 得到全 0。

    `occupied=(start, end)` 是胶囊实际占用的区间（屏幕坐标，含两端）。
    给了它，最大化窗口只让出这一段而不是整条边；不给则占满整条边（旧行为）。
    """
    thickness = max(0, int(thickness or 0))
    screen_width = max(1, int(screen_width or 1))
    screen_height = max(1, int(screen_height or 1))
    if thickness == 0:
        return (0,) * 12

    left = right = top = bottom = 0
    if position == "left":
        left = thickness
    elif position == "right":
        right = thickness
    else:
        bottom = thickness

    if occupied:
        start = max(0, int(occupied[0]))
        end = max(start, int(occupied[1]))
    else:
        start, end = 0, -1

    def span(axis_end):
        lo = start if occupied else 0
        hi = end if occupied else axis_end
        return max(0, min(lo, axis_end)), max(0, min(hi, axis_end))

    ly0, ly1 = span(screen_height - 1)
    ry0, ry1 = span(screen_height - 1)
    tx0, tx1 = span(screen_width - 1)
    bx0, bx1 = span(screen_width - 1)
    return (left, right, top, bottom,
            ly0, ly1,                  # left 的 y 区间
            ry0, ry1,                  # right 的 y 区间
            tx0, tx1,                  # top 的 x 区间
            bx0, bx1)                  # bottom 的 x 区间


def sync_dock_focus(previous, fresh):
    """Reuse click targets only when all non-focus state is identical.

    GTK holds the original model objects in its signal handlers. Updating
    those objects in place keeps cycling, right-click actions and folded
    entries consistent. Never mutate a prefix when a later item changed.
    """
    if previous is None or len(previous) != len(fresh):
        return False
    pairs = list(zip(previous, fresh))
    for old, new in pairs:
        if (type(old) is not DockItem or type(new) is not DockItem
                or len(old.folded) != len(new.folded)
                or any(getattr(old, field) != getattr(new, field) for field in _STABLE_FIELDS)):
            return False
        if old.folded:
            pairs.extend(zip(old.folded, new.folded))
    for old, new in pairs:
        old.active = new.active
    return True


_STABLE_FIELDS = tuple(name for name in DockItem.__slots__ if name not in ("active", "folded"))
