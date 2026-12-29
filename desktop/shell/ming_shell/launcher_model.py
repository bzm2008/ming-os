# 职责：应用启动器的**全部纯逻辑** —— .desktop 扫描与去重、可见性过滤、
#       搜索匹配与排序、选中项移动、可见性状态机（show/hide/toggle + 去抖）。
#       **本文件不 import gi / 不建窗口 / 不读环境变量以外的运行时状态** ——
#       因此 macOS 与 CI 上能跑，gpuhome 停机时也照样能验证策略。
#       GTK 呈现全部在 launcher.py（它只调用本文件的函数，不做任何判断）。
# 契约：docs/design/ming-desktop-dbus-api.md
#         §1.1 ShowLauncher（第 111-127 行）：全屏遮罩 + 搜索框 + 应用网格；
#              幂等 I-0；前置条件 Ready + 无锁屏；错误 Busy/Unavailable/Failed；
#              副作用 LauncherVisibleChanged(true)；"打开时不清空搜索词，
#              但选中项回到第一项"；首帧 ≤300 ms（2 GB 机 500 ms）
#         §1.2 HideLauncher（第 129-140 行）：幂等 I-0；焦点恢复
#         §1.3 ToggleLauncher（第 142-150 行）：I-1；**500 ms 内重复调用只生效
#              一次（去抖）**，否则长按 Win 会疯狂闪烁
#         §1.7 LauncherVisibleChanged（第 216-220 行）：仅在**实际**变化时发；
#              ESC / 点击外部 / 启动应用 也触发
#       docs/design/ming-desktop-ipc-summary.md §5.2（第 176-188 行）：
#              "本地搜索（应用索引在内存）"→ 回车 → 启动 → 隐藏（在应用 map 之后）
#       docs/design/ming-desktop-config-schema.md §1.4（第 429 行）
#              `components.launcher` = 启动器可用；§5.8 z-launcher
# 状态：M3 第 4 步（启动器策略层；GTK 呈现在 launcher.py）
# 负责人：ming-shell（桌面外壳）
#
# --- 为什么策略必须与 GTK 分开（沿用 dock/通知的结论）---
#
# 1) 验收环境不齐：macOS 上没有 PyGObject，gpuhome 停机。策略层要是长在
#    Gtk.Window 上，这一整块**一条都测不了** —— 而这正是"用户启动应用的唯一入口"。
# 2) 启动器的 bug 几乎全在策略里：过滤写错 → 菜单里冒出 "Wayland 兼容性检查"
#    这种 NoDisplay 条目；搜索写错 → 中文输入法下搜不到"设置"；去重写错 →
#    同一个应用出现两次；去抖写错 → 长按 Win 闪烁。这些都能用纯函数钉死。
# 3) 降级矩阵的复盘结论是"shell 崩溃时用户没有任何启动应用的入口"，
#    所以这条链路的回归测试价值最高。
#
# --- 契约没写、但必须做的判断（逐条注明理由，便于以后复核）---
#
# ① 排序：契约**没有**规定启动器应用网格的排序规则。全文唯一的排序条款是
#    §3.1 `Settings1.List()` 的"按字母序，保证稳定（便于测试与 diff）"（第 351 行）
#    和 §4.1 商店搜索的"精确 > 前缀 > 模糊"（第 422 行）—— 前者是设置键，
#    后者是**商店**接口，都不直接约束启动器。本实现的选择：
#      · 无查询时：按 display_name 的 **locale 感知字母序**（casefold 主键，
#        原名做次级键以保证稳定），与 §3.1 的"字母序 + 稳定"同口径。
#      · 有查询时：§4.1 的三档匹配优先级（精确 > 前缀 > 子串）**照搬语义**，
#        因为那是本项目对"搜索排序"唯一的既定表达；同档内仍按字母序。
#      · **不**按使用频率排序：契约没有该数据源（settings 里也没有"启动次数"键，
#        §2.3 只有 dock.recent 的 8 个 app_id，且那是 dock 的"最近使用"区）。
#        自己编一个频率排序等于造契约外的状态，用户会看到图标位置每次启动都在跳。
# ② 过滤：契约 §1.1 只说"应用网格"，没列过滤规则；按 Desktop Entry Spec 的
#    菜单语义过滤 NoDisplay / Hidden / Terminal（见 is_launcher_visible 的注释）。
# ③ 选中项：§1.1 第 125 行"选中项回到第一项"；移动规则契约未定，取
#    "不循环 + Home/End 到端点"（见 move_selection 的注释：不循环是为了让
#    方向键有明确的边界，误按不会从列表头跳到列表尾）。
# ④ 去抖：§1.3 第 150 行"500 ms 内的重复调用只生效一次"。本文件把窗口做成
#    常量，时间由调用方注入（纯函数不能读时钟，否则测不了）。
import hashlib
import os
import shutil
import stat

