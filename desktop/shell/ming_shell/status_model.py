# 职责：顶栏右侧状态区与关机菜单的**全部判断逻辑**（纯函数，零 gi / 零 GTK /
#       零 D-Bus / 零文件系统）。输入是"采集层拿到的原始事实"（网络种类与信号
#       强度、音量数值与静音位、电池容量与充电状态、Session1 是否可达），输出是
#       **该显示的图标语义 + 文案 + 颜色令牌名 + 是否置灰 + 置灰原因**。
# 契约：docs/design/ming-desktop-dbus-api.md
#         §0.5 授权模型（token；Logout/Reboot/Shutdown 必须由确认对话框发起）
#         §2.1-§2.5 Session1 的五个动作（Lock/Logout/Reboot/Shutdown/Suspend）
#         §7.2 login1 的 CanSuspend/CanHibernate 只用于"按钮是否可用"
#       docs/design/ming-desktop-config-schema.md
#         §1.9 power.battery_low_pct（15）/ power.battery_critical_pct（5）
#         §2.2 topbar.show_battery / show_network / show_volume / right_items
#       docs/design/ming-desktop-ewmh-matrix.md（§1 边界：shell 不写 root 的 _NET_*）
# 状态：M3 第 3 步（顶栏状态区 + 关机菜单）。采集在 status_collect.py，
#       渲染在 panel.py。
# 负责人：ming-shell（桌面外壳）
#
# --- 为什么"采集 / 判断 / 渲染"必须三层分开 ---
#
# 本机（macOS）没有 /sys、没有 pactl、没有 NetworkManager、没有电池，**也没有
# 真 X**。三层分开后：
#   · status_model 在本机就能被 100% 覆盖（纯函数，喂字符串/整数即可）
#   · status_collect 的失败路径在本机就是**默认路径**（读不到就降级成"未知"），
#     正好是要测的那条
#   · panel 只做"把 view 贴到控件上"，用假 gi 就能验接线
# 否则一个"读不到 /sys 就抛异常"的采集函数会把整个顶栏带崩 —— 顶栏崩了，
# 用户连时钟都看不见。
#
# --- 颜色为什么只能是令牌名 ---
#
# 契约 §5 要求零字面色值。本模块**只产出令牌名**（如 "color-warning"），
# 具体 CSS 表达式由 tokens.Tokens.color() 拼（>=4.16 走 var(--ming-*)，
# 4.14 走 @--ming-color-*）。这样"改主题"只需要改令牌，不需要改本文件。
#
# --- 为什么"置灰必须带原因" ---
#
# 任务书的硬要求：Session1 不可达时菜单项置灰**并显示原因**，"不能点了没反应"。
# 所以 MenuItem.reason 与 enabled 是**同一个返回值**的两个字段 —— 没有"置灰但
# 说不出为什么"的代码路径（见 menu_view 的每一个 return 分支）。

# ---------------------------------------------------------------------------
# 常量（网络/音量/电池的枚举与颜色令牌名）
# ---------------------------------------------------------------------------
NETWORK_WIRED = "wired"
NETWORK_WIRELESS = "wireless"
NETWORK_DISCONNECTED = "disconnected"
NETWORK_UNKNOWN = "unknown"
NETWORK_KINDS = (NETWORK_WIRED, NETWORK_WIRELESS, NETWORK_DISCONNECTED,
                 NETWORK_UNKNOWN)

BATTERY_CHARGING = "charging"
BATTERY_DISCHARGING = "discharging"
BATTERY_FULL = "full"
BATTERY_UNKNOWN = "unknown"

# 颜色令牌名（**不是**色值）。契约 §5.2 冻结的名字，见
# desktop/lib/ming_tokens/tokens.py 的 COLOR_LIGHT / COLOR_DARK。
COLOR_NORMAL = "color-text"
COLOR_MUTED = "color-text-muted"
COLOR_WARNING = "color-warning"
COLOR_DANGER = "color-danger"
COLOR_SUCCESS = "color-success"

# 契约 §1.9 的默认阈值（%）。调用方应当传 settings 里的真值；这里是缺省。
DEFAULT_BATTERY_LOW_PCT = 15
DEFAULT_BATTERY_CRITICAL_PCT = 5

