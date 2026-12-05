#!/usr/bin/env python3
# 职责：`ming-powerd` —— 电源守护。两件事：
#       ① 电量监控：跨阈值时警告，极低电量时（宽限后）挂起
#       ② 合盖策略：把 `power.lid_action` 写进 logind.conf.d
# 契约：docs/design/ming-desktop-config-schema.md §1.11
#         power.battery_low_pct / battery_critical_pct / lid_action
#       docs/design/ming-desktop-dbus-api.md:818（HandlePowerKey=ignore 的背景）
# 状态：M6 前置
# 负责人：ming-powerd（电源守护）
#
# ── 它补的是哪条断链 ────────────────────────────────────────────────
# session 的组件表早就点名了 `ming-powerd`（session-launch.c:36），
# 但这个二进制**从未存在** —— 实测 session 日志里它一直是
# `exec failed (exit 127) — binary missing or not executable`。
#
# 后果有两层：
#   ① 契约 §1.11 的 power.battery_low_pct / battery_critical_pct **没有任何消费者**
#      （只有 shell 的 status_model 拿它们置灰 UI 按钮，不警告、不挂起）
#      ⇒ 笔记本电量耗尽直接断电，用户丢工作。
#   ② power.lid_action 换栈后从 xfconf 读（xfconf-query 已不存在），
#      而 /etc/systemd/logind.conf.d/ming-lid.conf 是构建时写死的固定值
#      ⇒ 用户在设置里改合盖行为，什么都不会发生。
#
# ── 设计边界 ────────────────────────────────────────────────────────
# · **不重复 26.4.x 的电源动作实现**：电源键走 acpid 事件源
#   （assets/ming-power-key.sh）+ 会话确认（session-power-events.c），
#   greeter 关机走 assets/ming-greeter-power.sh。本守护不碰这两条。
# · **不依赖 GTK/PyGObject** —— 与 ming-updated 一样是 headless 守护，
#   少这一层依赖正是它能在最小环境跑的原因。
# · 所有判定都在 powerd_model.py（纯逻辑，可穷举单测）；
#   本文件只负责"何时读、读到之后做什么"。
#
# Python 3.6 兼容（阿里云验证机是 3.6）：不用 3.7+ 语法。

import argparse
import json
import os
import shutil
import subprocess
import sys
import time

import powerd_model

#: 轮询间隔，与 shell 的 status_collect.BATTERY_POLL_MS(30000) 保持一致 ——
#: 两处都是 30 秒，顶栏显示的电量和这里判定用的电量不会互相打架。
POLL_INTERVAL_SECONDS = 30

#: 契约 `update`/`power` 的 settings 路径（与 ming-settings-backend 同一份）
SETTINGS_RELPATH = os.path.join(".config", "ming", "settings.json")

#: 系统级 logind 片段（需要 root）
SYSTEM_LID_CONF = "/etc/systemd/logind.conf.d/ming-lid.conf"

#: 无 root 时的暂存位置 + 需要执行的 sudo 命令
USER_LID_CONF_DIR = os.path.join(".config", "ming", "logind-lid.conf.d")
USER_LID_CONF_NAME = "ming-lid.conf"

#: 极低电量给用户留的宽限（秒）。契约只要求"强制挂起"，
#: 但立刻挂起和 60 秒后挂起对用户的差别是"来不来得及存盘"。
CRITICAL_GRACE_SECONDS = 60


def _log(message):
    sys.stderr.write("ming-powerd: %s\n" % message)


# ---------------------------------------------------------------------------
# settings
# ---------------------------------------------------------------------------


def settings_path(home=None):
    return os.path.join(home or os.path.expanduser("~"), SETTINGS_RELPATH)


def read_settings(path=None):
    """读 settings.json。**任何失败都返回 {}**（用契约默认值继续跑）。

    守护进程不能因为一个坏掉的配置文件就不管电量——
    那正是最该有人管的时候。
    """
    path = path or settings_path()
    try:
        with open(path, "r", encoding="utf-8") as stream:
            data = json.load(stream)
    except (OSError, ValueError) as exc:
        _log("读 %s 失败（用契约默认值）：%s" % (path, exc))
        return {}
    return data if isinstance(data, dict) else {}


def _power_section(settings):
    section = settings.get("power") if isinstance(settings, dict) else None
    return section if isinstance(section, dict) else {}


# ---------------------------------------------------------------------------
# 通知 / 动作（都能被 dry-run 拦下）
# ---------------------------------------------------------------------------


def notify(title, body, dry_run=False):
    """尽力通知；`notify-send` 不存在就算了（不能因为通知失败影响判定）。"""
    if dry_run:
        _log("[dry-run] notify: %s / %s" % (title, body))
        return True
    exe = shutil.which("notify-send")
    if not exe:
        _log("notify-send 不存在，跳过通知：%s" % title)
        return False
    try:
        subprocess.Popen([exe, "-u", "critical", "-i", "battery-caution",
                          title, body],
                         stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL)
    except (OSError, ValueError) as exc:
        _log("通知失败：%s" % exc)
        return False
    return True