from . import dock_model as dock_model

# 契约 §1.3 第 150 行：Win 键自动重复的去抖窗口（毫秒）。
TOGGLE_DEBOUNCE_MS = 500

# 契约 §1.1 第 127 行：首帧预算（毫秒）。超过即视为性能缺陷。
FIRST_FRAME_BUDGET_MS = 300
FIRST_FRAME_BUDGET_MS_LOW_MEMORY = 500

DESKTOP_SUFFIX = ".desktop"

# 排序档位（§4.1 第 422 行的语义搬到启动器搜索）。
MATCH_EXACT = 0
MATCH_PREFIX = 1
MATCH_SUBSTRING = 2
MATCH_NONE = 99


# ---------------------------------------------------------------------------
# 扫描路径（XDG Base Directory）
# ---------------------------------------------------------------------------
def applications_dirs(environ=None, home=None):
    """`applications/` 的搜索路径，**按优先级从高到低**。

    顺序（XDG Base Directory Spec §Application directories）：
      1. `$XDG_DATA_HOME/applications`（用户私有，默认 `~/.local/share`）
      2. `$XDG_DATA_DIRS` 里每一项的 `applications/`（**保持原有顺序**）
    `XDG_DATA_DIRS` 缺省时按规范取 `/usr/local/share:/usr/share`。

    为什么顺序就是优先级：同名 .desktop 以**先出现**的为准（用户覆盖系统）。
    见 scan_entries()。空项（`::`）跳过 —— 空路径会变成当前目录，
    那会让扫描读到任意目录，是安全问题不是格式问题。
    """
    environ = os.environ if environ is None else environ
    home = home if home is not None else os.path.expanduser("~")

    data_home = environ.get("XDG_DATA_HOME") or os.path.join(
        home, ".local", "share")
    if not os.path.isabs(data_home):
        data_home = os.path.join(home, ".local", "share")
    dirs = [os.path.join(data_home, "applications")]

    data_dirs = environ.get("XDG_DATA_DIRS")
    if not data_dirs:
        data_dirs = "/usr/local/share:/usr/share"
    for entry in str(data_dirs).split(":"):
        entry = entry.strip()
        if not os.path.isabs(entry):
            continue
        candidate = os.path.join(os.path.normpath(entry), "applications")
        if candidate not in dirs:
            dirs.append(candidate)
    return dirs


def catalog_dirs(environ=None, home=None):
    """Honor explicit XDG order, then look for Flatpak exports on a first login."""
    paths = applications_dirs(environ, home)
    for root in (os.path.join(os.path.dirname(paths[0]), "flatpak"), "/var/lib/flatpak"):
        directory = os.path.join(root, "exports", "share", "applications")
        if directory not in paths:
            paths.append(directory)
    return paths


def scan_entries(dirs=None, reader=None):
    """扫描 .desktop 文件 → list[DesktopEntry]（**未过滤**，按扫描序）。

    · 同名文件以**先出现**的目录为准（用户目录覆盖系统目录）
    · 解析**复用** dock_model.parse_desktop / parse_exec（已测过，不重写）
    · 读不到任何目录不致命：返回空列表（契约 §0.1 的降级原则）
    · `reader` 可注入（`path -> text | None`），单测不碰真实文件系统

    app_id 的推导也复用 dock.py 的规则（`ming-files` → `os.ming.app.files`），
    但那条规则在 dock.py 里（有 gi 依赖）。这里按同一规则实现一份纯逻辑版本，
    并有测试钉住两者一致（test_launcher_model 的 app_id 一节）。
    """
    dirs = catalog_dirs() if dirs is None else dirs
    read = reader if reader is not None else _read_text
    seen = set()
    entries = []
    for directory in dirs:
        try:
            names = sorted(os.listdir(directory))
        except OSError:
            continue
        for name in names:
            if (not name.endswith(DESKTOP_SUFFIX) or name in seen or name.startswith(".")
                    or any(ord(char) < 32 or 0xD800 <= ord(char) <= 0xDFFF for char in name)):
                continue
            if not valid_id(name[:-len(DESKTOP_SUFFIX)]):
                continue
            path = os.path.join(directory, name)
            # Also mask lower-priority copies while an override is being replaced.
            seen.add(name)
            entry = read_entry(path, read)
            if entry is not None:
                entries.append(entry)
    return entries