# 音量分档边界（含下界，不含上界）。
VOLUME_LOW_MAX = 34
VOLUME_MEDIUM_MAX = 67

# 网络信号分档边界（含下界，不含上界）。None = 强度未知。
SIGNAL_EXCELLENT_MIN = 75
SIGNAL_GOOD_MIN = 50
SIGNAL_OK_MIN = 25
SIGNAL_WEAK_MIN = 1


# ---------------------------------------------------------------------------
# 一个槽位的呈现结果
# ---------------------------------------------------------------------------
class StatusView:
    """状态区一个槽位的呈现结果（**只描述"该显示什么"，不含任何 GTK 对象**）。

    icon 是**图标语义**（"net-wired"、"vol-muted"、"battery-low"…），不是
    GTK 图标名 —— 语义到图标名的映射放在 panel.py 的表里。这样换图标主题
    不用改本模块，也便于在 macOS 上断言"断网时语义是 net-offline"。

    visible=False 表示"该槽位不显示"（例如台式机没有电池）。
    detail 是给排障看的原始原因（"读 /sys/class/power_supply 失败：…"），
    进 tooltip 的后半段与日志，**不进主文案**（小白不看术语）。
    """

    __slots__ = ("slot", "icon", "text", "tooltip", "color_token", "visible",
                 "detail")

    def __init__(self, slot, icon="", text="", tooltip="", color_token=COLOR_NORMAL,
                 visible=True, detail=""):
        self.slot = str(slot)
        self.icon = str(icon or "")
        self.text = str(text or "")
        self.tooltip = str(tooltip or "")
        self.color_token = str(color_token or COLOR_NORMAL)
        self.visible = bool(visible)
        self.detail = str(detail or "")

    def signature(self):
        """用于"状态没变就不刷新"的比较键（不可变元组）。"""
        return (self.slot, self.icon, self.text, self.tooltip,
                self.color_token, self.visible, self.detail)

    def __eq__(self, other):
        if not isinstance(other, StatusView):
            return NotImplemented
        return self.signature() == other.signature()

    def __ne__(self, other):
        result = self.__eq__(other)
        if result is NotImplemented:
            return result
        return not result

    def __hash__(self):
        return hash(self.signature())

    def __repr__(self):
        return ("StatusView(slot=%r, icon=%r, text=%r, color=%r, visible=%r)"
                % (self.slot, self.icon, self.text, self.color_token,
                   self.visible))


# ---------------------------------------------------------------------------
# 网络
# ---------------------------------------------------------------------------
def signal_bucket(strength):
    """信号强度（0-100）→ 档位语义（"excellent"/"good"/"ok"/"weak"/"none"）。

    None（未知）→ None：**不要**把"读不到"当成"信号 0"，否则无线网卡驱动
    不报强度时界面会一直显示"无信号"，用户会以为网卡坏了。
    """
    if strength is None:
        return None
    try:
        value = int(strength)
    except (TypeError, ValueError):
        return None
    if value <= 0:
        return "none"
    if value < SIGNAL_OK_MIN:
        return "weak"
    if value < SIGNAL_GOOD_MIN:
        return "ok"
    if value < SIGNAL_EXCELLENT_MIN:
        return "good"
    return "excellent"


