#!/usr/bin/env python3
# 职责：`ming-powerd` 的**纯逻辑**（零 I/O、零 subprocess、零 systemd 依赖）。
#       电池读数归一化、阈值判定、跨阈值警告去重、合盖策略 → logind.conf 片段。
# 契约：docs/design/ming-desktop-config-schema.md
#         §1.11 power.battery_low_pct / power.battery_critical_pct
#         §1.11 power.lid_action
#       docs/design/ming-desktop-dbus-api.md:818（HandlePowerKey=ignore 的背景）
# 状态：M6 前置（session 点名要 ming-powerd，此前从未存在）
# 负责人：ming-powerd（电源守护）
#
# 为什么这份逻辑要单独成文件：
#   电量耗尽断电是**用户丢工作**的事故，而它的判定（阈值钳制、多电池聚合、
#   跨阈值只警告一次、插电后不警告）全是纯算术，可以在任何平台穷举。
#   主程序 ming_powerd.py 只负责"何时读、读到之后做什么"。
#
# Python 3.6 兼容（阿里云验证机是 3.6）：
#   不用 `from __future__ import annotations`、不用 `subprocess.run(capture_output=)`。

import os

#: sysfs 里电源设备的根（测试时换成临时目录）
SYS_CLASS_POWER_SUPPLY = "/sys/class/power_supply"

#: 契约 §1.11 的默认值与范围
DEFAULT_LOW_PCT = 15
DEFAULT_CRITICAL_PCT = 5
LOW_RANGE = (5, 50)
CRITICAL_RANGE = (1, 20)

#: 契约 §1.11 的合盖动作四值
LID_ACTIONS = ("nothing", "suspend", "hibernate", "shutdown")
DEFAULT_LID_ACTION = "suspend"

#: 电量档位
LEVEL_UNKNOWN = None
LEVEL_NORMAL = "normal"
LEVEL_LOW = "low"
LEVEL_CRITICAL = "critical"

#: battery 的 status 归一化后的取值
STATUS_CHARGING = "charging"
STATUS_DISCHARGING = "discharging"
STATUS_FULL = "full"
STATUS_UNKNOWN = "unknown"

#: logind 的合盖动作映射（契约的四值 → logind 的关键字）
_LID_TO_LOGIND = {
    "nothing": "ignore",      # 合盖什么都不做（外接显示器场景）
    "suspend": "suspend",
    "hibernate": "hibernate",
    "shutdown": "poweroff",
}


def _warn(warn, message):
    """统一的 warning 出口：调用方传 warn 回调就调，不传就吞掉。

    纯逻辑层不直接写 stderr —— 否则单测输出会被噪音污染，
    也让人分不清"逻辑判定"和"进程诊断"。
    """
    if warn is not None:
        warn(message)


# ---------------------------------------------------------------------------
# 电池读数
# ---------------------------------------------------------------------------


class DirFS(object):
    """最小文件系统抽象，只为让 `read_battery` 能在临时目录上跑。

    与 `desktop/shell/ming_shell/status_collect.py` 的 `RealFS` 同构
    （那边测顶栏、这边测电源守护，两处的 sysfs 语义必须一致）。
    """

    def listdir(self, path):
        return os.listdir(path)

    def read_text(self, path):
        with open(path, "r", encoding="utf-8", errors="replace") as stream:
            return stream.read()


def parse_battery_status(text):
    """`status` 文件 → 归一化状态。认不出的值返回 `unknown`（不抛）。"""
    value = (text or "").strip().lower()
    if value in ("charging",):
        return STATUS_CHARGING
    if value in ("discharging", "not charging"):
        return STATUS_DISCHARGING
    if value == "full":
        return STATUS_FULL
    return STATUS_UNKNOWN


def read_battery(fs=None, root=SYS_CLASS_POWER_SUPPLY):
    """读全部电池 → 归一化结果。

    返回：
      {
        "present": bool,          # 有没有电池（台式机 False）
        "capacity": int | None,   # 聚合后的电量百分比（见 aggregate_capacity）
        "status": str | None,     # 聚合后的状态
        "batteries": [ {...}, ... ],   # 每块电池的原始读数
        "reason": str,            # 读不到时的说明（present=False 时也有意义）
      }

    **无电池不算错误** —— 台式机没有 /sys/class/power_supply/BAT*，
    守护进程必须照常运行（只是不做电量判定）。
    """
    fs = fs or DirFS()
    try:
        entries = fs.listdir(root)
    except OSError as exc:
        return {"present": False, "capacity": None, "status": None,
                "batteries": [], "reason": "读 %s 失败：%s" % (root, exc)}

    batteries = []
    reason = ""
    for name in sorted(entries):
        base = os.path.join(root, name)
        try:
            kind = fs.read_text(os.path.join(base, "type")).strip().lower()
        except OSError:
            continue
        if kind != "battery":
            continue

        capacity = None
        try:
            capacity = int(fs.read_text(os.path.join(base, "capacity")).strip())
        except (OSError, ValueError) as exc:
            reason = "读 %s/capacity 失败：%s" % (base, exc)

        status = STATUS_UNKNOWN
        try:
            status = parse_battery_status(
                fs.read_text(os.path.join(base, "status")))
        except OSError:
            status = STATUS_UNKNOWN

        batteries.append({"name": name, "capacity": capacity,
                          "status": status})

    if not batteries:
        return {"present": False, "capacity": None, "status": None,
                "batteries": [],
                "reason": reason or "没有电池（%s 里没有 type=Battery）" % root}

    return {"present": True,
            "capacity": aggregate_capacity(batteries),
            "status": aggregate_status(batteries),
            "batteries": batteries,
            "reason": reason}