def valid_id(stem):
    return bool(stem) and len(derive_app_id(stem)) <= 255 and ":" not in stem and stem == stem.strip()


def read_entry(path, read=None):
    value = (read or _read_text)(path)
    if not value or "\x00" in value:
        return None
    entry = dock_model.parse_desktop(
        value, app_id=derive_app_id(dock_model.desktop_stem(path)), desktop_file=path)
    # Path, DBusActivatable and substitutions such as %k affect activation
    # without necessarily changing the simplified argv used by the dock.
    entry.source_digest = hashlib.sha256(value.encode("utf-8")).digest()
    localized = _chinese_name(value)
    if localized and localized != entry.name:
        if entry.name:
            entry.keywords.append(entry.name)
        entry.name = localized
        entry.missing_name = False
    return entry


def _chinese_name(text):
    """中文启动器优先使用主条目的简体名称，不把桌面动作的名称当成应用名。"""
    if "Name[zh" not in text:
        return ""
    in_main = False
    fallback = ""
    for raw in text.splitlines():
        line = raw.strip()
        if line.startswith("[") and line.endswith("]"):
            in_main = line == "[Desktop Entry]"
        elif in_main and line.startswith("Name[zh"):
            key, _, value = line.partition("=")
            if key.strip() == "Name[zh_CN]" and value.strip():
                return value.strip()
            if key.strip() == "Name[zh]" and not fallback:
                fallback = value.strip()
    return fallback


# Dock 传入的旧条目可能只有默认 Name。仅替换已知的出厂名称，保留用户改名。
_DEFAULT_NAMES = {
    ("os.ming.app.browser", "Ruoheng Browser"): "若蘅浏览器",
    ("os.ming.app.recorder", "Ming Recorder"): "铭录工作台",
    ("nm-connection-editor", "Advanced Network Configuration"): "高级网络配置",
}


def display_name(entry):
    return _DEFAULT_NAMES.get((entry.app_id, entry.display_name), entry.display_name)


def _read_text(path):
    """读一个 .desktop 文件；失败返回 None（不抛 —— 一个坏文件不能拖垮整个菜单）。"""
    try:
        # Flatpak legitimately exports symlinks. Reject devices, pipes and oversized files.
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | getattr(os, "O_NOCTTY", 0))
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_size > 256 * 1024:
                return None
            data = os.read(fd, info.st_size + 1)
            return data.decode("utf-8") if len(data) == info.st_size else None
        finally:
            os.close(fd)
    except (OSError, UnicodeError):
        return None


def derive_app_id(stem):
    """`.desktop` 文件名（去后缀）→ 契约 §2.3 的 app_id。

    规则与 dock.py:derive_app_id **完全一致**（`ming-files` → `os.ming.app.files`，
    第三方/Flatpak 原样返回）。纯逻辑版本放在这里，是为了让策略层不依赖
    dock.py（dock.py 有 gi 依赖，macOS 上 import 不了）。
    两处一致性由 test_launcher_model 的 test_derive_app_id_matches_dock 钉住。
    """
    stem = (stem or "").strip()
    if not stem:
        return ""
    if stem.startswith("ming-"):
        return "os.ming.app." + stem[len("ming-"):]
    return stem