def network_view(raw):
    """网络槽位：有线 / 无线（含信号强度）/ 断开 / 未知。

    raw 的字段（采集层产出，全部可缺）：
      kind     "wired" | "wireless" | "disconnected" | "unknown"
      strength 0-100 或 None（无线才有意义）
      iface    接口名（有线/无线都可能有，用于 tooltip）
      reason   采集失败原因（只有 kind=unknown 时用）
    """
    raw = raw if isinstance(raw, dict) else {}
    kind = raw.get("kind") or NETWORK_UNKNOWN
    iface = raw.get("iface") or ""
    strength = raw.get("strength")
    reason = raw.get("reason") or ""

    if kind == NETWORK_WIRED:
        return StatusView(
            "network", icon="net-wired", text="有线",
            tooltip="有线网络%s" % ("（%s）" % iface if iface else ""),
            color_token=COLOR_NORMAL)
    if kind == NETWORK_WIRELESS:
        bucket = signal_bucket(strength)
        icon = ("net-wireless-%s" % bucket) if bucket else "net-wireless-unknown"
        if strength is None:
            tip = "Wi-Fi%s（信号强度未知）" % ("（%s）" % iface if iface else "")
        else:
            tip = "Wi-Fi%s 信号 %d%%" % (
                "（%s）" % iface if iface else "", max(0, min(100, int(strength))))
        return StatusView("network", icon=icon, text="Wi-Fi", tooltip=tip,
                          color_token=COLOR_NORMAL)
    if kind == NETWORK_DISCONNECTED:
        return StatusView(
            "network", icon="net-offline", text="未连接",
            tooltip="网络已断开（没有已连接的网络设备）",
            color_token=COLOR_MUTED)
    # 未知（含 kind 是没见过的字符串）：**降级显示未知，不猜有线也不猜断开**
    return StatusView(
        "network", icon="net-unknown", text="未知",
        tooltip="无法读取网络状态%s" % ("：%s" % reason if reason else ""),
        color_token=COLOR_MUTED, detail=reason)


# ---------------------------------------------------------------------------
# 音量
# ---------------------------------------------------------------------------
def volume_view(raw):
    """音量槽位：数值 + 静音（斜杠）+ 未知。

    raw 的字段：available(bool) / level(0-100+) / muted(bool) / reason(str)
    · level 超界（>100）→ 文案按 100% 显示但 over_range=True（tooltip 提示真实值）
    · 静音或 level<=0 → 文案"已静音"/"静音"，并**显示斜杠**（icon=vol-muted）
    """
    raw = raw if isinstance(raw, dict) else {}
    available = bool(raw.get("available", False))
    reason = raw.get("reason") or ""
    if not available:
        return StatusView(
            "volume", icon="vol-unknown", text="未知",
            tooltip="无法读取音量%s" % ("：%s" % reason if reason else ""),
            color_token=COLOR_MUTED, detail=reason)

    muted = bool(raw.get("muted", False))
    level = raw.get("level")
    if level is None:
        return StatusView("volume", icon="vol-unknown", text="未知",
                          tooltip="音量数值读取失败", color_token=COLOR_MUTED)
    try:
        value = int(level)
    except (TypeError, ValueError):
        return StatusView("volume", icon="vol-unknown", text="未知",
                          tooltip="音量数值不是整数：%r" % (level,),
                          color_token=COLOR_MUTED)

    over_range = value > 100
    shown = max(0, min(100, value))
    if muted:
        return StatusView(
            "volume", icon="vol-muted", text="静音",
            tooltip="已静音（静音前音量 %d%%）" % shown,
            color_token=COLOR_MUTED)
    if shown <= 0:
        return StatusView("volume", icon="vol-muted", text="静音",
                          tooltip="音量 0%", color_token=COLOR_MUTED)
    if shown < VOLUME_LOW_MAX:
        icon = "vol-low"
    elif shown < VOLUME_MEDIUM_MAX:
        icon = "vol-medium"
    else:
        icon = "vol-high"
    tip = "音量 %d%%" % shown
    if over_range:
        tip = "音量 %d%%（超出范围，按 100%% 显示）" % value
    return StatusView("volume", icon=icon, text="%d%%" % shown, tooltip=tip,
                      color_token=COLOR_NORMAL)


