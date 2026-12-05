# 职责：顶栏布局与时序的**纯逻辑** —— 读 `topbar.*` 契约键，算出三个区各放什么、
#       时钟该显示什么文本。零 GTK、零 X、零 I/O，任何平台可单测。
# 契约：docs/design/ming-desktop-config-schema.md §2.2（`topbar.*`，行 370–390）
#         - 冻结组件名（`:388`）：launcher / workspace-name / clock / battery /
#           network / volume / status / user / spacer / separator
#         - 未知组件名 → 忽略该项并记 warning（不崩溃）
#         - `center_items` 默认 `[]`（允许空）
# 状态：M3 第 4 步（顶栏按契约布局；此前 panel.py 硬编码三段）
# 负责人：ming-shell（桌面外壳）
#
# --- 为什么这份逻辑必须单独成文件 ---
# panel.py 一开头就 `import gi`，在 macOS / CI 上根本 import 不了。
# 而"读 17 个 topbar 键、校验组件名、算时钟文本"全是可穷举的算术与字符串处理 ——
# 放进 panel.py 就等于永远只能靠肉眼在真机上验。
# 拆出来之后，真正不可测的只剩"把这些部件贴到窗口上"那几行。
#
# --- 三条设计决定 ---
# 1. **未知组件名忽略而不是拒绝整个列表**：用户在 settings.json 里手写错一个词，
#    代价应该是"少一个图标"，不是"顶栏空白"。
# 2. **解析失败一律回退契约默认**：顶栏是常驻表面，它起不来整个桌面看起来就是坏的。
# 3. **`clock_format=custom` 的 strftime 必须兜住**：`"%Q"` 之类的非法格式在
#    glibc 上不会抛，但会原样返回 `%Q`（更糟：看起来像"时钟显示 %Q"）；
#    而某些实现会抛 ValueError。两条路径都要处理成"回退 24h"。
import time

# 契约 `:388` 的**冻结**组件名。新增名字要先改契约，不能在这里偷偷加
# （否则设置了也不生效，属于"配置里看着有、实际没用"的静默失效）。
KNOWN_ITEMS = frozenset({
    "launcher",
    "workspace-name",
    "clock",
    "battery",
    "network",
    "volume",
    "status",
    "user",
    "spacer",
    "separator",
})

# 契约 `:385-387` 的默认布局（原样抄，不要"优化"顺序）。
DEFAULT_LEFT = ("launcher", "workspace-name")
DEFAULT_CENTER = ()
DEFAULT_RIGHT = ("volume", "network", "battery", "status", "clock")

# 契约 `:374-375` 的高度范围。渲染侧要用，放这里避免两处各写一份。
HEIGHT_MIN = 24
HEIGHT_MAX = 56
HEIGHT_DEFAULT = 32

# 契约 `:382` 的时钟格式枚举。
CLOCK_FORMATS = ("12h", "24h", "custom")

# 哪些组件受哪个 `show_*` 开关控制。契约只给了这四个 + clock，
# 其余组件没有开关（恒显示）。
_SHOW_FLAGS = {
    "clock": "show_clock",
    "battery": "show_battery",
    "network": "show_network",
    "volume": "show_volume",
    "status": "show_status",
}

# 去重时保留**第一次**出现的位置（顺序即用户意图），所以用 dict 而不是 set。
_MAX_ITEMS_PER_SECTION = 32


def _section(settings, name):
    """取 settings 的一个 section；不是 dict 就当空（配置写坏了不崩）。"""
    if not isinstance(settings, dict):
        return {}
    value = settings.get(name)
    return value if isinstance(value, dict) else {}


def _as_bool(value, default):
    """严格布尔：只认 JSON 的 true/false。

    `"false"`（字符串）与 `1`（数字）都**不**当布尔 —— 与
    `shell_model.should_launch_oobe` 同一套从严理由：配置被手写坏时，
    宁可回退契约默认，也不要"猜用户想说什么"。
    """
    return value if isinstance(value, bool) else default


def _as_uint(value, default, low, high):
    """钳制到 `[low, high]`；非整数（含 bool，bool 是 int 子类）回退默认。"""
    if isinstance(value, bool) or not isinstance(value, int):
        return default
    if value < low:
        return low
    if value > high:
        return high
    return value