# ---------------------------------------------------------------------------
# 过滤（Desktop Entry Spec 的"菜单"语义）
# ---------------------------------------------------------------------------
def is_launcher_visible(entry, current_desktops=None):
    """这个条目该不该出现在启动器的应用网格里？返回 (visible, reason)。

    **契约依据**：§1.1 第 116 行说启动器是"应用网格"，没有逐条列过滤规则，
    所以按 Desktop Entry Spec 对"应用菜单"的定义过滤（这是契约引用 .desktop
    规范时隐含的语义）：

    | 键 | 为什么排除 |
    |---|---|
    | `Type` ≠ `Application` | Link/Directory 不是可启动的应用（点了没有窗口） |
    | `NoDisplay=true` | 规范原文："该应用存在但**不应**出现在菜单里"（如 MIME 辅助项、Wayland 兼容性检查） |
    | `Hidden=true` | 规范原文：该条目被"删除/屏蔽"。与 NoDisplay 的区别是语义（前者是用户删除，后者是本来就不该显示），但**两者都必须排** |
    | `Terminal=true` | 规范语义是"必须在终端里跑"。启动器**没有**终端可附（它用 Gio.AppInfo/subprocess 直接拉起），显示出来点了会失败或留下无窗口的孤儿进程 → 不列 |
    | `Exec` 为空 | 点了没有任何事发生（假的入口）。**契约 §1.1 的降级原则**是不给用户假入口 |
    | `OnlyShowIn` / `NotShowIn` | 桌面环境过滤。本会话的 DE 名固定为 `Ming`（见 DEFAULT_DESKTOPS），用于厂商定制 |

    返回 reason 是为了让测试与排障能说清"为什么这个应用不见了"，
    而不是只给一个布尔值让上层去猜。
    """
    if entry is None:
        return False, "entry 为 None"
    entry_type = (entry.type or "Application")
    if entry_type != "Application":
        return False, "Type=%s（不是 Application）" % entry_type
    if entry.no_display:
        return False, "NoDisplay=true"
    if entry.hidden:
        return False, "Hidden=true"
    if entry.terminal:
        return False, "Terminal=true"
    if not entry.exec_argv:
        return False, "Exec 为空（点了没有反应）"

    desktops = DEFAULT_DESKTOPS if current_desktops is None else current_desktops
    wanted = [d.casefold() for d in (desktops or [])]
    only = [d.casefold() for d in (entry.only_show_in or [])]
    if only and not any(d in wanted for d in only):
        return False, "OnlyShowIn=%s（当前不是这些桌面）" % (
            ";".join(entry.only_show_in),)
    not_show = [d.casefold() for d in (entry.not_show_in or [])]
    if not_show and any(d in wanted for d in not_show):
        return False, "NotShowIn=%s（当前桌面被排除）" % (
            ";".join(entry.not_show_in),)
    return True, ""


# 本会话的桌面环境名（OnlyShowIn / NotShowIn 的比较基准）。
# 契约没有给这个值；取 "Ming"（品牌名）并同时接受 "GNOME" 之外不猜测 ——
# 见 test_launcher_model 里对 OnlyShowIn 的用例。
DEFAULT_DESKTOPS = ("Ming",)


# ---------------------------------------------------------------------------
# 应用列表（过滤 + 去重 + 排序）
# ---------------------------------------------------------------------------
# Expose real applications only. System handlers and private settings tools
# are never launchable from user pins, even if an old package omitted NoDisplay.
PRIVATE_ENTRIES = frozenset(("papyrus-sca-account", "os.ming.app.local-deb",
                             "org.fcitx.Fcitx5", "fcitx5", "im-config"))
GROUPS = (
    ("办公学习", ("Office", "Education", "Science")),
    ("影音图像", ("AudioVideo", "Audio", "Video", "Graphics", "Photography")),
    ("网络通讯", ("Network", "Chat", "WebBrowser", "Email")),
    ("开发", ("Development", "IDE", "TerminalEmulator")),
    ("游戏", ("Game",)),
    ("系统设置", ("System", "Settings")),
    ("实用工具", ("Utility", "Accessories")),
)
CATEGORY_NAMES = ("全部应用",) + tuple(name for name, _ in GROUPS) + ("其他",)


def category(entry):
    for label, tags in GROUPS:
        if any(tag in entry.categories for tag in tags):
            return label
    return "其他"


