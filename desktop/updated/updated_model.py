#!/usr/bin/env python3
# 职责：`ming-updated` 的**纯逻辑** —— 什么时候检查、什么时候下载、什么时候重启、
#       用哪个镜像。零 GTK、零网络、零真实文件 I/O，可在任何平台单测。
# 契约：docs/design/ming-desktop-config-schema.md §1.14（update.*）
# 状态：M6 前置（session 里 COMP_UPDATED 点名要 `ming-updated`，但它此前从未存在）
# 负责人：ming-updated（更新守护）
#
# 为什么把这些判定单独抽出来：
#   见 `should_reboot()` 的实现注释 —— 自动重启是这台机器上**唯一能自主伤害用户**的动作
#   （小白机器上正在编辑的文档会丢）。这类判定必须能被穷举单测，不能藏在定时器回调里。
#
# Python 3.6 兼容（阿里云验证机就是 3.6）：
#   · 不用 dataclasses（3.7+）
#   · 不用 `from __future__ import annotations`（3.7+）
#   · 不用 walrus（3.8+）
#   · 不用 f-string 的 `=` 调试语法（3.8+）

import math

# --- 契约默认值（config-schema.md §1.14）------------------------------------

DEFAULT_AUTO_CHECK = True
DEFAULT_INTERVAL_HOURS = 6
INTERVAL_MIN_HOURS = 1
INTERVAL_MAX_HOURS = 168
DEFAULT_CHANNEL = "stable"
DEFAULT_AUTO_DOWNLOAD = False
DEFAULT_AUTO_REBOOT = False
DEFAULT_METERED_OK = False
DEFAULT_MIRROR = ""

#: 契约 §1.14 的通道枚举。未知值一律回退 stable（§0.1：未知枚举回退默认，不崩）。
CHANNELS = ("stable", "beta", "lts")

#: 契约 §1.14 的镜像 fallback 链 —— **是 fallback 链，不是二选一**。
#: 首选域名要等它自己的 TLS 端点、响应 schema、Minisign 签名都验过才用（与 26.4.x
#: 的 `maybe_migrate_update_server` 同一套判断思路），所以顺序不能改。
MIRROR_CHAIN = ("ming.sca-hub.cn", "ming.scallion.uno")

#: 抖动幅度（契约明写 ±10%）。
JITTER_RATIO = 0.10

HOUR = 3600


def _update_section(settings):
    """取出 `update` 段；settings 畸形时返回空 dict（调用方一律走默认值）。"""
    if not isinstance(settings, dict):
        return {}
    section = settings.get("update")
    return section if isinstance(section, dict) else {}


def _as_bool(value, default):
    """严格布尔：只认真正的 JSON true/false。

    为什么不用 truthy：`settings.json` 是纯文本，可能被手改或被写坏的设置界面写成
    字符串 `"false"`（Python 里是 truthy）或数字 `0`。对 `auto_reboot` 来说，
    把 `"false"` 读成"要自动重启"是**会丢用户数据的错误方向**，所以一律从严：
    不是 `True` 就当 `False`，不是 `False` 就当默认。
    """
    if value is True:
        return True
    if value is False:
        return False
    return default


def _as_int(value, default):
    if isinstance(value, bool):          # bool 是 int 的子类，要挡掉
        return default
    if isinstance(value, int):
        return value
    if isinstance(value, float) and not math.isnan(value):
        return int(value)
    if isinstance(value, str):
        try:
            return int(float(value.strip()))
        except (TypeError, ValueError):
            return default
    return default


def _as_str(value, default):
    return value if isinstance(value, str) else default


# --- ① 间隔与抖动 -----------------------------------------------------------


def clamp_interval_hours(value):
    """把检查间隔钳到契约范围 [1, 168] 小时。非法输入回退默认 6。"""
    hours = _as_int(value, DEFAULT_INTERVAL_HOURS)
    if hours < INTERVAL_MIN_HOURS:
        return INTERVAL_MIN_HOURS
    if hours > INTERVAL_MAX_HOURS:
        return INTERVAL_MAX_HOURS
    return hours


def jitter_seconds(interval_hours, jitter_seed):
    """±10% 抖动偏移量（秒），由 `jitter_seed` 稳定决定。

    契约 §1.14 要求"±10% 抖动"，目的有两个，两个都要满足：
      · **同一台机器每次结果稳定** —— 否则每次重算都换时间，等于没有间隔；
      · **不同机器错开** —— 否则全球所有装机在同一秒打服务器。

    实现用 `seed % 21` 取 21 个离散档位（-10% … +10%，步长 1%），
    **不用 random**：random 需要显式状态且跨平台浮点可能不同，纯整数取模可穷举验证。
    """
    hours = clamp_interval_hours(interval_hours)
    base = hours * HOUR
    try:
        seed = int(jitter_seed)
    except (TypeError, ValueError):
        seed = 0
    # 0..20 → -10%..+10%（以 1% 为一档）
    step = abs(seed) % 21
    percent = step - 10                                  # -10 … +10
    return int(round(base * JITTER_RATIO * percent / 10.0))


def next_check_at(now, interval_hours, jitter_seed):
    """下一次该检查的时刻（epoch 秒）。`now` 是上次检查时刻。"""
    now = _as_int(now, 0)
    hours = clamp_interval_hours(interval_hours)
    return now + hours * HOUR + jitter_seconds(hours, jitter_seed)


# --- ② 该不该检查 -----------------------------------------------------------