def normalize_items(raw, fallback, warn=None):
    """把 `as` 列表归一成可渲染的组件名元组。

    规则（按顺序）：
      1. 非 list/tuple → 整个回退 `fallback`（配置写坏）
      2. 丢弃非字符串项
      3. 丢弃未知组件名（记 warning，不崩）
      4. 去重（保留首次出现的位置）
      5. **全部被丢掉** → 回退 `fallback`

    **第 5 条是关键**：`["typo1", "typo2"]` 归一后是空列表。
    如果原样返回空，顶栏那一段就真的什么都不显示 —— 用户会比"少一个图标"
    更困惑。但要注意：`center_items` 的 fallback 本身就是 `()`，
    所以"用户故意清空 center"和"用户写错了"都得到空 —— 两者行为一致，
    这是可接受的（center 空本来就不会让人觉得坏了）。
    """
    fallback = tuple(fallback)
    if not isinstance(raw, (list, tuple)):
        return fallback
    seen = set()
    result = []
    for item in raw:
        if len(result) >= _MAX_ITEMS_PER_SECTION:
            break
        if not isinstance(item, str):
            if warn is not None:
                warn("topbar: ignoring non-string item %r" % (item,))
            continue
        if item not in KNOWN_ITEMS:
            # 契约 `:389`：未知组件名 → 忽略该项并记 warning（不崩溃）
            if warn is not None:
                warn("topbar: unknown item %r ignored" % (item,))
            continue
        if item in seen:
            if warn is not None:
                warn("topbar: duplicate item %r ignored" % (item,))
            continue
        seen.add(item)
        result.append(item)
    if not result:
        return fallback
    return tuple(result)


def item_visible(name, settings):
    """该组件在当前设置下是否显示。

    `show_clock` / `show_battery` / `show_network` / `show_volume` /
    `show_status` 各自控制对应项（契约 `:378-384`）。
    **不在 `_SHOW_FLAGS` 里的组件恒 true** —— `launcher` / `workspace-name` /
    `user` / `spacer` / `separator` 没有开关。

    注意 `spacer` 与 `separator` 也没有开关：它们是布局原语，被 show_* 关掉
    会很反直觉（用户明明在列表里写了）。
    """
    flag = _SHOW_FLAGS.get(name)
    if flag is None:
        return True
    return _as_bool(_section(settings, "topbar").get(flag), True)


def resolve_layout(settings, warn=None):
    """读三个 `*_items` 键，返回 `{"left": [...], "center": [...], "right": [...]}`。

    返回的是**已应用 `show_*` 过滤**之后的列表 —— 渲染侧不需要再判一次，
    避免两处各写一套过滤条件（今晚已经踩过"两处路径对不上"）。
    """
    topbar = _section(settings, "topbar")
    layout = {}
    for zone, key, fallback in (
        ("left", "left_items", DEFAULT_LEFT),
        ("center", "center_items", DEFAULT_CENTER),
        ("right", "right_items", DEFAULT_RIGHT),
    ):
        items = normalize_items(topbar.get(key), fallback, warn=warn)
        layout[zone] = tuple(name for name in items if item_visible(name, settings))
    return layout


def topbar_visible(settings):
    """`topbar.enabled`（契约 `:371`，默认 true）。"""
    return _as_bool(_section(settings, "topbar").get("enabled"), True)


def topbar_height(settings):
    """`topbar.height` 钳制到契约 `:373` 的 24–56（默认 32）。"""
    return _as_uint(_section(settings, "topbar").get("height"),
                    HEIGHT_DEFAULT, HEIGHT_MIN, HEIGHT_MAX)


def topbar_position(settings):
    """`topbar.position` ∈ {top, bottom}；未知回退 `"top"`（契约 `:372`）。"""
    value = _section(settings, "topbar").get("position")
    return value if value in ("top", "bottom") else "top"


def topbar_autohide(settings):
    """`topbar.autohide`（契约 `:374`，默认 false）。"""
    return _as_bool(_section(settings, "topbar").get("autohide"), False)


