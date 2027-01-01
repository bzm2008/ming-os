#!/usr/bin/env python3
# 职责：崩溃兜底 —— faulthandler 安装、崩溃日志轮转、"上次非正常退出"检测。
#
# 契约：无直接契约条款（M7 Beta 硬化，第三方复核点名"全仓 faulthandler 0 个文件"）。
# 状态：M7 第 1 步
# 负责人：ming-shell（6 个常驻进程之一，崩了用户只看到"桌面没了"）
#
# ── 三条设计约束（都不是"顺手加的功能"，是踩过的坑）────────────────
#
# ① **零 GTK 依赖**。崩溃发生时 GTK 状态未知；在崩溃路径上调 GTK 会二次崩溃，
#    把真正的栈冲掉。本文件只 import os/sys/time/faulthandler。
#
# ② **崩溃信息里不许有隐私数据**。faulthandler 的 `all_threads=True` 只 dump
#    每个线程的 Python 栈 —— 不含局部变量的值、不含环境变量、不含 settings。
#    这正是它能安全写盘的原因（对比：dump 环境变量会泄露 token）。
#
# ③ **路径必须在状态目录下**（`~/.local/state/ming/crash/`），不是 `/tmp`：
#    /tmp 重启就没了，而"上次为什么崩"往往要重启之后才查。
#
# ── 为什么"上次非正常退出"要单独用 marker，而不用日志判断 ──────────
# 日志文件存在只能说明"曾经写过"（本次运行也会建）。真正要回答的问题是
# 「上一次运行有没有走到 clean shutdown」。做法：
#   启动 → 若 marker 已存在 ⇒ 上次没清它 ⇒ 上次死了；然后覆盖写新 marker
#   正常退出 → 删 marker
# 这比解析日志可靠：日志可能满/不可写，marker 是单次 O_EXCL 语义。
import faulthandler
import os
import time

#: 崩溃相关文件放在状态目录下的子目录名。
CRASH_SUBDIR = "crash"

#: 崩溃日志文件名前缀。`<prefix><pid>-<yyyymmdd-HHMMSS>.log`
LOG_PREFIX = "shell-"

#: "本次运行还活着"的标记文件名。
MARKER_NAME = "running.marker"

#: 保留最近几份崩溃日志。更老的自动删 —— 6 个常驻进程 × 无限增长会吃满小盘。
KEEP_LOGS = 5


# ── 路径 ─────────────────────────────────────────────────────────────


def resolve_state_base(base=None):
    """状态根目录：`$XDG_STATE_HOME/ming`，回退 `~/.local/state/ming`。

    与 `notify_model.state_dir()` / OOBE 的 `oobe-progress.json` 同一套约定 ——
    契约 §1 只认这一个状态目录，崩溃日志没有理由另开一个。
    """
    if base:
        return base
    base = os.environ.get("XDG_STATE_HOME")
    if not base:
        home = os.path.expanduser("~")
        base = os.path.join(home, ".local", "state")
    return os.path.join(base, "ming")


def crash_dir(state_base=None):
    return os.path.join(resolve_state_base(state_base), CRASH_SUBDIR)


def ensure_crash_dir(state_base=None):
    """建崩溃目录（0700）。失败返回 None —— **不能因为没地方写日志就不让桌面起来**。"""
    path = crash_dir(state_base)
    try:
        os.makedirs(path, mode=0o700, exist_ok=True)
        return path
    except OSError:
        return None


def crash_log_name(pid, now=None):
    """崩溃日志文件名。pid + 本地时间，两者都在名字里才能人肉分辨是哪一次。"""
    if now is None:
        now = time.time()
    tm = time.localtime(now)
    return "%s%d-%s.log" % (LOG_PREFIX, int(pid),
                            time.strftime("%Y%m%d-%H%M%S", tm))


def crash_log_path(pid, now=None, state_base=None):
    """崩溃日志完整路径。目录建不出来时返回 None。"""
    d = ensure_crash_dir(state_base)
    if d is None:
        return None
    return os.path.join(d, crash_log_name(pid, now))


# ── 保留策略 ─────────────────────────────────────────────────────────


def list_crash_logs(state_base=None):
    """返回 [(mtime, path)]，按 mtime 升序（最老在前）。

    只认 `shell-*.log` —— 不误删别的组件/别的工具放在同目录的东西。
    读不到目录返回 []。
    """
    d = crash_dir(state_base)
    try:
        names = os.listdir(d)
    except OSError:
        return []
    out = []
    for name in names:
        if not (name.startswith(LOG_PREFIX) and name.endswith(".log")):
            continue
        path = os.path.join(d, name)
        try:
            out.append((os.stat(path).st_mtime, path))
        except OSError:
            continue
    out.sort(key=lambda x: x[0])
    return out


def prune_crash_logs(state_base=None, keep=KEEP_LOGS):
    """删掉最老的，只留最近 `keep` 份。返回**删掉的份数**。

    `keep <= 0` 视为"不要保留"→ 全删（但**不删正在写的那份**由调用方保证顺序：
    先 prune 再打开新文件）。
    """
    logs = list_crash_logs(state_base)
    if keep < 0:
        keep = 0
    excess = len(logs) - keep
    if excess <= 0:
        return 0
    removed = 0
    for _mtime, path in logs[:excess]:
        try:
            os.unlink(path)
            removed += 1
        except OSError:
            continue
    return removed


