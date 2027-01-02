# 职责：通知的**全部纯逻辑** —— 对象模型、历史队列、replaces_id 语义、过期计算、
#       降噪（去重 + 限流）、免打扰（DND / 定时 DND）、按应用分组、序列化，
#       以及通知窗口的位置计算（右上角堆叠 + 屏幕边界钳制）。
#       **本文件不 import gi / 不碰 D-Bus / 不建窗口** —— 因此 macOS 与 CI 上能跑，
#       gpuhome 停机时也照样能验证策略。
# 契约：docs/design/ming-desktop-dbus-api.md
#         §6.1 能力/服务器信息；§6.2 参数处理与服务器行为（replaces_id、expire_timeout、
#         最多 4 条可见、队列 50、历史 200）；§6.3 hints；§6.4 DND/全屏/锁屏
#       docs/design/ming-desktop-config-schema.md
#         §1.7 notifications.*（dnd / dnd_schedule / position / timeout / history_size /
#              show_on_lock / show_on_fullscreen / blocked_apps）
#         §5.2 color-notification-bg、§5.8 z-notification
# 状态：M3 第 5 步（通知守护的策略层；D-Bus 与 GTK 在 notifications.py）
# 负责人：ming-shell（桌面外壳）
#
# --- 为什么策略与 D-Bus 必须分开（不是洁癖，是可用性）---
#
# 1) 验收环境不齐：macOS 上没有 session bus、没有 PyGObject（实测 `import gi`
#    直接 ModuleNotFoundError），gpuhome 当前账户余额不足。策略层要是长在
#    Gio.DBusConnection 上，这一整块逻辑就**一条都测不了**。
# 2) 真正的 bug 都在策略里：replaces_id 写错会让同一个 id 越堆越多；淘汰方向
#    写反会把新通知丢掉；DND 判断漏一处就会在锁屏上弹隐私内容。这些都能用
#    纯函数钉死，而"窗口画出来没有"只能在真 X 上验 —— 两件事的验证成本差三个
#    数量级，混在一起就等于放弃前者。
# 3) 契约要求通知守护**内嵌在 ming-shell**（§6：省一个 GTK 进程约 25 MB RSS，
#    对 2 GB 地板有意义）。内嵌意味着它和顶栏共享主循环，策略层必须是可重入的
#    纯对象，不能自己抓主循环。
#
# --- 26.4.x 的意图怎么落到这里（原文见 modules/03_desktop.sh:7466-7491）---
#
# 26.4.x 用 xfce4-notifyd + 一份 XML：
#     notify-location=3      → 右上角。→ position="top-right"，几何见 layout_positions()
#     theme=Smoke            → 外观。→ 已由令牌接管（color-notification-bg）
#     initial-opacity=1.0    → 入场不透明。→ 不做淡入（只做淡出/滑出，见下）
#     expire-timeout=3       → **注意：xfce 的这个键是"秒"**，3 s。但契约 §6.2
#                              冻结默认 5000 ms，且 §1.7 notifications.timeout 默认
#                              5000。取契约值（5000 ms）为默认；3 s 是旧实现的
#                              观感，不改契约。已在交付说明里点明。
#     do-fadeout=true        → 退场淡出。→ 保留为呈现层意图（DEFAULT_FADE_OUT_MS）
#     do-slideout=true       → 退场滑出。→ 同上（DEFAULT_SLIDE_OUT_PX）
#     log-only=false         → 正常弹。→ 对应 notify() 的 show 分支
#     log-max-size=50        → 历史 50 条。→ QUEUE_LIMIT=50（内存队列），持久化
#                              历史另按 §6.2 的 200 条（history_size）
#     known-applications     → 允许清单。**刻意不继承**：这是 xfce 特有的
#                              "哪些应用出现在通知设置列表里"的 UI 元数据，
#                              没有行为含义。v1 用 notifications.blocked_apps
#                              做**反向**控制（黑名单），语义更清楚。
#
# "通知降噪"那一段（同一段 XML）**没有**给出合并/限流规则 —— 它的"降噪"实际是
# 关掉了 do-fadeout 之外的噪声源：log-only=false（不做"只记录不弹"）、
# 固定主题与不透明度（不因应用而异）、以及一份很短的 known-applications
# 白名单。所以"继承意图"= 让重复通知**不再制造新气泡**，而不是照抄 XML。
# 本文件把它重新表达为三条可测规则（DEDUP / RATE / MERGE），见 decide()。
import json
import os
import re
import time

# ---------------------------------------------------------------------------
# 常量（契约 §6.2 / §6.3 / §1.7）
# ---------------------------------------------------------------------------
URGENCY_LOW = 0
URGENCY_NORMAL = 1
URGENCY_CRITICAL = 2

# 契约 §6.2：默认停留 5000 ms；上限 60000 ms。
DEFAULT_TIMEOUT_MS = 5000
MAX_TIMEOUT_MS = 60000
# 契约 §6.2：最多 4 条可见，更多进队列；内存队列最多 50 条。
MAX_VISIBLE = 4
QUEUE_LIMIT = 50
# 契约 §6.2 / §1.7：持久化历史 200 条（notifications.history_size 的默认值与上限）。
DEFAULT_HISTORY_SIZE = 200
MIN_HISTORY_SIZE = 10
# 契约 §6.2：body 超 2000 字节截断。
MAX_BODY_BYTES = 2000
# 契约 §6.4：应用退出后其通知 60 s 自动清除。
APP_EXIT_GRACE_S = 60.0