def topbar_transparent(settings):
    """`topbar.transparent`（契约 `:375`，默认 true）。"""
    return _as_bool(_section(settings, "topbar").get("transparent"), True)


#: `_NET_WM_STRUT_PARTIAL` 的元素个数（EWMH：4 个厚度 + 4×2 个起止）。
STRUT_LENGTH = 12
STRUT_ATOM = "_NET_WM_STRUT_PARTIAL"


def strut_values_top(settings, screen_width, collapsed=False):
    """顶栏占**顶部**时 `_NET_WM_STRUT_PARTIAL` 的 12 个 CARDINAL。

    EWMH 顺序：left, right, top, bottom,
               left_start_y, left_end_y, right_start_y, right_end_y,
               top_start_x, top_end_x, bottom_start_x, bottom_end_x。

    返回长 12 的 list[int]：
      - `top` = 顶栏高度（收起时 0）
      - `top_start_x` = 0、`top_end_x` = `screen_width - 1`（整条边都保留）
      - 其余 10 个恒 0

    **为什么必须发这个属性**：顶栏是受管窗口、占 32px，但不发布 strut 时
    `ming-wm` 算不出"这块边被占了"，`_NET_WORKAREA` 仍是全屏，最大化窗口
    会盖住顶栏。PM 早先修过 WM 的**读**侧（`4dc0f84`），**写侧从来没做**。

    **`collapsed`（autohide 收起）必须传 True → 全 0**：契约 §1.5 的顺序要求是
    "先清 strut → 等 ming-wm 重算 → 再收起"，否则收起后工作区仍按 32px 缩进，
    屏幕顶上留一条抓不到的空白。

    `topbar.enabled = false` 视为"整条不存在"，同样全 0。
    """
    if not topbar_visible(settings):
        return [0] * STRUT_LENGTH
    if collapsed:
        return [0] * STRUT_LENGTH
    try:
        width = int(screen_width or 0)
    except (TypeError, ValueError):
        width = 0
    height = topbar_height(settings)
    if width <= 0:
        # 屏宽未知时仍要发 strut（否则顶栏一定被盖），区间退化成 0..0：
        # 宽度信息只影响"哪几个 x 上保留"，top 厚度才是决定工作区的那一位。
        width = 1
    values = [0] * STRUT_LENGTH
    values[2] = height              # top
    values[8] = 0                   # top_start_x
    values[9] = width - 1           # top_end_x
    return values


def strut_is_empty(values):
    """12 个值是否全 0（= 不保留任何边缘）。用于判断"要不要发一次清零"。"""
    if not values:
        return True
    try:
        return not any(int(v) for v in values)
    except (TypeError, ValueError):
        return True


#: 自动隐藏时留在屏幕上的"唤出条"高度（px）。
#:
#: 为什么必须有这条而不是"完全隐藏"：顶栏隐藏后若一个像素都不剩，**指针
#: 再也进不到顶栏窗口里**，也就不会产生 motion 事件 → 顶栏永远唤不回来。
#: 留一条可用边是这套机制能工作的前提（现代桌面普遍用 1–4px）。
AUTOHIDE_BAND_DEFAULT = 2
AUTOHIDE_BAND_MAX = 8


def autohide_band(hover_band=AUTOHIDE_BAND_DEFAULT):
    """归一"唤出条"高度，钳制到 1–`AUTOHIDE_BAND_MAX`。

    单独抽出来是因为 UI 侧每次收起/展开都要用它算窗口高度，
    两处各写一份钳制必然漂移。
    """
    try:
        band = int(hover_band)
    except (TypeError, ValueError):
        return AUTOHIDE_BAND_DEFAULT
    if band < 1:
        return 1
    if band > AUTOHIDE_BAND_MAX:
        return AUTOHIDE_BAND_MAX
    return band