def available(entry, which=None):
    """Runtime validation only; raw metadata inspection must work on a build host."""
    if (not entry or entry.declared_type != "Application" or entry.missing_name
            or entry.app_id in PRIVATE_ENTRIES
            or not is_launcher_visible(entry)[0]):
        return False
    resolve = which or shutil.which
    for cmd in (entry.exec_argv[0], entry.try_exec):
        if cmd and (("/" in cmd and not os.path.isabs(cmd)) or not resolve(cmd)):
            return False
    if not entry.exec_argv[0] or entry.app_id in ("", "os.ming.app."):
        return False
    if entry.exec_argv[0] == "/usr/bin/python3" and len(entry.exec_argv) > 1:
        script = entry.exec_argv[1]
        if script.startswith("/usr/local/lib/ming-os/") and not os.path.isfile(script):
            return False
    return True


def installed_entries(dirs=None, which=None):
    """One filtered registry for the taskbar, desktop, launcher and search."""
    seen, entries = set(), []
    for entry in scan_entries(dirs):
        if entry.app_id not in seen and available(entry, which):
            seen.add(entry.app_id)
            entries.append(entry)
    return entries


def current_entry(app, dirs=None):
    """Revalidate this one desktop ID before dispatch, including new masks and edits."""
    name = os.path.basename(app.desktop_file)
    if not name.endswith(DESKTOP_SUFFIX):
        return None
    for directory in catalog_dirs() if dirs is None else dirs:
        path = os.path.join(directory, name)
        if not os.path.lexists(path):
            continue
        if path != app.desktop_file:
            return None
        entry = read_entry(path)
        if (available(entry) and app.source_digest == entry.source_digest
                and app.app_id == entry.app_id and app.exec_argv == entry.exec_argv
                and app.name == display_name(entry) and app.icon == entry.icon):
            return entry
        break
    return None


class LauncherApp:
    """启动器里的一个应用项。**只装呈现需要的东西**，不含 GTK 对象。

    为什么不让 launcher.py 直接用 DesktopEntry：呈现层要的是"这一行怎么画"
    （标题、副标题、图标、是否可启动），而 DesktopEntry 是"文件里写了什么"。
    中间隔一层 LauncherApp，过滤/搜索/排序就能全部在纯逻辑层完成，
    呈现层只做 `for app in apps: build_row(app)`。
    """

    __slots__ = ("app_id", "name", "generic_name", "icon", "exec_argv",
                 "desktop_file", "keywords", "match_rank", "match_field", "category", "source_digest")

    def __init__(self, app_id="", name="", generic_name="", icon="",
                 exec_argv=None, desktop_file="", keywords=None,
                 match_rank=MATCH_NONE, match_field="", category="其他", source_digest=None):
        self.app_id = app_id
        self.name = name
        self.generic_name = generic_name
        self.icon = icon
        self.exec_argv = list(exec_argv or [])
        self.desktop_file = desktop_file
        self.keywords = list(keywords or [])
        self.match_rank = match_rank
        self.match_field = match_field
        self.category = category
        self.source_digest = source_digest

    @property
    def can_launch(self):
        """有 argv 才谈得上"启动"。空 argv 的项不该被选中/回车。"""
        return bool(self.exec_argv)

    def __repr__(self):
        return "<LauncherApp %s name=%r rank=%d>" % (
            self.app_id, self.name, self.match_rank)

    def __eq__(self, other):
        if not isinstance(other, LauncherApp):
            return NotImplemented
        return (self.app_id == other.app_id and self.name == other.name
                and self.exec_argv == other.exec_argv)

    def __hash__(self):
        return hash((self.app_id, self.name))


SEARCH_ALIASES = {
    "os.ming.app.files": ("文件管理器", "我的存储", "磁盘"),
    "os.ming.app.browser": ("浏览器", "网页", "Firefox"),
    "os.ming.app.recorder": ("录屏", "截图", "屏幕录制", "剪辑"),
    "os.ming.app.store": ("软件商店", "应用市场", "Ming Store"),
    "os.ming.app.music": ("听岚", "音乐播放器", "歌单", "曲库", "音乐"),
    "os.ming.app.tea": ("铭荼", "Ming Tea", "AI", "助手"),
    "os.ming.app.settings": ("系统设置", "控制面板"),
    "papyrus-workbench": ("办公", "表格", "演示", "幻灯片", "文档", "Office", "PDF"),
}