# 降噪参数（本文件新增，契约未冻结数值 —— 见文件头对 26.4.x 意图的解读）。
#   DEDUP：同 app + 同 summary + 同 body 在 10 s 内合并成一条（计数 +1）
#   RATE ：同 app 在 60 s 内最多产生 5 条**不同**通知，超出合并到最近一条
DEDUP_WINDOW_S = 10.0
RATE_WINDOW_S = 60.0
RATE_LIMIT = 5

# 26.4.x 的 do-fadeout / do-slideout 意图（呈现层用；此处只作为常量与测试锚点）。
DEFAULT_FADE_OUT_MS = 180
DEFAULT_SLIDE_OUT_PX = 24

# 状态取值
STATE_ACTIVE = "active"
STATE_QUEUED = "queued"
STATE_CLOSED = "closed"

# 决策原因（便于日志与单测断言，不对外暴露给 D-Bus 客户端）
REASON_NEW = "new"
REASON_REPLACED = "replaced"
REASON_MERGED = "merged"
REASON_RATE_LIMITED = "rate-limited"
REASON_DND = "dnd"
REASON_FULLSCREEN = "fullscreen"
REASON_LOCKED = "locked"
REASON_QUEUED = "queued"
REASON_DROPPED = "dropped"

# NotificationClosed 的 reason（与 notify_contract 保持一致，此处复制常量避免
# 纯逻辑层反向依赖契约层；notify_contract 里是权威定义，测试会比对两者）。
_CLOSE_EXPIRED = 1
_CLOSE_DISMISSED = 2
_CLOSE_BY_CALL = 3
_CLOSE_REPLACED = 4

# Pango 标签白名单（契约 §6.2：b/i/u/a/span）。
ALLOWED_TAGS = ("b", "i", "u", "a", "span")

_TAG_RE = re.compile(r"<\s*(/?)\s*([A-Za-z][A-Za-z0-9]*)\b([^<>]*)>")


# ---------------------------------------------------------------------------
# 文本处理：markup 白名单 + 截断
# ---------------------------------------------------------------------------
def sanitize_markup(text, max_bytes=MAX_BODY_BYTES):
    """按白名单清洗 body：保留 b/i/u/a/span，其余标签剥离（保留内部文本）。

    契约 §6.2 要求"必须做标签白名单（b/i/u/a/span），剥离 <script> 等"，
    并"超 2000 字节截断"。`<a href="javascript:...">` 同样被剥成纯文本
    （Pango 不执行脚本，但也不该把 javascript: 当链接交给用户点）。

    返回 (clean_text, truncated)。truncated 表示是否因长度被截断。
    """
    if text is None:
        return "", False
    if not isinstance(text, str):
        text = str(text)

    def replace(match):
        closing, name, attrs = match.group(1), match.group(2).lower(), match.group(3)
        if name not in ALLOWED_TAGS:
            return ""                      # 未知标签：丢掉标签，保留文本
        if closing:
            return "</%s>" % name
        if name == "a":
            # 只允许 http/https/mailto；javascript: 之类整段丢弃属性。
            href = re.search(r'href\s*=\s*"([^"]*)"', attrs or "")
            if not href:
                href = re.search(r"href\s*=\s*'([^']*)'", attrs or "")
            value = (href.group(1) if href else "").strip()
            lowered = value.lower()
            if lowered.startswith(("http://", "https://", "mailto:")):
                return '<a href="%s">' % value
            return "<a>"
        return "<%s>" % name

    cleaned = _TAG_RE.sub(replace, text)
    # 契约要求截断到 2000 字节；按字节算但不要切坏 UTF-8。
    encoded = cleaned.encode("utf-8")
    if len(encoded) <= max_bytes:
        return cleaned, False
    truncated = encoded[:max_bytes].decode("utf-8", "ignore")
    return truncated, True


def parse_hints(hints):
    """把 D-Bus 的 a{sv}（已解包成 python 值）归一化成策略层用的字典。

    未知 hint **必须忽略，不得报错**（契约 §6.3）。这里只挑我们认识的键，
    其余原样丢进 extras（便于日志，不参与决策）。
    """
    result = {
        "urgency": URGENCY_NORMAL,
        "category": "",
        "desktop_entry": "",
        "transient": False,
        "resident": False,
        "suppress_sound": False,
        "sound_name": "",
        "sound_file": "",
        "image_data": None,
        "priority": "",
        "care_mode_text": "",
        "extras": {},
    }
    if not hints:
        return result
    if not isinstance(hints, dict):
        return result

    raw_urgency = hints.get("urgency", URGENCY_NORMAL)
    result["urgency"] = _coerce_urgency(raw_urgency)

    def text(key):
        value = hints.get(key, "")
        if value is None:
            return ""
        if isinstance(value, bytes):
            return value.decode("utf-8", "replace")
        return str(value)

    result["category"] = text("category")
    result["desktop_entry"] = text("desktop-entry")
    result["sound_name"] = text("sound-name")
    result["sound_file"] = text("sound-file")
    result["priority"] = text("X-Ming-Priority")
    result["care_mode_text"] = text("X-Ming-CareMode-Text")

    def flag(key):
        value = hints.get(key, False)
        if isinstance(value, bool):
            return value
        try:
            return bool(int(value))
        except (TypeError, ValueError):
            return bool(value)

    result["transient"] = flag("transient")
    result["resident"] = flag("resident")
    result["suppress_sound"] = flag("suppress-sound")

    # 契约 §6.3：image-data 与 icon_data 两种拼写都要接受；x/y 明确忽略。
    image = hints.get("image-data", hints.get("image_data",
                                             hints.get("icon_data")))
    if image is not None:
        result["image_data"] = _check_image_data(image)

    known = {
        "urgency", "category", "desktop-entry", "transient", "resident",
        "suppress-sound", "sound-name", "sound-file", "image-data", "image_data",
        "icon_data", "x", "y", "action-icons", "X-Ming-Priority",
        "X-Ming-Actions", "X-Ming-CareMode-Text",
    }
    for key, value in hints.items():
        if key not in known:
            result["extras"][key] = value
    return result