def aggregate_capacity(batteries):
    """多电池 → 一个"还剩多少"的数字。

    **这里刻意不用平均，也不用"第一块"，而是取「放电中电池里最低的那块」。**
    任务书建议平均，顶栏那份实现取"第一块（主电池）"—— 两者对**显示**都合理，
    但这是**安全告警**，误判方向必须偏保守：

      · 平均会**高估**剩余电量。两块电池一块 5% 一块 95% 平均 50%，
        听起来很安全，实际上 5% 那块随时可能让机器掉电（顺序放电的机型）。
      · "第一块"取决于 sysfs 枚举顺序，换个内核版本可能换一块，行为不可复现。
      · 只算**放电中**的电池：插着电时 `status=Charging/Full` 的电池不参与，
        避免"正在充电但另一块在放电"被平均成中间值。
      · 若没有任何电池在放电（都满/都在充），退回"全部里最低的那块" ——
        此时本来就不该报警，取哪个值都不影响结论，但保持单调可解释。

    代价：**可能提前报警**（把 95% 那块当不存在）。这是可接受的——
    早一点提示"快没电了"只是打扰一次，晚报的代价是用户丢工作。
    """
    if not batteries:
        return None

    caps = [b["capacity"] for b in batteries if b.get("capacity") is not None]
    if not caps:
        return None

    discharging = [b["capacity"] for b in batteries
                   if b.get("capacity") is not None
                   and b.get("status") == STATUS_DISCHARGING]
    if discharging:
        return min(discharging)
    return min(caps)


def aggregate_status(batteries):
    """多电池 → 一个状态。任一在放电就算放电（保守）。"""
    if not batteries:
        return None
    statuses = [b.get("status") for b in batteries]
    if STATUS_DISCHARGING in statuses:
        return STATUS_DISCHARGING
    if STATUS_CHARGING in statuses:
        return STATUS_CHARGING
    if STATUS_FULL in statuses:
        return STATUS_FULL
    return STATUS_UNKNOWN


# ---------------------------------------------------------------------------
# 阈值
# ---------------------------------------------------------------------------


def _clamp(value, low, high):
    return max(low, min(high, value))


def _as_int(raw, fallback):
    """把 settings 里的值当整数读。读不出就用 fallback（**不抛**）。"""
    if raw is None:
        return fallback
    if isinstance(raw, bool):       # bool 是 int 的子类，得先挡掉
        return fallback
    try:
        return int(raw)
    except (TypeError, ValueError):
        return fallback


def thresholds(settings, warn=None):
    """从 settings 读 (low_pct, critical_pct)，带钳制与交叉校验。

    规则（契约 §1.11 + "错了会怎样"）：
      1. 各自钳制到契约范围：low 5–50、critical 1–20。
      2. **critical 必须严格小于 low**；否则两个值都回退契约默认（15/5）并 warning。
         只调其中一个会让用户看到"15 和 20"这种自相矛盾的设置，
         而 silent 保留会让 critical 永远追不上 low → 永远不触发强制挂起。
      3. 读不出/类型错 → 用该键的契约默认值（不是整体回退）。
    """
    section = settings.get("power") if isinstance(settings, dict) else None
    if not isinstance(section, dict):
        section = {}

    low = _as_int(section.get("battery_low_pct"), DEFAULT_LOW_PCT)
    critical = _as_int(section.get("battery_critical_pct"), DEFAULT_CRITICAL_PCT)

    low = _clamp(low, LOW_RANGE[0], LOW_RANGE[1])
    critical = _clamp(critical, CRITICAL_RANGE[0], CRITICAL_RANGE[1])

    if critical >= low:
        _warn(warn,
              "power.battery_critical_pct(%d) >= battery_low_pct(%d)；"
              "两者都回退契约默认 %d/%d"
              % (critical, low, DEFAULT_LOW_PCT, DEFAULT_CRITICAL_PCT))
        return DEFAULT_LOW_PCT, DEFAULT_CRITICAL_PCT
    return low, critical