def should_check(settings, now, last_check_at, is_metered):
    """返回 `(bool, reason)`。reason 是稳定英文串，便于日志/测试断言。

    判定顺序（短路）：开关 → 计费网络 → 到期。先判开关再判时间，
    这样"用户关了自动检查"永远不会因为时间到了而偷偷跑一次。
    """
    section = _update_section(settings)

    auto_check = _as_bool(section.get("auto_check"), DEFAULT_AUTO_CHECK)
    if not auto_check:
        return False, "auto_check off"

    metered_ok = _as_bool(section.get("metered_ok"), DEFAULT_METERED_OK)
    if is_metered and not metered_ok:
        # 计费网络：契约默认 false。提前于到期判定，因为这是"不该花用户的钱"，
        # 与"到没到点"无关。
        return False, "metered network"

    interval = section.get("check_interval_hours", DEFAULT_INTERVAL_HOURS)
    seed = _as_int(section.get("jitter_seed"), 0)
    due = next_check_at(last_check_at, interval, seed)
    if _as_int(now, 0) < due:
        return False, "not due"

    return True, "due"


# --- ③ 该不该下载 -----------------------------------------------------------


def should_download(settings):
    """只在 `auto_download == true` 时下载。**契约默认 false**。

    契约理由：2 GB 机器上后台下载会明显拖慢前台。所以默认关，
    且这里不做"反正闲着也是闲着"的自行判断。
    """
    section = _update_section(settings)
    return _as_bool(section.get("auto_download"), DEFAULT_AUTO_DOWNLOAD)


# --- ④ 该不该重启（最危险的一步）--------------------------------------------


def should_reboot(settings, user_confirmed=False):
    """是否允许**自动重启**。

    **这是本模块最重要的安全判定。**

    契约 §1.14 对 `update.auto_reboot` 的要求是"默认关，且 UI 必须强提示"。
    但"开关为 true"本身**不足以**授权重启：小白机器上自动重启会丢掉正在编辑的
    文档、正在下载的文件、正在开的会。所以这里要求**两个条件同时成立**：
      1. `auto_reboot` 为真（用户显式开过）
      2. `user_confirmed` 为真（调用方拿到了用户当次的明确确认）

    第 2 条才是真正的把关：即使配置被写坏成 `auto_reboot: true`，
    只要没有当次确认就不会重启。**配置写错不能变成用户数据的损失。**
    """
    section = _update_section(settings)
    if not _as_bool(section.get("auto_reboot"), DEFAULT_AUTO_REBOOT):
        return False
    return bool(user_confirmed)


# --- ⑤ 镜像 ----------------------------------------------------------------


def normalize_mirror(value):
    """自定义镜像归一化：去空白、去尾部斜杠。非字符串/空 → 空串（表示"自动选"）。"""
    if not isinstance(value, str):
        return ""
    text = value.strip()
    if not text:
        return ""
    while text.endswith("/"):
        text = text[:-1]
    return text


def pick_mirror(settings, reachable=None):
    """选镜像。返回 `(url, reason)`。

    · `update.mirror` 非空 → 用它（用户显式指定优先，但仍走同一套校验）
    · 否则按契约 fallback 链 `ming.sca-hub.cn` → `ming.scallion.uno`

    `reachable` 是可选的 `dict(host -> bool)`，由调用方探活后传入。
    **缺省（None）时返回链首** —— 纯逻辑层不猜网络，探测是主程序的事。
    """
    section = _update_section(settings)
    custom = normalize_mirror(section.get("mirror", DEFAULT_MIRROR))
    if custom:
        return custom, "custom mirror"

    for host in MIRROR_CHAIN:
        if reachable is None:
            return host, "fallback chain head"
        if reachable.get(host):
            return host, "fallback chain"
    # 全不可达：仍然返回链尾，让调用方报一个具体的失败，而不是"没有镜像"。
    return MIRROR_CHAIN[-1], "all mirrors unreachable"


# --- ⑥ 通道 ----------------------------------------------------------------


def normalize_channel(value):
    """`stable | beta | lts`，未知/非法回退 `stable`（契约 §0.1）。

    **注意**：`update.channel` 是契约标注的**危险键**（`stable`→`beta` 会把
    机器带进预发布轨道），所以这里只做归一化，**不做"顺手改成 beta"**这种事；
    写它的权限校验在 settings backend 的 token 层。
    """
    text = _as_str(value, DEFAULT_CHANNEL).strip().lower()
    return text if text in CHANNELS else DEFAULT_CHANNEL


# --- ⑦ 检查结果（读 ming-update 写的 check-result.json）---------------------


def parse_check_result(payload):
    """把 `~/.cache/ming-update/check-result.json` 解析成稳定形状。

    该文件由 26.4.x 继承下来的 `/usr/local/bin/ming-update check` 写入
    （`record_check_result()`），字段：
        available / ready / version / notes / update_type /
        checked_at / checked_at_epoch

    **畸形输入一律当作"没有可用更新"**，并且 `error` 字段说明原因 ——
    绝不因为解析失败就认为"有更新"（那会触发下载/重启）。
    """
    result = {
        "available": False,
        "ready": False,
        "version": "",
        "notes": "",
        "update_type": "",
        "checked_at_epoch": 0,
        "error": "",
    }
    if not isinstance(payload, dict):
        result["error"] = "not an object"
        return result

    result["available"] = _as_bool(payload.get("available"), False)
    result["ready"] = _as_bool(payload.get("ready"), False)
    result["version"] = _as_str(payload.get("version"), "")
    result["notes"] = _as_str(payload.get("notes"), "")
    result["update_type"] = _as_str(payload.get("update_type"), "")
    result["checked_at_epoch"] = _as_int(payload.get("checked_at_epoch"), 0)
    return result