def _coerce_urgency(value):
    """urgency 的 D-Bus 类型是 `y`（byte）；容忍 int/bytes/bool/None。"""
    if isinstance(value, bool):
        return URGENCY_CRITICAL if value else URGENCY_NORMAL
    if isinstance(value, (bytes, bytearray)):
        return (value[0] if value else URGENCY_NORMAL) & 0xFF
    try:
        number = int(value)
    except (TypeError, ValueError):
        return URGENCY_NORMAL
    return max(URGENCY_LOW, min(URGENCY_CRITICAL, number))


def _check_image_data(image):
    """契约 §6.3：内联图 ≤256×256、≤512 KB，超出忽略。返回合法则原样返回。"""
    try:
        width, height = int(image[0]), int(image[1])
        data = image[6]
    except (TypeError, IndexError, ValueError):
        return None
    if width <= 0 or height <= 0 or width > 256 or height > 256:
        return None
    try:
        size = len(data)
    except TypeError:
        return None
    if size > 512 * 1024:
        return None
    return image


def compute_timeout(expire_timeout, urgency=URGENCY_NORMAL,
                    default_ms=DEFAULT_TIMEOUT_MS, max_ms=MAX_TIMEOUT_MS):
    """契约 §6.2 的 expire_timeout 三态语义。

      -1（或任何负数）= 用服务器默认（default_ms，契约 5000）
       0            = 永不超时，**但仅当 urgency=critical**；否则按默认
       正数         = 毫秒，上限 max_ms（契约 60000）

    额外：urgency=critical **永不自动超时**（契约 §6.3），因此恒为 0。
    返回 0 表示"永不超时"，正数表示停留毫秒。
    """
    if expire_timeout is None:
        value = -1
    else:
        try:
            value = int(expire_timeout)
        except (TypeError, ValueError):
            value = -1

    if value < 0:
        resolved = default_ms
    elif value == 0:
        resolved = 0 if urgency >= URGENCY_CRITICAL else default_ms
    else:
        resolved = min(value, max_ms)

    if urgency >= URGENCY_CRITICAL:
        resolved = 0
    if resolved:
        resolved = max(1, min(resolved, max_ms))
    return resolved


# ---------------------------------------------------------------------------
# 定时免打扰（notifications.dnd_schedule，形如 ["22:00-07:00"]）
# ---------------------------------------------------------------------------
_TIME_RE = re.compile(r"^\s*(\d{1,2}):(\d{2})\s*$")


def parse_schedule_window(text):
    """把 "22:00-07:00" 解析成 (start_minutes, end_minutes)；非法返回 None。"""
    if not isinstance(text, str) or "-" not in text:
        return None
    start_text, _, end_text = text.partition("-")
    start = _TIME_RE.match(start_text)
    end = _TIME_RE.match(end_text)
    if not start or not end:
        return None
    sh, sm = int(start.group(1)), int(start.group(2))
    eh, em = int(end.group(1)), int(end.group(2))
    if not (0 <= sh <= 23 and 0 <= sm <= 59 and 0 <= eh <= 23 and 0 <= em <= 59):
        return None
    return (sh * 60 + sm, eh * 60 + em)


def in_schedule_window(minutes_of_day, window):
    """某时刻（一天中的分钟数）是否落在窗口内；支持跨零点。"""
    if window is None:
        return False
    start, end = window
    if start == end:
        return False                        # 空窗口（同一时刻）不算命中
    if start < end:
        return start <= minutes_of_day < end
    return minutes_of_day >= start or minutes_of_day < end


def dnd_active(enabled, schedule, timestamp=None):
    """免打扰是否生效 = 手动开关 或 落在任一 dnd_schedule 窗口内。

    schedule 里的非法项**静默跳过**（设置文件可能被手改成垃圾）。
    """
    if enabled:
        return True
    if not schedule:
        return False
    moment = time.localtime(timestamp) if timestamp is not None else time.localtime()
    minutes = moment.tm_hour * 60 + moment.tm_min
    for entry in schedule:
        window = parse_schedule_window(entry)
        if window is not None and in_schedule_window(minutes, window):
            return True
    return False