# ---------------------------------------------------------------------------
# 电池
# ---------------------------------------------------------------------------
def battery_view(raw, show=True, low_pct=DEFAULT_BATTERY_LOW_PCT,
                 critical_pct=DEFAULT_BATTERY_CRITICAL_PCT):
    """电池槽位：有电池才显示；台式机（无电池）隐藏。

    契约 §2.2 topbar.show_battery：`true` 时"无电池自动隐藏"。
    · 无电池 → visible=False（**不占位**，不是显示一个空图标）
    · 有电池但读不出容量 → visible=True + "未知"（用户至少知道有电池）
    · <= critical_pct → 颜色令牌 color-danger（§1.9 极低电量阈值）
    · <= low_pct      → 颜色令牌 color-warning（§1.9 低电量警告阈值）
    · 充电中/满        → color-success
    """
    raw = raw if isinstance(raw, dict) else {}
    if not show:
        return StatusView("battery", icon="", text="", tooltip="电池指示已关闭",
                          color_token=COLOR_MUTED, visible=False,
                          detail="topbar.show_battery=false")
    present = bool(raw.get("present", False))
    if not present:
        return StatusView("battery", icon="", text="", tooltip="这台电脑没有电池",
                          color_token=COLOR_MUTED, visible=False,
                          detail=raw.get("reason") or "no battery")

    percent = raw.get("percent")
    state = raw.get("state") or BATTERY_UNKNOWN
    if percent is None:
        return StatusView("battery", icon="battery-unknown", text="未知",
                          tooltip="无法读取电池电量",
                          color_token=COLOR_MUTED,
                          detail=raw.get("reason") or "")
    try:
        value = int(percent)
    except (TypeError, ValueError):
        return StatusView("battery", icon="battery-unknown", text="未知",
                          tooltip="电池容量不是整数：%r" % (percent,),
                          color_token=COLOR_MUTED)
    shown = max(0, min(100, value))

    if state == BATTERY_CHARGING:
        return StatusView(
            "battery", icon="battery-charging", text="%d%%" % shown,
            tooltip="正在充电（%d%%）" % shown, color_token=COLOR_SUCCESS)
    if shown <= int(critical_pct):
        return StatusView(
            "battery", icon="battery-critical", text="%d%%" % shown,
            tooltip="电量极低（%d%%），请立即接通电源" % shown,
            color_token=COLOR_DANGER)
    if shown <= int(low_pct):
        return StatusView(
            "battery", icon="battery-low", text="%d%%" % shown,
            tooltip="电量偏低（%d%%），请接通电源" % shown,
            color_token=COLOR_WARNING)
    if state == BATTERY_FULL or shown >= 100:
        return StatusView("battery", icon="battery-full", text="%d%%" % shown,
                          tooltip="电池已充满", color_token=COLOR_SUCCESS)
    return StatusView("battery", icon="battery-normal", text="%d%%" % shown,
                      tooltip="电池 %d%%" % shown, color_token=COLOR_NORMAL)


# ---------------------------------------------------------------------------
# 关机菜单
# ---------------------------------------------------------------------------
# 契约 §2 只有这五个会话终止动作；`Hibernate` **不在** §2 里（§2.5 是
# Suspend），所以"休眠"必须置灰并说明原因 —— 不允许偷偷调 login1 绕过
# Session1（契约 §2 第 246 行："本接口是唯一允许发起会话终止动作的入口；
# 任何组件不得直接调 systemctl/loginctl 做这些事"）。
# 顺序按用户直觉：关机 / 重启 / 挂起 / 休眠 / 注销 / 锁屏。
MENU_ACTIONS = (
    # (key, label, Session1 方法名, 是否破坏性)
    ("shutdown", "关机", "Shutdown", True),
    ("reboot", "重启", "Reboot", True),
    ("suspend", "挂起", "Suspend", False),
    ("hibernate", "休眠", "Hibernate", False),
    ("logout", "注销", "Logout", True),
    ("lock", "锁屏", "Lock", False),
)

# 契约 §0.5：这三个必须由 ming-shell 的确认对话框发起并带 token。
TOKEN_REQUIRED_METHODS = frozenset({"Logout", "Reboot", "Shutdown"})

# 契约 §2 冻结的方法集（§2.1-§2.5）。Hibernate 故意不在其中。
CONTRACT_SESSION_METHODS = ("Lock", "Logout", "Reboot", "Shutdown", "Suspend")

# 需要电池才谈得上"为了省电而挂起/休眠"的两个动作。
BATTERY_SENSITIVE_ACTIONS = frozenset({"suspend", "hibernate"})

UNREACHABLE_REASON = "会话服务暂时不可用，无法执行"