# ── faulthandler ─────────────────────────────────────────────────────


#: 当前 faulthandler 的输出流。进程级单例 —— 只该有一份。
_stream = None


def record_shutdown_event(event):
    """Record only fixed shutdown milestones in the existing private log."""
    if _stream is None or event not in ("started", "cleared", "clear-failed",
                                        "delay-acquired", "delay-prepare", "delay-unavailable"):
        return
    try:
        _stream.write("ming-shell shutdown: " + event + "\n")
        _stream.flush()
    except (OSError, ValueError):
        pass


def disable_faulthandler():
    """关掉 faulthandler 并关闭流。测试与"优雅退出"用；生产里进程结束即自然释放。"""
    global _stream
    try:
        faulthandler.disable()
    except (OSError, RuntimeError):
        pass
    if _stream is not None:
        try:
            _stream.close()
        except OSError:
            pass
        _stream = None


def enable_faulthandler(path, all_threads=True):
    """把 faulthandler 指向 `path`。**成功返回 True，任何失败返回 False 且不抛。**

    为什么整体 try/except：这是"锦上添花"的能力。文件系统只读、路径被占、
    faulthandler 被裁剪掉 —— 任何一种都不该让 shell 起不来。
    桌面起不来比没有崩溃日志严重得多。

    `all_threads=True` 只 dump **栈**，不含局部变量值 —— 这是隐私边界
    （见文件头 ②）。
    """
    if not path:
        return False
    try:
        stream = open(path, "a", encoding="utf-8", errors="replace")
    except OSError:
        return False
    global _stream
    try:
        faulthandler.enable(file=stream, all_threads=all_threads)
        _stream = stream
        return True
    except (OSError, RuntimeError, ValueError):
        # faulthandler 不可用（极少见）→ 关掉文件，不留半开状态。
        try:
            stream.close()
        except OSError:
            pass
        return False


# ── "上次非正常退出" ─────────────────────────────────────────────────


def marker_path(state_base=None):
    """"本次运行还活着"标记的完整路径。目录不可用时返回 None。"""
    d = ensure_crash_dir(state_base)
    if d is None:
        return None
    return os.path.join(d, MARKER_NAME)


def previous_run_crashed(marker):
    """marker 存在 ⇒ 上次没走到 clean shutdown ⇒ 上次崩了。

    读取失败（权限/IO）一律当"没崩" —— **宁可少提示一次，不要误报吓用户**。
    """
    if not marker:
        return False
    try:
        return os.path.exists(marker)
    except OSError:
        return False


def write_marker(marker):
    """覆盖写 marker（含时间戳，便于事后算"活了多久"）。失败返回 False，不抛。"""
    if not marker:
        return False
    try:
        with open(marker, "w", encoding="utf-8") as fh:
            fh.write("%d\n" % int(time.time()))
        return True
    except OSError:
        return False


def clear_marker(marker):
    """删 marker（clean shutdown 调用）。失败返回 False，不抛。"""
    if not marker:
        return False
    try:
        os.unlink(marker)
        return True
    except OSError:
        return False


# ── 用户可见提示 ─────────────────────────────────────────────────────


def hint_text(log_path=None):
    """给用户看的一句话。**不出现 "segfault"/"traceback"/"核心转储" 这类词。**

    对小白来说，"上次异常退出" + "能做什么" 才算有用；技术名词只会让他更慌。
    """
    base = "上次 Ming 桌面没有正常关闭。已自动重新启动。"
    if log_path:
        return base + "诊断信息保存在：" + os.path.basename(log_path)
    return base


def latest_crash_log(state_base=None):
    """最近一份崩溃日志的路径；没有则 None。"""
    logs = list_crash_logs(state_base)
    return logs[-1][1] if logs else None


# ── 一步到位的入口（shell 启动时只调这一个）──────────────────────────


def install(pid=None, now=None, state_base=None, keep=KEEP_LOGS):
    """装好崩溃兜底。返回 dict，全部字段都可安全忽略。

    返回：
      {"enabled": bool,        # faulthandler 是否真的开了
       "log": str|None,        # 本次运行的崩溃日志路径
       "marker": str|None,     # marker 路径
       "crashed_before": bool, # 上一次运行是否非正常退出
       "pruned": int}          # 轮转删掉了几份旧的
    """
    if pid is None:
        pid = os.getpid()
    if now is None:
        now = time.time()

    # 顺序很重要：**先轮转再打开新文件**。
    # 反过来会把正在写的这份算进"旧的"里删掉（Windows 上还会因占用失败）。
    #
    # 目标留 `keep - 1` 份（不是 keep）：因为紧接着还会新建一份，
    # 只留 keep 的话装完就变成 keep+1，不变量被破坏。
    reserve = keep - 1 if keep > 0 else 0
    pruned = prune_crash_logs(state_base=state_base, keep=reserve)
    log_path = crash_log_path(pid, now, state_base=state_base)
    marker = marker_path(state_base=state_base)
    crashed = previous_run_crashed(marker)
    enabled = enable_faulthandler(log_path)
    # marker 要在检测之后写：先看旧的有没有，再覆盖成自己的。
    write_marker(marker)
    return {"enabled": enabled, "log": log_path, "marker": marker,
            "crashed_before": crashed, "pruned": pruned}