# ---------------------------------------------------------------------------
# 通知对象
# ---------------------------------------------------------------------------
class Notification:
    """一条通知。字段全部是纯数据，可直接 JSON 化。"""

    __slots__ = (
        "id", "app_name", "summary", "body", "app_icon", "urgency", "category",
        "actions", "timeout_ms", "created_at", "updated_at", "count", "state",
        "transient", "resident", "closed_reason", "unread", "sender",
    )

    def __init__(self, id=0, app_name="", summary="", body="", app_icon="",
                 urgency=URGENCY_NORMAL, category="", actions=(), timeout_ms=0,
                 created_at=0.0, updated_at=0.0, count=1, state=STATE_CLOSED,
                 transient=False, resident=False, closed_reason=None, unread=True):
        self.id = int(id)
        self.app_name = app_name
        self.summary = summary
        self.body = body
        self.app_icon = app_icon
        self.urgency = urgency
        self.category = category
        self.actions = tuple(actions or ())
        self.timeout_ms = int(timeout_ms)
        self.created_at = float(created_at)
        self.updated_at = float(updated_at)
        self.count = int(count)
        self.state = state
        self.transient = bool(transient)
        self.resident = bool(resident)
        self.closed_reason = closed_reason
        self.unread = unread
        self.sender = None  # live D-Bus peer only, never restored

    # -- 排序/去重用的身份键 -------------------------------------------
    def dedup_key(self):
        """降噪用：同 app + 同 summary + 同 body 视为"同一类"重复通知。"""
        return (self.app_name, self.summary, self.body)

    def is_critical(self):
        return self.urgency >= URGENCY_CRITICAL

    def expires_at(self):
        """绝对过期时刻；timeout_ms=0 表示永不超时，返回 None。"""
        if self.timeout_ms <= 0:
            return None
        return self.updated_at + self.timeout_ms / 1000.0

    # -- 序列化 --------------------------------------------------------
    def to_dict(self):
        return {
            "id": self.id,
            "app_name": self.app_name,
            "summary": self.summary,
            "body": self.body,
            "app_icon": self.app_icon,
            "urgency": self.urgency,
            "category": self.category,
            "unread": self.unread,
            # Action IDs can carry private state and belong to a live sender.
            "actions": [],
            "timeout_ms": self.timeout_ms,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "count": self.count,
            "state": self.state,
            "transient": self.transient,
            "resident": self.resident,
            "closed_reason": self.closed_reason,
        }

    @classmethod
    def from_dict(cls, data):
        """宽容反序列化：缺字段用默认值，类型不对就退默认值，**绝不抛异常**。"""
        if not isinstance(data, dict):
            return None
        summary = data.get("summary") or ""
        if not isinstance(summary, str):
            summary = str(summary)
        try:
            urgency = int(data.get("urgency", URGENCY_NORMAL))
        except (TypeError, ValueError):
            urgency = URGENCY_NORMAL
        try:
            actions = tuple(data.get("actions") or ())
        except TypeError:
            actions = ()
        def number(key, default=0.0):
            try:
                return float(data.get(key, default))
            except (TypeError, ValueError):
                return default
        try:
            ident = int(data.get("id", 0))
        except (TypeError, ValueError):
            ident = 0
        try:
            timeout_ms = int(data.get("timeout_ms", 0))
        except (TypeError, ValueError):
            timeout_ms = 0
        try:
            count = max(1, int(data.get("count", 1)))
        except (TypeError, ValueError):
            count = 1
        state = data.get("state", STATE_CLOSED)
        if state not in (STATE_ACTIVE, STATE_QUEUED, STATE_CLOSED):
            state = STATE_CLOSED
        body = data.get("body") or ""
        if not isinstance(body, str):
            body = str(body)
        app_name = data.get("app_name") or ""
        if not isinstance(app_name, str):
            app_name = str(app_name)
        app_icon = data.get("app_icon") or ""
        if not isinstance(app_icon, str):
            app_icon = str(app_icon)
        category = data.get("category") or ""
        if not isinstance(category, str):
            category = str(category)
        return cls(
            id=ident, app_name=app_name, summary=summary, body=body,
            app_icon=app_icon, urgency=urgency, category=category,
            actions=actions, timeout_ms=timeout_ms,
            created_at=number("created_at"), updated_at=number("updated_at"),
            count=count, state=state,
            transient=bool(data.get("transient", False)),
            resident=bool(data.get("resident", False)),
            closed_reason=data.get("closed_reason"),
            unread=data.get("unread", state != STATE_CLOSED) is True,
        )

    def __repr__(self):
        return ("Notification(id=%d, app=%r, summary=%r, state=%s, count=%d)"
                % (self.id, self.app_name, self.summary[:24], self.state,
                   self.count))


class Decision:
    """一次 notify() 的决策结果。D-Bus/GTK 层照此行动，不再自己判断策略。

    show   : 需要新建/重新显示一个气泡（并播放入场）
    update : 已有气泡需要**原地**更新内容（不重播入场，不新增 id）
    evicted: 需要发 NotificationClosed 的 (id, reason) 列表（被淘汰/挤掉）
    """

    __slots__ = ("id", "show", "update", "reason", "evicted", "notification")

    def __init__(self, id=0, show=False, update=False, reason=REASON_DROPPED,
                 evicted=(), notification=None):
        self.id = id
        self.show = show
        self.update = update
        self.reason = reason
        self.evicted = tuple(evicted)
        self.notification = notification

    def __repr__(self):
        return ("Decision(id=%d, show=%s, update=%s, reason=%s, evicted=%r)"
                % (self.id, self.show, self.update, self.reason,
                   list(self.evicted)))


class CloseResult:
    """close()/expire_due() 的结果：哪些关掉了、哪些该顶上来。"""

    __slots__ = ("closed", "reason", "promoted")

    def __init__(self, closed=False, reason=None, promoted=()):
        self.closed = closed
        self.reason = reason
        self.promoted = tuple(promoted)

    def __repr__(self):
        return ("CloseResult(closed=%s, reason=%r, promoted=%r)"
                % (self.closed, self.reason, list(self.promoted)))