def should_autohide(settings, pointer_y, window_h, hover_band=AUTOHIDE_BAND_DEFAULT):
    """顶栏此刻是否应当**收起**（`True` = 收起）。

    契约 `:374` `topbar.autohide`（默认 `false`）。

    规则：
      - `autohide` 为假 → **恒不收起**（指针位置完全无关）
      - `autohide` 为真 → 指针在顶部 `hover_band` 像素内（**含边界**）时显示，
        否则收起

    `pointer_y is None` = 指针不在顶栏上（还没收到 motion，或已离开窗口）
    → autohide 开启时收起。

    失败方向一律取"**显示**"：顶栏是常驻表面，判错一次就是
    "顶栏消失且唤不回"。所以坏 settings、非数值指针、负 y 全部落到显示。
    """
    if not topbar_autohide(settings):
        return False
    band = autohide_band(hover_band)
    if pointer_y is None:
        return True
    try:
        y = float(pointer_y)
    except (TypeError, ValueError):
        return False
    if y != y:                    # NaN：比较恒假，显式判掉，否则会走到"收起"
        return False
    if y < 0:
        return False
    return y > band


def clock_format(settings):
    """`topbar.clock_format` ∈ {12h, 24h, custom}；未知回退 `"24h"`（契约 `:379`）。"""
    value = _section(settings, "topbar").get("clock_format")
    return value if value in CLOCK_FORMATS else "24h"


def _custom_format(settings):
    """`topbar.clock_custom` 的 strftime 串；空或非字符串返回 None。"""
    value = _section(settings, "topbar").get("clock_custom")
    if not isinstance(value, str) or not value.strip():
        return None
    return value


# 允许出现在 `clock_custom` 里的 strftime 指令（白名单）。
# **为什么白名单而不是黑名单**：未知指令在各平台的行为不一致 ——
#   · macOS / 部分 glibc 版本：`strftime("%Q")` **抛** ValueError；
#   · 本机 glibc：`strftime("%Q")` 返回 **"Q"**（把 % 剥掉，不抛）；
#   · 某些实现：原样返回 "%Q"。
# 三种都得处理。只靠"抛没抛"或"结果里有没有 %"都会漏掉第二种 ——
# 实测这一条正是本机（macOS）的行为，用户会看到时钟显示一个 "Q"。
_ALLOWED_DIRECTIVES = frozenset("aAbBcCdDeFgGhHIjklmMnpPrRsStTuUVwWxXyYzZ%+")


def _format_is_safe(fmt):
    """校验 `fmt` 里每个 `%` 后面跟的是已知指令。

    这样三条失败路径统一在**调用前**判掉，不依赖平台行为。
    """
    if not isinstance(fmt, str) or not fmt:
        return False
    i = 0
    while i < len(fmt):
        if fmt[i] != "%":
            i += 1
            continue
        if i + 1 >= len(fmt):
            return False            # 结尾孤零零一个 "%"，各平台行为也不一致
        directive = fmt[i + 1]
        if directive in "EO":       # %E / %O 后面还要再跟一个指令
            if i + 2 >= len(fmt):
                return False
            directive = fmt[i + 2]
            i += 3
            if directive not in _ALLOWED_DIRECTIVES:
                return False
            continue
        if directive not in _ALLOWED_DIRECTIVES:
            return False
        i += 2
    return True


def _strftime_safe(fmt, tm):
    """`time.strftime` 的兜底包装。失败返回 None（调用方回退）。

    前缀校验（`_format_is_safe`）+ 异常捕获 + 结果复查，三重：
    任何一层发现不对都回退，绝不把 `"Q"` 或 `"%Q"` 显示给用户。
    """
    if not _format_is_safe(fmt):
        return None
    try:
        text = time.strftime(fmt, tm)
    except (ValueError, OSError):
        return None
    if not text or "%" in text:
        return None
    return text