def app_from_entry(entry):
    """DesktopEntry → LauncherApp（display_name 的三级回退已在 dock_model 里）。"""
    name = display_name(entry)
    aliases = [entry.display_name] if name != entry.display_name else []
    return LauncherApp(
        app_id=entry.app_id,
        name=name,
        generic_name=entry.generic_name,
        icon=entry.icon,
        exec_argv=entry.exec_argv,
        desktop_file=entry.desktop_file,
        keywords=entry.keywords + aliases + list(SEARCH_ALIASES.get(entry.app_id, ())),
        category=category(entry),
        source_digest=entry.source_digest,
    )


def build_apps(entries, current_desktops=None, query=""):
    """条目列表 → **可直接呈现**的应用列表（过滤 + 去重 + 排序 + 打分）。

    这是启动器唯一需要的"建列表"入口。三件事的顺序不能变：
      1. 过滤（is_launcher_visible）—— 先把不该出现的剔掉
      2. 去重（按 app_id）—— 同一个应用被两个目录提供时只留一个
      3. 排序 —— 无查询按字母序；有查询按 §4.1 的三档匹配
    先过滤再打分：否则被过滤掉的条目会占满"最多 N 条"的名额（真实 bug）。
    """
    apps = []
    seen = set()
    for entry in entries or []:
        visible, _reason = is_launcher_visible(entry, current_desktops)
        if not visible:
            continue
        app = app_from_entry(entry)
        if not app.app_id:
            # 没有 app_id 的条目无法去重也无法稳定排序 —— 跳过。
            # （真实 .desktop 一定有文件名，所以这只在畸形输入下发生。）
            continue
        if app.app_id in seen:
            continue
        seen.add(app.app_id)
        apps.append(app)
    return sort_apps(apps, query)


def sort_apps(apps, query=""):
    """排序 + 打分。返回**新列表**（不改入参）。

    无查询：display_name 的 locale 感知字母序（casefold 主键 → 原名次级键，
            保证结果稳定、可测）。
    有查询：按 match_rank 升序（精确 0 > 前缀 1 > 子串 2），同档按字母序。
    打分为 MATCH_NONE 的条目被**丢弃**（查询没命中就不该出现在结果里）。
    """
    text = (query or "").strip()
    scored = []
    for app in apps:
        if not text:
            app.match_rank = MATCH_NONE
            app.match_field = ""
            scored.append(app)
            continue
        rank, field = score_app(app, text)
        if rank == MATCH_NONE:
            continue
        app.match_rank = rank
        app.match_field = field
        scored.append(app)
    scored.sort(key=_sort_key)
    return scored


def _sort_key(app):
    """稳定排序键：先档位，再 casefold 名字，最后原名（同名字的不同应用）。"""
    return (app.match_rank, app.name.casefold(), app.name, app.app_id)


# ---------------------------------------------------------------------------
# 搜索匹配
# ---------------------------------------------------------------------------
# 匹配的字段顺序：先 Name（用户最可能输入的），再 GenericName / Keywords，
# 最后 Exec（兜底：用户输入命令名，如 "gimp"）。
# 契约 §1.1 没有列"搜哪些字段"；这里是本实现的判断，理由写在 score_app。
SEARCH_FIELDS = ("name", "generic_name", "keywords", "exec")


def score_app(app, query):
    """给一个应用对 query 打分 → (rank, field)。没命中返回 (MATCH_NONE, "")。

    规则（§4.1 第 422 行"精确 > 前缀 > 模糊"的语义，搬到本地搜索）：
      · 精确：字段值 == query（大小写不敏感，去首尾空白）
      · 前缀：字段值以 query 开头
      · 子串：query 出现在字段里
    **同一应用取最好的那一档**（不是最好字段的最好档位 —— 那就是同一个意思）。

    为什么大小写不敏感用 casefold 而不是 lower：中文/德文等语言的正确折叠
    需要 casefold（`ß` → `ss`）。用户输入"文件"与"文件"的匹配不受影响，
    但英文应用名（"Files" vs "files"）必须命中。
    """
    needle = (query or "").strip().casefold()
    if not needle:
        return MATCH_NONE, ""
    best = MATCH_NONE
    best_field = ""
    for field in SEARCH_FIELDS:
        values = _field_values(app, field)
        for value in values:
            haystack = str(value or "").strip().casefold()
            if not haystack:
                continue
            if haystack == needle:
                rank = MATCH_EXACT
            elif haystack.startswith(needle):
                rank = MATCH_PREFIX
            elif needle in haystack:
                rank = MATCH_SUBSTRING
            else:
                continue
            if rank < best:
                best = rank
                best_field = field
                if rank == MATCH_EXACT:
                    return best, best_field       # 已经是最好档，不必再找
    return best, best_field