# ---------------------------------------------------------------------------
# 电量档位与警告去重
# ---------------------------------------------------------------------------


def battery_level(settings, capacity, status, warn=None):
    """→ `normal` / `low` / `critical` / `None`（判不出）。

    **充电中/满电不报低电量**：插着电时哪怕显示 8%，也不该弹"电量不足"。
    这是契约范围之外但必须做的事 —— 否则用户在充电时会收到假警报。

    `capacity` 为 None（读不到）→ 返回 None，不猜。
    """
    if capacity is None:
        return LEVEL_UNKNOWN
    if status in (STATUS_CHARGING, STATUS_FULL):
        return LEVEL_NORMAL

    low, critical = thresholds(settings, warn=warn)
    if not isinstance(capacity, int) or isinstance(capacity, bool):
        return LEVEL_UNKNOWN
    if capacity < 0 or capacity > 100:
        # 超出物理范围 → 数据不可信，不据此报警（宁可漏报也不误报挂起）
        _warn(warn, "capacity=%r 超出 0–100，忽略本次判定" % (capacity,))
        return LEVEL_UNKNOWN

    if capacity <= critical:
        return LEVEL_CRITICAL
    if capacity <= low:
        return LEVEL_LOW
    return LEVEL_NORMAL


#: 档位的高低序（用于"跨阈值"判断）
_LEVEL_ORDER = {
    LEVEL_NORMAL: 0,
    LEVEL_LOW: 1,
    LEVEL_CRITICAL: 2,
}


def should_warn(prev_level, level):
    """是否该在这一次读数时发警告。

    **只在"朝更危险的方向跨越阈值"时返回 True** —— 守护每 30 秒读一次，
    如果每次 low 都弹窗，用户会被同一个提示刷屏，然后学会无视它。

      正常 → 低        True   （第一次提示）
      低   → 极低      True   （升级提示，这次更重要）
      低   → 低        False  （同一档位不重复）
      极低 → 极低      False
      极低 → 低        False  （插上电了，别弹"充上电了请拔掉"这种傻提示）
      低   → 正常      False  （恢复了，不弹）
      未知 → 低        True   （启动时第一读就是低电量，必须提示）
      低   → 未知      False  （读不到就当没变化，不要惊动用户）
    """
    if level not in _LEVEL_ORDER:
        return False
    if prev_level not in _LEVEL_ORDER:
        # 首次读数（或上一次判不出）—— 只要不是正常就提示
        return level != LEVEL_NORMAL
    return _LEVEL_ORDER[level] > _LEVEL_ORDER[prev_level]


# ---------------------------------------------------------------------------
# 合盖策略
# ---------------------------------------------------------------------------


def normalize_lid_action(value, warn=None):
    """`power.lid_action` → 四值之一。未知回退 `suspend`。

    **为什么未知不回退 `nothing`**：`nothing` 等于"合盖不锁屏不挂起"，
    小白会以为电脑坏了或者以为自己盖上了其实没盖上。`suspend` 是大家
    对"合上盖子"的默认预期（也是契约默认值）。
    """
    text = (value or "").strip().lower() if isinstance(value, str) else ""
    if text in LID_ACTIONS:
        return text
    if text:
        _warn(warn, "power.lid_action=%r 不认识；回退 %s"
              % (value, DEFAULT_LID_ACTION))
    return DEFAULT_LID_ACTION


def lid_conf_text(action, docked_action=None, warn=None):
    """生成 `/etc/systemd/logind.conf.d/ming-lid.conf` 的内容。

    只写合盖相关的两行，**不碰 HandlePowerKey / HandleSuspendKey** ——
    那两个由 `modules/01_base.sh` 写入（`HandlePowerKey=ignore`，
    见 ming-desktop-dbus-api.md:818），电源键走 ACPI 事件源 + 会话确认，
    不能被这里覆盖。

    `docked_action` 缺省时沿用 `action`（外接显示器合盖按同一策略处理）。
    """
    normal = normalize_lid_action(action, warn=warn)
    docked = normalize_lid_action(docked_action if docked_action is not None
                                  else normal, warn=warn)
    lines = [
        "# 由 ming-powerd 生成（ming-settings 改 power.lid_action 后重写）",
        "# 不要手改：下次系统设置变更会被覆盖。",
        "# HandlePowerKey 由 modules/01_base.sh 管理，本文件不涉及。",
        "[Login]",
        "HandleLidSwitch=%s" % _LID_TO_LOGIND[normal],
        "HandleLidSwitchDocked=%s" % _LID_TO_LOGIND[docked],
        "",
    ]
    return "\n".join(lines)


def lid_action_to_logind(action):
    """单独暴露映射，给测试和上层打印用。"""
    return _LID_TO_LOGIND[normalize_lid_action(action)]