def clock_text(now, settings, with_seconds=False):
    """返回 `(时间文本, 日期文本)`。任一为 `""` 表示那一块不渲染。

    契约 `:378-381`：
      · `show_clock == false` → 时间返回 `""`（整个时钟不渲染）
      · `clock_format == "12h"` → `%I:%M`（+ 单独的 AM/PM 标记由调用方取）
      · `clock_format == "24h"` → `%H:%M`
      · `clock_format == "custom"` → `clock_custom` 的 strftime；非法则回退 24h
      · `show_date == false` → 日期返回 `""`

    `now`：`time.struct_time`、`datetime` 或 epoch 秒都行（易测）。
    **不读 locale**：契约给了显式枚举，就按枚举来 —— "跟随 locale"是旧
    `clock.py` 的行为，这里换成契约驱动，否则用户选 24h 却被 locale 覆盖。
    """
    tm = _as_struct_time(now)
    if not item_visible("clock", settings):
        return "", ""
    fmt = clock_format(settings)
    if fmt == "12h":
        text = _strftime_safe("%I:%M", tm)
    elif fmt == "custom":
        text = _strftime_safe(_custom_format(settings) or "", tm)
        if text is None:
            # 非法 custom 格式 → 回退 24h（契约 §0.1 的"未知枚举回退"同理）
            text = _strftime_safe("%H:%M", tm)
    else:
        text = _strftime_safe("%H:%M", tm)
    if text is None:
        text = "%02d:%02d" % (tm.tm_hour, tm.tm_min)
    if with_seconds:
        text = "%s:%02d" % (text, tm.tm_sec)
    if not _as_bool(_section(settings, "topbar").get("show_date"), True):
        return text, ""
    return text, _strftime_safe("%Y-%m-%d", tm) or ""


def ampm_marker(now, settings):
    """`12h` 模式下的上下午标记；其他格式返回 `""`（不显示）。"""
    if clock_format(settings) != "12h":
        return ""
    if not item_visible("clock", settings):
        return ""
    marker = time.strftime("%p", _as_struct_time(now))
    return marker or ""


def _as_struct_time(now):
    """把 `now` 归一成 `time.struct_time`。None = 当前时间。"""
    if now is None:
        return time.localtime()
    if isinstance(now, time.struct_time):
        return now
    # datetime 有 timetuple()；int/float 当 epoch 秒。
    timetuple = getattr(now, "timetuple", None)
    if callable(timetuple):
        return now.timetuple()
    return time.localtime(float(now))


# ---------------------------------------------------------------------------
# 工作区名（M7）
#
# 契约 `:387`：左区第二项 `workspace-name` 显示**当前**工作区名。
# 缺陷形态：`panel.py` 里写死 `Gtk.Label(label="工作区 1")`，注释自己写着
# "M3 阶段是占位" —— 于是顶栏**永远**显示「工作区 1」，即用户切到第 3 个
# 工作区，顶栏还在说「工作区 1」。这是"界面对用户撒谎"（C 角复核的同一类）。
#
# 真值来源：
#   `_NET_CURRENT_DESKTOP`（root，CARDINAL，0 基）
#   `_NET_DESKTOP_NAMES`（root，UTF8_STRING 列表，契约 `:176` 默认
#                        ["主","工作","娱乐","其他"]）
#
# 这里只做**纯文本**计算，读 X 属性那步在 panel.py —— 这样能在 Mac 上单测。
# ---------------------------------------------------------------------------

# 契约 `:176` 的默认名。WM 没发 `_NET_DESKTOP_NAMES` 时退到这个。
DEFAULT_DESKTOP_NAMES = ("主", "工作", "娱乐", "其他")


def workspace_text(current, names=None):
    """当前工作区 → 顶栏要显示的文字。

    `current` 是 `_NET_CURRENT_DESKTOP` 的值（0 基），`None` 表示读不到。

    **为什么要返回"工作区 N"而不是只用名字**：
      · 小白看不出「主」「工作」是工作区，加上前缀才知道这是个切换器；
      · WM 没发 names 时也得有东西显示，不能留空（顶栏突然少一块最吓人）。

    越界/读不到时返回「工作区 1」而不是空串 —— 顶栏**必须**始终有内容，
    宁可显示一个保守的默认值，也不要让左区突然塌一块。
    """
    idx = 0
    if isinstance(current, bool) or not isinstance(current, int):
        idx = 0
    elif current < 0:
        idx = 0
    else:
        idx = current

    text = None
    if names:
        try:
            if idx < len(names):
                text = names[idx]
        except TypeError:
            text = None

    if text:
        return "%s（工作区 %d）" % (text, idx + 1)
    return "工作区 %d" % (idx + 1)