# ---------------------------------------------------------------------------
# 位置计算（契约 §6.2「右上角堆叠」；26.4.x notify-location=3）
# ---------------------------------------------------------------------------
def layout_positions(count, screen_width, screen_height, *, item_height=88,
                     gap=8, margin=12, top_offset=32, width=360,
                     anchor="top-right", screen_x=0, screen_y=0):
    """算第 0..count-1 个通知气泡的 (x, y)。**纯函数**，不碰 GTK/X。

    约定：
      - 第 0 个在最上，依次向下堆叠（anchor="top-right"/"top-center"）
      - anchor="bottom-right" 时第 0 个在最下，依次向上
      - 永远做屏幕边界钳制：x 与 y 都落在 [边距, 屏宽/屏高-边距] 内；
        屏比气泡还小时退化为边距（宁可压住也不飞出屏幕）
      - top_offset 是顶栏高度（通知不盖顶栏）

    返回 [(x, y), …]，长度 = max(0, count)。
    """
    if count is None:
        return []
    try:
        total = int(count)
    except (TypeError, ValueError):
        return []
    if total <= 0:
        return []
    try:
        screen_width = int(screen_width)
        screen_height = int(screen_height)
        width = int(width)
        item_height = int(item_height)
        gap = int(gap)
        margin = int(margin)
        top_offset = int(top_offset)
    except (TypeError, ValueError):
        return []

    top_limit = max(0, top_offset + margin)
    bottom_limit = max(top_limit, screen_height - margin - item_height)

    if anchor == "top-center":
        x = screen_x + (screen_width - width) // 2
    elif anchor == "bottom-right":
        x = screen_x + screen_width - width - margin
    else:                                   # top-right（默认，26.4.x 的 3）
        x = screen_x + screen_width - width - margin
    x = max(screen_x + margin, min(x, screen_x + screen_width - width - margin))
    if screen_width - width < 2 * margin:   # 屏太窄：钉在左边距
        x = screen_x + margin

    positions = []
    for index in range(total):
        if anchor == "bottom-right":
            y = bottom_limit - index * (item_height + gap)
        else:
            y = top_limit + index * (item_height + gap)
        y = max(top_limit, min(y, bottom_limit))
        positions.append((x, y))
    return positions


def visible_slots(max_visible=MAX_VISIBLE, count=None):
    """当前还能显示几条（用于"超过 4 条进队列"的判断）。"""
    try:
        limit = int(max_visible)
    except (TypeError, ValueError):
        limit = MAX_VISIBLE
    if count is None:
        return limit
    return max(0, limit - int(count))