def _field_values(app, field):
    """取某个搜索字段的可比较值（列表字段展开成多个）。"""
    if field == "keywords":
        return list(app.keywords or [])
    if field == "exec":
        # Exec 只比较**程序名**（argv[0]），不比较参数：否则 `--new-window`
        # 这类参数会让任何查询都命中一堆无关应用。
        return [app.exec_argv[0]] if app.exec_argv else []
    return [getattr(app, field, "")]


def filter_apps(apps, query):
    """按查询过滤（保留命中项，已按档位排序）。空查询返回全部（原顺序）。"""
    return sort_apps(list(apps), query)


# ---------------------------------------------------------------------------
# 选中项移动
# ---------------------------------------------------------------------------
def clamp_selection(index, count):
    """把下标钳到 [0, count-1]；count 为 0 时返回 -1（"没有选中项"）。"""
    count = max(0, int(count or 0))
    if count == 0:
        return -1
    return max(0, min(int(index), count - 1))


def move_selection(index, count, delta):
    """方向键移动 → 新下标。

    · **不循环**：到顶再按上、到底再按下都不动。理由：循环会让"从列表头按上
      跳到列表尾"变成一次误操作（用户以为回到了开头，实际选中了最后一个），
      而启动器的列表是**按名字排序**的固定表，循环没有导航价值。
      契约没有规定这一点，所以在这里明确记下这是本实现的判断。
    · 空列表返回 -1。
    · index 越界先钳（防御：列表刷新后旧的 index 可能超界）。
    """
    count = max(0, int(count or 0))
    if count == 0:
        return -1
    current = clamp_selection(index, count)
    return clamp_selection(current + int(delta or 0), count)


def selection_home(count):
    """Home 键 → 第一项（空列表 -1）。"""
    return 0 if max(0, int(count or 0)) > 0 else -1


def selection_end(count):
    """End 键 → 最后一项（空列表 -1）。"""
    count = max(0, int(count or 0))
    return count - 1 if count > 0 else -1


def selected_app(apps, index):
    """取当前选中的 LauncherApp；越界/空列表返回 None。

    呈现层用它决定"回车启动谁"。返回 None 时**不得**启动任何东西 ——
    否则空列表里按回车会去执行上一次残留的 argv（真实的事故形态）。
    """
    if not apps:
        return None
    index = int(index) if index is not None else -1
    if index < 0 or index >= len(apps):
        return None
    return apps[index]


def default_selection_after_show(count, previous_query_preserved=True):
    """§1.1 第 125 行："打开时**不清空**上次搜索词（保留上下文），
    但**选中项回到第一项**"。

    所以这个函数与 count 有关、与"上次选中哪一项"**无关** —— 参数留着是为了
    让调用点读起来像契约原文（呈现层不需要记上次的选中项）。
    """
    return selection_home(count)


# ---------------------------------------------------------------------------
# 可见性状态机（show / hide / toggle + 去抖）
# ---------------------------------------------------------------------------
def is_toggle_debounced(last_ms, now_ms):
    """§1.3 第 150 行去抖判定：距上次**生效**的 toggle 不足 500 ms → 不生效。

    **唯一的实现**（shell_model 与 launcher.py 都调它，见各处的注释）：
    两处各写一份就会分叉，而分叉的表现是"Win 键偶尔失灵/偶尔双触发"，
    是最难查的一类 bug。

    时钟未知（任一为 None）→ **不去抖**。宁可多切一次，也不要因为拿不到时钟
    让 Win 键永久失灵 —— 那正是"用户没有启动应用的入口"的翻版。
    时钟回拨（elapsed < 0）→ 同样按未知处理，不去抖。
    """
    if last_ms is None or now_ms is None:
        return False
    elapsed = int(now_ms) - int(last_ms)
    return 0 <= elapsed < TOGGLE_DEBOUNCE_MS