def suspend(dry_run=False):
    """挂起。用 `systemctl suspend`；失败不抛（打印命令让人手动执行）。"""
    if dry_run:
        _log("[dry-run] 会执行：systemctl suspend")
        return True
    exe = shutil.which("systemctl")
    if not exe:
        _log("systemctl 不存在，无法自动挂起；请手动保存工作后关机")
        return False
    try:
        result = subprocess.run([exe, "suspend"],
                                stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE)
    except (OSError, ValueError) as exc:
        _log("systemctl suspend 失败：%s" % exc)
        return False
    if result.returncode != 0:
        _log("systemctl suspend 返回 %d：%s"
             % (result.returncode,
                (result.stderr or b"").decode("utf-8", "replace").strip()))
        return False
    return True


# ---------------------------------------------------------------------------
# 一次判定
# ---------------------------------------------------------------------------


def tick(settings, prev_level, fs=None, dry_run=False,
         now=None, critical_since=None):
    """读一次电量并做判定。返回新的状态字典。

    返回字段：
      level        本次档位（None/normal/low/critical）
      warned       本次是否发了警告
      action       "none" / "warn" / "warn+suspend-pending" / "suspend"
      capacity     聚合电量
      status       聚合状态
      pending_since 极低电量开始计时的时刻（未到宽限期时保留）
    """
    now = time.time() if now is None else now
    battery = powerd_model.read_battery(fs=fs)
    capacity = battery["capacity"]
    status = battery["status"]

    warnings = []
    level = powerd_model.battery_level(settings, capacity, status,
                                       warn=warnings.append)
    for message in warnings:
        _log(message)

    state = {
        "level": level,
        "warned": False,
        "action": "none",
        "capacity": capacity,
        "status": status,
        "pending_since": None,
        "present": battery["present"],
    }

    if not battery["present"]:
        # 台式机：不需要做任何电量动作（但 --once 要能看出这个结论）
        return state

    if not powerd_model.should_warn(prev_level, level):
        # 没跨阈值 —— 但如果已经在极低电量宽限期里，继续累计
        if level == powerd_model.LEVEL_CRITICAL:
            state["pending_since"] = (critical_since
                                      if critical_since is not None else now)
        return state

    if level == powerd_model.LEVEL_LOW:
        notify("电量不足",
               "剩余 %s%%，请尽快接上电源。" % state["capacity"],
               dry_run=dry_run)
        state["warned"] = True
        state["action"] = "warn"
        return state

    if level == powerd_model.LEVEL_CRITICAL:
        notify("电量极低",
               "剩余 %s%%，系统将在 %d 秒后挂起。请立刻保存工作。"
               % (state["capacity"], CRITICAL_GRACE_SECONDS),
               dry_run=dry_run)
        state["warned"] = True
        state["pending_since"] = now
        state["action"] = "warn+suspend-pending"
        return state

    return state


def maybe_suspend(state, now=None, grace=CRITICAL_GRACE_SECONDS,
                  dry_run=False):
    """极低电量 + 已过宽限期 → 挂起。

    **充电中不挂起** —— 用户已经接上电了，此时挂起纯属添乱。
    """
    now = time.time() if now is None else now
    if state.get("level") != powerd_model.LEVEL_CRITICAL:
        return state
    if state.get("status") in (powerd_model.STATUS_CHARGING,
                               powerd_model.STATUS_FULL):
        state["pending_since"] = None
        state["action"] = "none"
        return state
    since = state.get("pending_since")
    if since is None:
        return state
    if now - since < grace:
        state["action"] = "warn+suspend-pending"
        return state
    suspend(dry_run=dry_run)
    state["action"] = "suspend"
    state["pending_since"] = None
    return state


# ---------------------------------------------------------------------------
# 合盖策略
# ---------------------------------------------------------------------------