# ---------------------------------------------------------------------------
# 模型
# ---------------------------------------------------------------------------
class NotificationModel:
    """通知的状态机 + 策略。**没有 I/O，没有定时器，时间由调用方传入**。

    三层结构（对应契约 §6.2 的三个数字）：
      active  : 正在屏幕上的 id，顺序 = 从上到下的堆叠顺序，上限 MAX_VISIBLE=4
      queue   : 等待空位的 id，上限 QUEUE_LIMIT=50，超限丢**最旧**的
      history : 通知中心的历史，上限 history_size（默认 200），超限丢**最旧**的
    """

    def __init__(self, history_size=DEFAULT_HISTORY_SIZE, queue_limit=QUEUE_LIMIT,
                 max_visible=MAX_VISIBLE, default_timeout_ms=DEFAULT_TIMEOUT_MS,
                 dedup_window_s=DEDUP_WINDOW_S, rate_window_s=RATE_WINDOW_S,
                 rate_limit=RATE_LIMIT, blocked_apps=(), dnd=False,
                 dnd_schedule=(), max_body_bytes=MAX_BODY_BYTES,
                 fullscreen=False, locked=False):
        try:
            history_size = int(history_size)
        except (TypeError, ValueError):
            history_size = DEFAULT_HISTORY_SIZE
        self.history_size = max(MIN_HISTORY_SIZE, min(DEFAULT_HISTORY_SIZE,
                                                      history_size))
        self.queue_limit = max(1, int(queue_limit))
        self.max_visible = max(1, int(max_visible))
        self.default_timeout_ms = int(default_timeout_ms)
        self.dedup_window_s = float(dedup_window_s)
        self.rate_window_s = float(rate_window_s)
        self.rate_limit = max(1, int(rate_limit))
        self.max_body_bytes = int(max_body_bytes)
        self.blocked_apps = set(blocked_apps or ())
        self.dnd = bool(dnd)
        self.dnd_schedule = tuple(dnd_schedule or ())
        self.fullscreen = bool(fullscreen)
        self.locked = bool(locked)

        self._next_id = 1
        self._by_id = {}
        self.history = []          # list[Notification]，最旧在前
        self.active = []           # list[int]
        self.queue = []            # list[int]

    # -- 查询 ----------------------------------------------------------
    def get(self, ident):
        return self._by_id.get(int(ident)) if ident else None

    def active_notifications(self):
        return [self._by_id[i] for i in self.active if i in self._by_id]

    def queued_notifications(self):
        return [self._by_id[i] for i in self.queue if i in self._by_id]

    def grouped_by_app(self):
        """按应用分组（通知中心用）。组内最近在前，组间按最新时间倒序。"""
        groups = {}
        for item in reversed(self.history):
            groups.setdefault(item.app_name or "系统", []).append(item)
        return dict(sorted(groups.items(),
                           key=lambda kv: (kv[1][0].updated_at if kv[1] else 0),
                           reverse=True))

    def unread_count(self):
        return sum(item.unread for item in self.history)

    def remove_history(self, ident):
        """Only remove a dismissed/expired record. The daemon owns Close signals."""
        item = self.get(ident)
        if item is None or item.state != STATE_CLOSED or item not in self.history:
            return False
        self.history.remove(item)
        self._by_id.pop(ident, None)
        return True

    # -- 策略：一次通知进来 --------------------------------------------
    def notify(self, app_name, replaces_id, app_icon, summary, body, actions,
               hints, expire_timeout, now=None):
        """契约 §6.2 的 Notify。返回 Decision（含应发的信号意图）。

        检查顺序（顺序本身是契约，见各处注释）：
          1. summary 为空 → 丢弃，id=0
          2. 应用被屏蔽 → 丢弃，id=0（不进历史）
          3. replaces_id 命中 → 原地更新（同 id，不新增）
          4. 去重：同 app+summary+body 在 dedup 窗口内 → 合并
          5. 限流：同 app 在 rate 窗口内已满 N 条 → 合并到最近一条
          6. 进入历史；按 DND / 全屏 / 锁屏 决定是否真的显示
          7. 屏幕已满 4 条 → 进队列
        """
        moment = time.time() if now is None else float(now)
        normalized = parse_hints(hints)
        urgency = normalized["urgency"]
        app = _clean_text(app_name) or "系统"
        title = _clean_text(summary)
        cleaned_body, _truncated = sanitize_markup(body, self.max_body_bytes)

        # 1) summary 必填（契约 §6.2：为空时整条被丢弃并返回 id=0）
        if not title:
            return Decision(id=0, reason=REASON_DROPPED)

        # 2) 屏蔽名单（notifications.blocked_apps）：完全屏蔽，不留痕
        if app in self.blocked_apps:
            return Decision(id=0, reason=REASON_DROPPED)

        actions = _normalize_actions(actions)
        timeout_ms = compute_timeout(expire_timeout, urgency,
                                     self.default_timeout_ms)

        # 3) replaces_id：命中则原地更新，**不新增 id、不重播入场**
        if replaces_id:
            existing = self.get(replaces_id)
            if existing is not None:
                return self._refresh(existing, app, title, cleaned_body,
                                     app_icon, urgency, normalized, actions,
                                     timeout_ms, moment, REASON_REPLACED)

        # 4) 去重：同 app + 同 summary + 同 body，窗口内合并
        duplicate = self._find_recent(title, cleaned_body, app, moment,
                                     self.dedup_window_s)
        if duplicate is not None:
            return self._refresh(duplicate, app, title, cleaned_body, app_icon,
                                 urgency, normalized, actions, timeout_ms,
                                 moment, REASON_MERGED)

        # 5) 限流：同 app 在窗口内的**不同**通知已达 N 条 → 合并到最近一条
        if self._app_rate_exceeded(app, moment):
            target = self._latest_for_app(app)
            if target is not None:
                return self._refresh(target, app, title, cleaned_body,
                                     app_icon, urgency, normalized, actions,
                                     timeout_ms, moment, REASON_RATE_LIMITED)

        # 6) 新通知：先进历史，再决定是否显示
        item = Notification(
            id=self._next_id, app_name=app, summary=title, body=cleaned_body,
            app_icon=_clean_text(app_icon), urgency=urgency,
            category=normalized["category"], actions=actions,
            timeout_ms=timeout_ms, created_at=moment, updated_at=moment,
            count=1, state=STATE_QUEUED, transient=normalized["transient"],
            resident=normalized["resident"])
        self._next_id += 1
        self._by_id[item.id] = item
        evicted = ()
        # 契约 §6.3：transient=true 时**不进历史**（只在屏幕上活一次）。
        if not item.transient:
            self.history.append(item)
            evicted = self._trim_history()

        blocked_reason = self._display_block_reason(urgency)
        if blocked_reason is not None:
            # 不显示但**入历史**（契约 §6.4）；critical 例外已在上面放行
            item.state = STATE_QUEUED
            return Decision(id=item.id, show=False, reason=blocked_reason,
                            evicted=evicted, notification=item)

        # 7) 屏幕已满 → 排队等空位
        if len(self.active) >= self.max_visible:
            self.queue.append(item.id)
            evicted = evicted + tuple(self._trim_queue())
            item.state = STATE_QUEUED
            return Decision(id=item.id, show=False, reason=REASON_QUEUED,
                            evicted=evicted, notification=item)

        self.active.append(item.id)
        item.state = STATE_ACTIVE
        return Decision(id=item.id, show=True, reason=REASON_NEW,
                        evicted=evicted, notification=item)

    # -- 策略：关闭 ----------------------------------------------------
    def close(self, ident, reason=_CLOSE_BY_CALL, now=None):
        """关闭一条通知。不存在时**静默成功**（契约 §6.1）。

        返回 CloseResult：closed 表示是否真的关掉了；promoted 是应该立刻
        顶上空位的 id 列表（D-Bus 层负责 present 它们）。
        """
        item = self.get(ident)
        if item is None:
            return CloseResult(closed=False, reason=None)
        moment = time.time() if now is None else float(now)
        if item.state == STATE_CLOSED:
            return CloseResult(closed=False, reason=None)

        if item.id in self.active:
            self.active.remove(item.id)
        if item.id in self.queue:
            self.queue.remove(item.id)
        item.state = STATE_CLOSED
        item.closed_reason = reason
        # Expiry closes the protocol ID, not the user's unread record.
        if reason in (_CLOSE_DISMISSED, _CLOSE_BY_CALL):
            item.unread = False
        if item.transient:
            self._by_id.pop(ident, None)

        promoted = self._promote(now=moment)
        return CloseResult(closed=True, reason=reason, promoted=promoted)

    def dismiss(self, ident, now=None):
        """用户点击关闭（reason=2）。"""
        return self.close(ident, _CLOSE_DISMISSED, now=now)

    def expire_due(self, now=None):
        """把已到期的通知关掉（reason=1）。返回 [(id, reason), …]。

        永不超时的通知（timeout_ms=0）与仍在队列里的通知不参与。
        """
        moment = time.time() if now is None else float(now)
        expired = []
        for ident in list(self.active):
            item = self._by_id.get(ident)
            if item is None or item.timeout_ms <= 0:
                continue
            deadline = item.expires_at()
            if deadline is not None and deadline <= moment:
                result = self.close(ident, _CLOSE_EXPIRED, now=moment)
                if result.closed:
                    expired.append((ident, _CLOSE_EXPIRED))
        return expired

    def expire_for_app(self, app_name, now=None, grace_s=APP_EXIT_GRACE_S):
        """应用退出后 60 s 清理其通知（契约 §6.4，防"幽灵通知"）。"""
        moment = time.time() if now is None else float(now)
        removed = []
        for item in list(self.history):
            if item.app_name != app_name:
                continue
            if item.state == STATE_CLOSED:
                continue
            if moment - item.updated_at >= grace_s:
                result = self.close(item.id, _CLOSE_EXPIRED, now=moment)
                if result.closed:
                    removed.append(item.id)
        return removed

    # -- 策略：状态 ----------------------------------------------------
    def set_dnd(self, enabled):
        self.dnd = bool(enabled)

    def is_dnd_active(self, now=None):
        return dnd_active(self.dnd, self.dnd_schedule, now)

    def set_fullscreen(self, fullscreen):
        self.fullscreen = bool(fullscreen)

    def set_locked(self, locked):
        self.locked = bool(locked)

    def set_blocked_apps(self, apps):
        self.blocked_apps = set(apps or ())

    def configure(self, **kwargs):
        """从 settings 热更新（只认已知键，未知忽略）。"""
        evicted = ()
        for key, value in kwargs.items():
            if key == "history_size":
                try:
                    self.history_size = max(
                        MIN_HISTORY_SIZE,
                        min(DEFAULT_HISTORY_SIZE, int(value)))
                except (TypeError, ValueError):
                    continue
                evicted = self._trim_history()
            elif key == "default_timeout_ms":
                try:
                    self.default_timeout_ms = max(1000, min(MAX_TIMEOUT_MS,
                                                            int(value)))
                except (TypeError, ValueError):
                    continue
            elif key == "dnd":
                self.dnd = bool(value)
            elif key == "dnd_schedule":
                self.dnd_schedule = tuple(value or ())
            elif key == "blocked_apps":
                self.blocked_apps = set(value or ())
            elif key == "max_visible":
                try:
                    self.max_visible = max(1, int(value))
                except (TypeError, ValueError):
                    continue

        return evicted

    # -- 内部 ----------------------------------------------------------
    def _display_block_reason(self, urgency):
        """返回阻止显示的字符串原因；None 表示可以显示。critical 有安全例外。"""
        if self.locked:
            # 契约 §6.4：锁屏后**连 critical 也不显示**（没人看得到，只泄露内容）
            return REASON_LOCKED
        if self.is_dnd_active() and urgency < URGENCY_CRITICAL:
            return REASON_DND
        if self.fullscreen and urgency < URGENCY_CRITICAL:
            return REASON_FULLSCREEN
        return None

    def _refresh(self, item, app, title, body, app_icon, urgency, normalized,
                 actions, timeout_ms, moment, reason):
        """原地更新一条已存在的通知（replaces_id / 去重 / 限流合并共用）。"""
        item.app_name = app
        item.summary = title
        item.body = body
        item.app_icon = _clean_text(app_icon) or item.app_icon
        item.urgency = urgency
        item.category = normalized["category"] or item.category
        item.actions = actions
        item.resident = normalized["resident"]
        item.unread = True
        if item in self.history:
            self.history.remove(item)
            self.history.append(item)
        item.timeout_ms = timeout_ms
        item.updated_at = moment
        item.count += 1
        item.closed_reason = None

        visible = item.id in self.active
        blocked = self._display_block_reason(urgency)

        if blocked is not None:
            # 更新了内容但不该弹：保持/移入队列，历史照旧更新
            if visible:
                self.active.remove(item.id)
                self.queue.append(item.id)
            item.state = STATE_QUEUED
            return Decision(id=item.id, show=False, reason=blocked,
                            notification=item)

        if visible:
            item.state = STATE_ACTIVE
            # 已在屏幕上：只更新内容，**不重播入场动画**（契约 §6.2）
            return Decision(id=item.id, show=False, update=True, reason=reason,
                            notification=item)

        # 不在屏幕上：重新显示（replaces 一个已关闭/排队中的 id）
        if item.id in self.queue:
            self.queue.remove(item.id)
        if len(self.active) < self.max_visible:
            self.active.append(item.id)
            item.state = STATE_ACTIVE
            return Decision(id=item.id, show=True, reason=reason,
                            notification=item)
        if item.id not in self.queue:
            self.queue.append(item.id)
        item.state = STATE_QUEUED
        return Decision(id=item.id, show=False, reason=REASON_QUEUED,
                        notification=item)

    def _find_recent(self, summary, body, app, moment, window_s):
        """同 app + 同 summary + 同 body，且在时间窗内的最近一条（未过期关闭）。"""
        if window_s <= 0:
            return None
        for item in reversed(self.history):
            if item.app_name != app or item.summary != summary:
                continue
            if item.body != body:
                continue
            if item.state == STATE_CLOSED:
                # 用户已经关掉的那条不再"复活"：重复通知算新的一条。
                return None
            if moment - item.updated_at > window_s:
                return None
            return item
        return None

    def _app_rate_exceeded(self, app, moment):
        """同 app 在 rate 窗口内产生的**不同**通知数是否已达上限。"""
        count = 0
        for item in self.history:
            if item.app_name != app:
                continue
            if moment - item.created_at > self.rate_window_s:
                continue
            count += 1
        return count >= self.rate_limit

    def _latest_for_app(self, app):
        for item in reversed(self.history):
            if item.app_name == app:
                return item
        return None

    def _promote(self, now=None):
        """从队列里顶上来，直到 active 满或队列空。返回被顶上的 id 列表。"""
        promoted = []
        while self.queue and len(self.active) < self.max_visible:
            ident = self.queue.pop(0)
            item = self._by_id.get(ident)
            if item is None or item.state == STATE_CLOSED:
                continue
            item.state = STATE_ACTIVE
            self.active.append(ident)
            promoted.append(ident)
        return promoted

    def _trim_history(self):
        """历史超限 → 淘汰**最旧**的。返回被淘汰的 (id, reason)（供发信号）。"""
        evicted = []
        while len(self.history) > self.history_size:
            oldest = self.history.pop(0)
            self._by_id.pop(oldest.id, None)
            if oldest.id in self.active:
                self.active.remove(oldest.id)
            if oldest.state != STATE_CLOSED:
                evicted.append((oldest.id, _CLOSE_REPLACED))
            if oldest.id in self.queue:
                self.queue.remove(oldest.id)
            oldest.state = STATE_CLOSED
        return tuple(evicted)

    def _trim_queue(self):
        """队列超限 → 淘汰**最旧**的（契约 §6.2 队列 50 条）。"""
        evicted = []
        while len(self.queue) > self.queue_limit:
            ident = self.queue.pop(0)
            item = self._by_id.get(ident)
            if item is None:
                continue
            item.state = STATE_CLOSED
            item.closed_reason = _CLOSE_REPLACED
            evicted.append((ident, _CLOSE_REPLACED))
        return tuple(evicted)

    # -- 序列化 --------------------------------------------------------
    def serialize(self):
        """历史 → JSONL 文本（每行一条，最旧在前）。"""
        lines = []
        for item in self.history:
            lines.append(json.dumps(item.to_dict(), ensure_ascii=False,
                                    separators=(",", ":")))
        return "\n".join(lines) + ("\n" if lines else "")

    def deserialize(self, text, now=None):
        """JSONL 文本 → 历史。**坏行跳过、坏文件当空历史**，绝不抛异常。

        恢复后的通知一律是 closed 状态（重启后不该再弹一遍），但历史内容
        完整保留（通知中心能看到）。id 计数继续往后排，避免与新通知撞号。
        """
        self.history = []
        self._by_id = {}
        self.active = []
        self.queue = []
        if not isinstance(text, str) or not text.strip():
            return 0
        restored = 0
        highest = 0
        for line in text.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                data = json.loads(line)
            except (ValueError, TypeError):
                continue                    # 坏行跳过（文件被截断/手改）
            item = Notification.from_dict(data)
            if item is None or not item.summary or item.transient:
                continue
            item.actions = ()
            item.state = STATE_CLOSED        # 重启后不再弹
            self.history.append(item)
            self._by_id[item.id] = item
            highest = max(highest, item.id)
            restored += 1
        # 按时间排序（文件可能被乱序追加），超限裁到 history_size
        self.history.sort(key=lambda n: (n.updated_at, n.id))
        self._next_id = max(self._next_id, highest + 1)
        self._trim_history()
        return restored

    def save(self, path=None):
        """原子写历史（0600）。返回 (ok, detail)。任何失败都不抛异常。"""
        target = path or default_history_path()
        if not target:
            return False, "no history path"
        try:
            directory = os.path.dirname(target)
            if directory:
                os.makedirs(directory, 0o700, exist_ok=True)
            payload = self.serialize()
            temporary = target + ".tmp.%d" % os.getpid()
            fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            try:
                os.write(fd, payload.encode("utf-8"))
                os.fsync(fd)
            finally:
                os.close(fd)
            os.replace(temporary, target)
            return True, "wrote %d entries to %s" % (len(self.history), target)
        except OSError as exc:
            return False, "cannot write %s: %s" % (target, exc)

    def load(self, path=None):
        """读历史。文件不存在/损坏 → 空历史且不崩。返回 (count, detail)。"""
        target = path or default_history_path()
        if not target:
            return 0, "no history path"
        try:
            with open(target, "r", encoding="utf-8", errors="replace") as handle:
                text = handle.read()
        except OSError as exc:
            return 0, "cannot read %s: %s" % (target, exc)
        except Exception as exc:                    # noqa: BLE001 - 防御
            return 0, "unexpected error reading %s: %s" % (target, exc)
        count = self.deserialize(text)
        return count, "restored %d entries from %s" % (count, target)