class LauncherVisibility:
    """启动器的可见性状态机 —— 契约 §1.1/§1.2/§1.3/§1.7 的纯逻辑部分。

    只持有两个事实：**实际是否可见** + **上次 toggle 生效的时刻**（毫秒）。
    时钟由调用方注入（`now_ms`），因为纯函数不能读时钟（否则测不了去抖）。

    为什么去抖放在这里而不是 shell_model：§1.3 的去抖是"启动器这个对象"的
    属性（500 ms 内重复调用只生效一次），而 shell_model 的决策函数是**无状态**
    的（只读 ShellState）。把它放在状态机里，去抖就能被单测钉死。
    """

    def __init__(self, visible=False, last_toggle_ms=None):
        self.visible = bool(visible)
        self.last_toggle_ms = last_toggle_ms

    def show(self):
        """§1.1：显示。返回 True 表示**实际发生了变化**（→ 要发信号）。

        幂等 I-0：已显示时返回 False（不重置搜索词、不重播动画、不改选中项）。
        """
        if self.visible:
            return False
        self.visible = True
        return True

    def hide(self):
        """§1.2：隐藏。返回 True 表示实际变化（→ 要发信号）。幂等 I-0。"""
        if not self.visible:
            return False
        self.visible = False
        return True

    def toggle(self, now_ms):
        """§1.3：切换，含 500 ms 去抖。返回 (changed, debounced)。

        · `debounced=True` 表示这次调用被去抖吃掉（**没有**改变状态）
        · 去抖只针对 **toggle**（§1.3 明文），不针对 show/hide —— 后者是
          显式意图，去抖掉会变成"用户点了但没反应"
        · 首次调用（last_toggle_ms 为 None）永远生效
        """
        if is_toggle_debounced(self.last_toggle_ms, now_ms):
            return False, True
        self.last_toggle_ms = now_ms
        if self.visible:
            self.visible = False
            return True, False
        self.visible = True
        return True, False

    def __repr__(self):
        return "<LauncherVisibility visible=%r last_toggle_ms=%r>" % (
            self.visible, self.last_toggle_ms)


def escape_should_close(visible):
    """ESC 只在**可见时**关闭启动器（否则会把 ESC 从应用那里吞掉）。

    §1.7 第 218 行把 ESC 列为 `LauncherVisibleChanged(false)` 的触发源之一，
    所以 ESC 关闭也要走"实际变化"判定（由 hide() 返回）。
    """
    return bool(visible)


def should_close_after_launch(app):
    """启动应用后是否关闭启动器。

    §1.2 第 140 行：关闭动作必须在应用窗口 map **之后**执行（避免焦点闪回桌面）。
    ipc-summary §5.2 第 185 行同款顺序。所以本函数只回答"要不要关"，
    时机由呈现层用 GLib.idle_add 保证（见 launcher.py）。
    · 没有可启动的 argv → **不关**（关掉会留下"点了没反应"的观感）
    """
    return bool(app is not None and getattr(app, "can_launch", False))


def frequent_caption(app):
    """Short factory captions only. Custom titles and full search names stay intact."""
    return {
        ("papyrus-workbench", "Papyrus 文档工作台"): "Papyrus",
        ("os.ming.app.recorder", "铭录工作台"): "铭录",
        ("os.ming.app.photos", "照片 · 铭览"): "照片",
    }.get((app.app_id, app.name), app.name)


def frequent_apps(catalog, pinned):
    """Preserve the user's order, then fill spare cells with everyday tools."""
    defaults = ("calculator", "notes", "calendar", "reader", "music", "ime",
                "open-package", "updates", "care", "backup", "monitor","checksum")
    priority = dict(pinned)
    for suffix in defaults:
        app_id = "os.ming.app." + suffix
        if app_id not in priority:
            priority[app_id] = len(priority)
    def rank(app):
        if app.app_id in priority:
            return priority[app.app_id]
        helper = app.app_id.casefold().startswith(("org.fcitx.", "fcitx5", "display-im", "im-config"))
        return len(priority)+int(helper)
    return sorted(catalog, key=rank)