def apply_lid_conf(settings, home=None, dry_run=False, write=None):
    """把 `power.lid_action` 写成 logind 片段。

    双路径（**不静默失败**）：
      · 有写权限（root）→ 直接写 /etc/systemd/logind.conf.d/ming-lid.conf
      · 没有 → 写 ~/.config/ming/logind-lid.conf.d/ 并**打印需要执行的 sudo 命令**
    返回 (ok, 说明)。
    """
    section = _power_section(settings)
    action = section.get("lid_action")
    # 契约 `:234` `power.lid_action_docked`（外接显示器时合盖）默认 `nothing`。
    #
    # **必须单独取值，且缺失时要补契约默认**：
    # `lid_conf_text` 在 `docked_action is None` 时会沿用 `action` —— 那等于
    # "插底座合盖也跟着挂起"，与外接显示器场景的预期相反（接着大屏时合盖
    # 通常只想关笔记本屏）。而且契约 `:234` 明写默认是 `nothing`，不是
    # "跟随 lid_action"。之前这里没传参数，于是 `power.lid_action_docked`
    # 即使写了也永远不生效；键缺失时更会错用 `suspend`。
    docked_action = section.get("lid_action_docked")
    if docked_action is None:
        docked_action = "nothing"     # 契约 `:234` 默认值
    text = powerd_model.lid_conf_text(action, docked_action=docked_action, warn=_log)

    writer = write or _atomic_write

    if dry_run:
        _log("[dry-run] 会写 %s：\n%s" % (SYSTEM_LID_CONF, text))
        return True, "dry-run"

    ok, detail = writer(SYSTEM_LID_CONF, text)
    if ok:
        return True, SYSTEM_LID_CONF

    # 没有权限 → 暂存到用户目录，并明确告诉用户怎么生效
    user_dir = os.path.join(home or os.path.expanduser("~"), USER_LID_CONF_DIR)
    user_path = os.path.join(user_dir, USER_LID_CONF_NAME)
    ok2, detail2 = writer(user_path, text)
    if not ok2:
        return False, "系统路径与用户路径都写不了（%s / %s）" % (detail, detail2)
    _log("无法写 %s（%s）" % (SYSTEM_LID_CONF, detail))
    _log("已暂存到 %s。要生效请执行：" % user_path)
    _log("  sudo mkdir -p %s && sudo install -m 0644 %s %s && "
         "sudo systemctl restart systemd-logind"
         % (os.path.dirname(SYSTEM_LID_CONF), user_path, SYSTEM_LID_CONF))
    return True, user_path + "（需 sudo 生效）"


def _atomic_write(path, text):
    """原子写（同目录临时文件 + rename）。返回 (ok, 说明)。"""
    directory = os.path.dirname(path) or "."
    try:
        os.makedirs(directory, mode=0o755, exist_ok=True)
    except OSError as exc:
        return False, "创建 %s 失败：%s" % (directory, exc)
    temporary = path + ".tmp.%d" % os.getpid()
    try:
        with open(temporary, "w", encoding="utf-8") as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    except OSError as exc:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        return False, "写 %s 失败：%s" % (path, exc)
    return True, path


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def usage_hint():
    return (
        "用法: ming-powerd [--once] [--dry-run] [--apply-lid] [--interval N]\n"
        "  --once        读一次电量、打印判定结果后退出（测试用）\n"
        "  --dry-run     只打印「我会做什么」，不真的通知/挂起/写文件\n"
        "  --apply-lid   把 power.lid_action 写进 logind 片段后退出\n"
        "  --interval N  轮询间隔秒数（默认 30）\n"
    )


def main(argv=None):
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--apply-lid", action="store_true")
    parser.add_argument("--interval", type=int, default=POLL_INTERVAL_SECONDS)
    parser.add_argument("--help", "-h", action="store_true")
    args = parser.parse_args(argv if argv is not None else sys.argv[1:])

    if args.help:
        sys.stdout.write(usage_hint())
        return 0

    settings = read_settings()

    if args.apply_lid:
        ok, detail = apply_lid_conf(settings, dry_run=args.dry_run)
        sys.stdout.write(json.dumps({"ok": ok, "detail": detail},
                                    ensure_ascii=False, sort_keys=True) + "\n")
        return 0 if ok else 1

    if args.once:
        state = tick(settings, None, dry_run=args.dry_run)
        state = maybe_suspend(state, dry_run=args.dry_run)
        outcome = {
            "present": state["present"],
            "capacity": state["capacity"],
            "status": state["status"],
            "level": state["level"],
            "warned": state["warned"],
            "action": state["action"],
            "dry_run": bool(args.dry_run),
        }
        sys.stdout.write(json.dumps(outcome, ensure_ascii=False,
                                    sort_keys=True) + "\n")
        return 0

    # 常驻循环
    _log("启动：每 %d 秒读一次电量" % args.interval)
    # 启动时先把合盖策略铺一遍（可能上次没写成功，或用户刚改过设置）
    try:
        apply_lid_conf(settings, dry_run=args.dry_run)
    except Exception as exc:      # noqa: BLE001 — 守护不能因为这一步挂掉
        _log("启动时应用合盖策略失败：%s" % exc)

    prev_level = None
    critical_since = None
    while True:
        try:
            state = tick(settings, prev_level, dry_run=args.dry_run,
                         critical_since=critical_since)
            state = maybe_suspend(state, dry_run=args.dry_run)
            prev_level = state["level"]
            critical_since = state["pending_since"]
        except Exception as exc:  # noqa: BLE001 — 一轮失败不能让守护退出
            _log("本轮判定异常（继续）：%s" % exc)
        time.sleep(max(5, args.interval))


if __name__ == "__main__":
    sys.exit(main())