class MenuItem:
    """关机菜单的一项。enabled=False 时 reason **必须**非空（置灰要能说出原因）。"""

    __slots__ = ("key", "label", "method", "enabled", "reason", "destructive",
                 "needs_confirm")

    def __init__(self, key, label, method, enabled=True, reason="",
                 destructive=False, needs_confirm=False):
        self.key = str(key)
        self.label = str(label)
        self.method = str(method)
        self.enabled = bool(enabled)
        self.reason = str(reason or "")
        self.destructive = bool(destructive)
        self.needs_confirm = bool(needs_confirm)

    def signature(self):
        return (self.key, self.label, self.method, self.enabled, self.reason,
                self.destructive, self.needs_confirm)

    def __eq__(self, other):
        if not isinstance(other, MenuItem):
            return NotImplemented
        return self.signature() == other.signature()

    def __hash__(self):
        return hash(self.signature())

    def __repr__(self):
        return ("MenuItem(%r, enabled=%r, reason=%r)"
                % (self.key, self.enabled, self.reason))


def session_reachable(raw):
    """Session1 是否可达（采集层的探测结果）。缺字段 = 不可达（fail-closed）。"""
    raw = raw if isinstance(raw, dict) else {}
    return bool(raw.get("reachable", False))


def session_methods(raw):
    """Session1 声明的方法集。缺字段 → 契约 §2 的五个（**不含 Hibernate**）。"""
    raw = raw if isinstance(raw, dict) else {}
    methods = raw.get("methods")
    if not methods:
        return frozenset(CONTRACT_SESSION_METHODS)
    return frozenset(str(name) for name in methods)


def menu_view(session_raw, battery_raw=None,
              low_pct=DEFAULT_BATTERY_LOW_PCT,
              critical_pct=DEFAULT_BATTERY_CRITICAL_PCT, power_raw=None):
    """关机菜单六项的启用/置灰判定。返回 list[MenuItem]（顺序 = MENU_ACTIONS）。

    置灰规则（每条都有契约或配置出处，不凭感觉）：
      ① Session1 不可达（§2 的提供者没起来 / 没有会话总线）
         → **全部**置灰，原因 = 采集层给的 reason（默认"会话服务暂时不可用"）。
         这一条必须在最前面：连不上服务时，"低电量"之类的细枝末节没有意义。
      ② 该方法不在 Session1 声明的方法集里（当前构建的 Hibernate 就是这种情况：
         契约 §2 没有它）→ 置灰并说明"会话服务没有这个动作"。
      ③ 电池相关的动作：
         · 休眠：**没有电池**（台式机）→ 置灰（省电语义不成立）；
                 电量 <= power.battery_low_pct（§1.9 默认 15）→ 置灰（写盘途中
                 掉电会丢数据，必须先接通电源）。
         · 挂起：电量 <= power.battery_critical_pct（§1.9 默认 5）→ 置灰
                 （§1.9 把该阈值定义为"极低电量强制挂起阈值"，此时系统会自己
                 挂起，菜单里再点一次只会和系统动作打架）。
         注意：契约 §2.5 的 Suspend 前置条件里**没有**电量要求（它只要求
         login1.CanSuspend() 不为 "no"）；这里的电量闸门是 **SHELL 侧 UI 保护**，
         出处是 config-schema §1.9 的两个阈值，不是契约 §2.5 的前置条件。
      ④ 硬件能力（契约 §7.2 第 807 行：`CanSuspend()/CanHibernate()` 返回
         `"yes"/"no"/"challenge"/"na"`，"决定 UI 上按钮是否可用"；§2.5 第 308 行
         也写着挂起前"必须检查 login1.CanSuspend()"）：
         返回 `"no"` → 置灰（"这台电脑不支持挂起/休眠"）。
         `"challenge"`（需要认证）/ `"na"` / 查询失败（None）→ **不置灰**：
         challenge 由服务端走 polkit 认证，na 的语义各家不同，查询失败更不该
         把功能藏起来 —— 让用户点一下拿到服务端的明确错误，比"灰着但不说清楚"好。
      ⑤ 其余 → 启用。
    """
    reachable = session_reachable(session_raw)
    session_raw = session_raw if isinstance(session_raw, dict) else {}
    unreachable_reason = session_raw.get("reason") or UNREACHABLE_REASON
    methods = session_methods(session_raw)
    battery_raw = battery_raw if isinstance(battery_raw, dict) else {}
    battery_present = bool(battery_raw.get("present", False))
    battery_percent = battery_raw.get("percent")
    power_raw = power_raw if isinstance(power_raw, dict) else {}
    can_suspend = power_raw.get("can_suspend")
    can_hibernate = power_raw.get("can_hibernate")

    items = []
    for key, label, method, destructive in MENU_ACTIONS:
        enabled, reason = True, ""
        if not reachable:
            enabled, reason = False, unreachable_reason
        elif method not in methods:
            enabled, reason = False, "当前系统不支持「%s」" % label
        elif key == "hibernate":
            if can_hibernate == "no":
                enabled, reason = False, "这台电脑不支持休眠"
            elif not battery_present:
                enabled, reason = False, "这台电脑没有电池，不需要休眠"
            elif battery_percent is not None and int(battery_percent) <= int(low_pct):
                enabled, reason = False, "电量过低，请先接通电源"
        elif key == "suspend":
            if can_suspend == "no":
                enabled, reason = False, "这台电脑不支持挂起"
            elif (battery_present and battery_percent is not None
                    and int(battery_percent) <= int(critical_pct)):
                enabled, reason = False, "电量极低，请先接通电源"
        items.append(MenuItem(
            key=key, label=label, method=method, enabled=enabled, reason=reason,
            destructive=destructive,
            needs_confirm=method in TOKEN_REQUIRED_METHODS))
    return items