# ---------------------------------------------------------------------------
# 路径与工具
# ---------------------------------------------------------------------------
def state_dir():
    """契约 §1 的状态目录：$XDG_STATE_HOME/ming（回退 ~/.local/state/ming）。"""
    base = os.environ.get("XDG_STATE_HOME")
    if not base:
        base = os.path.join(os.path.expanduser("~"), ".local", "state")
    return os.path.join(base, "ming")


def default_history_path():
    """契约 §6.2 冻结的持久化路径：~/.local/state/ming/notifications.jsonl。"""
    return os.path.join(state_dir(), "notifications.jsonl")


def _clean_text(value, limit=4096):
    """去掉控制字符并截断（防有人往通知里塞终端转义序列）。"""
    if value is None:
        return ""
    if not isinstance(value, str):
        if isinstance(value, (bytes, bytearray)):
            value = value.decode("utf-8", "replace")
        else:
            value = str(value)
    cleaned = "".join(ch for ch in value if ch >= " " or ch in "\t\n")
    return cleaned[:limit].strip()


def _normalize_actions(actions):
    """actions 是交替的 (id, label) 字符串数组；取偶数项配对，丢掉残项。"""
    if not actions:
        return ()
    pairs = []
    # Bound both wire data retained and the number of actionable GTK controls.
    items = list(actions[:32])
    for index in range(0, len(items) - 1, 2):
        key = _clean_text(items[index], 256)
        label = _clean_text(items[index + 1], 256)
        if key:
            pairs.append((key, label))
    return tuple(pairs)


def action_pairs(actions):
    """把 ("default","打开","reply","回复") 解析成 [("default","打开"), …]。

    供 D-Bus 层渲染按钮：契约 §6.2 最多 2 个按钮，`default` 动作点本体触发。
    """
    return list(_normalize_actions(actions))