def menu_item(items, key):
    """按 key 取菜单项（找不到返回 None）。"""
    for item in items or ():
        if item.key == key:
            return item
    return None


def menu_signature(items):
    """菜单整体签名（用于"状态没变就不重建菜单"）。"""
    return tuple(item.signature() for item in items or ())


# ---------------------------------------------------------------------------
# 快照与"只在变化时刷新"
# ---------------------------------------------------------------------------
class StatusSnapshot:
    """一次采集产出的四个槽位（网络 / 音量 / 电池 / 关机菜单）。"""

    __slots__ = ("network", "volume", "battery", "menu")

    def __init__(self, network=None, volume=None, battery=None, menu=None):
        self.network = network
        self.volume = volume
        self.battery = battery
        self.menu = tuple(menu or ())

    def signature(self):
        return (
            self.network.signature() if self.network else None,
            self.volume.signature() if self.volume else None,
            self.battery.signature() if self.battery else None,
            menu_signature(self.menu),
        )

    def __eq__(self, other):
        if not isinstance(other, StatusSnapshot):
            return NotImplemented
        return self.signature() == other.signature()

    def __hash__(self):
        return hash(self.signature())

    def __repr__(self):
        return "StatusSnapshot(%r, %r, %r, %d items)" % (
            self.network, self.volume, self.battery, len(self.menu))


def changed_slots(prev, current):
    """返回**真正变化**的槽位名列表（"状态没变就不刷新/不发信号"的判定）。

    prev 为 None（首次）→ 全部算变化，且顺序固定，便于测试断言。
    """
    order = ("network", "volume", "battery", "menu")
    if prev is None:
        return list(order)
    changed = []
    for slot in order:
        if slot == "menu":
            if menu_signature(getattr(prev, "menu", ())) != menu_signature(
                    getattr(current, "menu", ())):
                changed.append(slot)
            continue
        if getattr(prev, slot, None) != getattr(current, slot, None):
            changed.append(slot)
    return changed


def is_changed(prev, current):
    """便捷判定：有任何槽位变化 → True。"""
    return bool(changed_slots(prev, current))


def build_snapshot(network_raw, volume_raw, battery_raw, session_raw,
                   show_battery=True, low_pct=DEFAULT_BATTERY_LOW_PCT,
                   critical_pct=DEFAULT_BATTERY_CRITICAL_PCT, power_raw=None):
    """把原始输入装配成 StatusSnapshot（采集层与渲染层之间的唯一接口）。"""
    return StatusSnapshot(
        network=network_view(network_raw),
        volume=volume_view(volume_raw),
        battery=battery_view(battery_raw, show=show_battery,
                             low_pct=low_pct, critical_pct=critical_pct),
        menu=menu_view(session_raw, battery_raw, low_pct=low_pct,
                       critical_pct=critical_pct, power_raw=power_raw),
    )
