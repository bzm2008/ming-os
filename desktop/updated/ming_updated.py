#!/usr/bin/env python3
# 职责：`ming-updated` —— 更新守护。定时决定"该不该检查更新"，到点调
#       **26.4.x 继承下来的 `/usr/local/bin/ming-update`**，再读它的结果缓存。
# 契约：docs/design/ming-desktop-config-schema.md §1.14（update.*）
# 状态：M6 前置（`session-launch.c` 的 `COMP_UPDATED` 点名要它，但它此前从未存在）
# 负责人：ming-updated（更新守护）
#
# **本进程不实现下载/校验/安装** —— 那些是 `ming-ota-*` 与 `ming-update` 的职责
# （A/B 槽位、Minisign 校验、离线 bundle 都在那边，M6c 要在构建机上验）。
# 这里只做"什么时候调它们"，以及"调完怎么把结果讲给用户"。
#
# 为什么是守护进程而不是 systemd timer：
#   session 已经用 `COMP_UPDATED` 把它当**会话内组件**拉起（PARALLEL 批次，
#   critical=false）。跟着会话走的好处是：用户改完设置（比如关掉自动检查）
#   下一个 tick 就生效，不用等 timer 重启。
#
# Python 3.6 兼容：不用 `capture_output=`（3.7+）、不用 dataclasses、不用 f-string `=`。

import argparse
import json
import os
import pathlib
import shutil
import subprocess
import sys
import time

import updated_model as model

# --- 路径 -------------------------------------------------------------------

SETTINGS_RELPATH = ".config/ming/settings.json"
CHECK_RESULT_RELPATH = ".cache/ming-update/check-result.json"

#: 检查间隔的下发下限（秒）。契约允许 1 小时，但守护进程每 tick 至少睡这么久，
#: 避免 `--once` 之外的空转。真正"到没到点"由 model.should_check() 判。
TICK_SECONDS = 60

#: 调 `ming-update check` 的超时。它内部 curl 有 --max-time 45，
#: 这里给足余量，但不能无限等 —— 守护进程被卡住就再也不会恢复。
CHECK_TIMEOUT_SECONDS = 180


def _home():
    return pathlib.Path(os.environ.get("HOME") or pathlib.Path.home())


def settings_path(home=None):
    return pathlib.Path(home or _home()) / SETTINGS_RELPATH


def check_result_path(home=None):
    return pathlib.Path(home or _home()) / CHECK_RESULT_RELPATH


def read_settings(path=None):
    """读 settings.json；任何异常都返回 `{}`（调用方一律走契约默认值）。"""
    target = pathlib.Path(path) if path is not None else settings_path()
    try:
        with target.open("r", encoding="utf-8") as stream:
            data = json.load(stream)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def read_check_result(path=None):
    target = pathlib.Path(path) if path is not None else check_result_path()
    try:
        with target.open("r", encoding="utf-8") as stream:
            data = json.load(stream)
    except (OSError, ValueError):
        return model.parse_check_result(None)
    return model.parse_check_result(data)


# --- 调 ming-update ---------------------------------------------------------


def find_update_cli():
    """返回 `ming-update` 的路径；找不到返回 None。

    两条路：装态在 PATH（`/usr/local/bin/ming-update`，由 `deploy_ota_cli()` 部署）
    → 源码树的 `assets/ming-update`（如果有）。**找不到不是错误** ——
    开发机上没有它是正常的，守护进程继续跑，只是不做检查。
    """
    found = shutil.which("ming-update")
    if found:
        return found
    here = pathlib.Path(__file__).resolve().parent
    candidate = here.parent.parent / "assets" / "ming-update"
    if candidate.is_file():
        return str(candidate)
    return None


def run_check(cli_path, timeout=CHECK_TIMEOUT_SECONDS, spawn=None):
    """跑一次 `ming-update check`。返回 `(ok, detail)`。

    **不解析它的 stdout** —— 结果以 `check-result.json` 为准（那是 `record_check_result()`
    原子写出的权威记录）。stdout 只用于日志。

    超时/失败都不抛：守护进程不因为一次检查失败就退出 ——
    否则网络断一次它就永久消失，而那正是用户最需要看到"更新检查失败"的时候。
    """
    spawn = spawn or subprocess.Popen
    argv = [cli_path, "check"]
    try:
        proc = spawn(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    except (OSError, ValueError) as exc:
        return False, "spawn failed: %s" % exc

    try:
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        try:
            proc.kill()
            proc.communicate()
        except OSError:
            pass
        return False, "timeout after %ds" % timeout
    except (OSError, ValueError) as exc:
        return False, "communicate failed: %s" % exc

    code = proc.returncode
    tail = ""
    for stream in (out, err):
        if stream:
            text = stream.decode("utf-8", "replace").strip()
            if text:
                tail = text.splitlines()[-1][:200]
                break
    if code == 0:
        return True, tail or "ok"
    return False, "exit=%s %s" % (code, tail)


# --- 通知 -------------------------------------------------------------------


def notify(title, body):
    """尽力通知；`notify-send` 不存在就算了（不能因为通知失败影响检查结果）。"""
    exe = shutil.which("notify-send")
    if not exe:
        return False
    try:
        subprocess.Popen([exe, "-i", "ming-update-icon", title, body],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except (OSError, ValueError):
        return False
    return True


# --- 一次 tick --------------------------------------------------------------


def _update_section(settings):
    if not isinstance(settings, dict):
        return {}
    section = settings.get("update")
    return section if isinstance(section, dict) else {}


def _log(message):
    sys.stderr.write("ming-updated: %s\n" % message)
    sys.stderr.flush()


def tick(settings=None, now=None, last_check_at=0, is_metered=False,
         dry_run=False, cli_path=None, spawn=None, home=None):
    """跑一次判定 + （可选）执行。返回一个可打印/可断言的结果 dict。

    **这是本进程唯一有副作用的入口**，也是 `--once` 与定时循环共用的路径 ——
    这样 `--once --dry-run` 验到的就是定时器真跑的那条路。
    """
    settings = read_settings() if settings is None else settings
    now = int(time.time()) if now is None else int(now)

    outcome = {
        "checked": False,
        "reason": "",
        "spawned": False,
        "detail": "",
        "available": False,
        "version": "",
        "would_download": False,
        "would_reboot": False,
    }

    allowed, reason = model.should_check(settings, now, last_check_at, is_metered)
    outcome["reason"] = reason
    outcome["would_download"] = model.should_download(settings)
    # 自动重启在**任何**情况下都需要当次确认，所以 dry-run 里恒为 False ——
    # 这一点本身就是安全断言：不给"配置开着就自动重启"留任何口子。
    outcome["would_reboot"] = model.should_reboot(settings, user_confirmed=False)

    if not allowed:
        _log("check skipped: %s" % reason)
        return outcome

    outcome["checked"] = True
    url, mirror_reason = model.pick_mirror(settings)
    channel = model.normalize_channel(_update_section(settings).get("channel"))
    _log("check due (mirror=%s [%s], channel=%s)" % (url, mirror_reason, channel))

    if dry_run:
        _log("dry-run: would run `%s check`" % (cli_path or "ming-update"))
        outcome["detail"] = "dry-run"
        return outcome

    exe = cli_path if cli_path is not None else find_update_cli()
    if not exe:
        # 开发机常态。**不是错误**，只是这台机器上没有 OTA CLI。
        _log("ming-update not found (PATH and assets/) - skipping")
        outcome["detail"] = "cli missing"
        return outcome

    ok, detail = run_check(exe, spawn=spawn)
    outcome["spawned"] = True
    outcome["detail"] = detail
    if not ok:
        _log("check failed: %s" % detail)
        return outcome

    result = read_check_result(check_result_path(home))
    outcome["available"] = result["available"]
    outcome["version"] = result["version"]
    if result["error"]:
        _log("check-result unreadable: %s" % result["error"])
        return outcome
    if result["available"]:
        _log("update available: %s" % result["version"])
        notify("Ming OS 有可用更新", "版本 %s 已就绪。" % result["version"])
    else:
        _log("no update available")
    return outcome


def last_check_epoch(settings):
    """上次检查时刻。优先读 ming-update 写的 `set_config '.last_check'`，
    读不到就退回 `check-result.json` 的 `checked_at_epoch`。

    **两者都读不到时返回 0** —— 意味着"从未检查过"，于是第一次 tick 就会检查。
    这对新装机器是对的（装机后应该马上知道有没有更新）。
    """
    section = _update_section(settings)
    raw = section.get("last_check_epoch")
    if isinstance(raw, int) and not isinstance(raw, bool):
        return raw
    result = read_check_result()
    return result["checked_at_epoch"]


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="ming-updated",
        description="Ming OS 更新守护（定时调 ming-update check）")
    parser.add_argument("--once", action="store_true",
                        help="跑一次判定后退出（测试与 fallback 用）")
    parser.add_argument("--dry-run", action="store_true",
                        help="只打印会做什么，不执行")
    parser.add_argument("--metered", action="store_true",
                        help="按计费网络处理（测 metered_ok 分支）")
    parser.add_argument("--interval-seconds", type=int, default=TICK_SECONDS,
                        help="定时循环的 tick 间隔（默认 %d）" % TICK_SECONDS)
    args = parser.parse_args(argv if argv is not None else sys.argv[1:])

    settings = read_settings()
    baseline = last_check_epoch(settings)

    if args.once:
        outcome = tick(settings, last_check_at=baseline,
                       is_metered=args.metered, dry_run=args.dry_run)
        print(json.dumps(outcome, ensure_ascii=False, sort_keys=True))
        return 0

    # On Ming 27 hand the one scheduler role to the shared update inbox.
    # Retain the developer dry-run and the legacy CLI only for other installations.
    center = "/usr/local/bin/ming-updates"
    if not args.dry_run and not args.metered and os.access(center, os.X_OK):
        os.execv(center, [center, "--watch"])
    _log("starting (interval=%ds, dry_run=%s)" % (args.interval_seconds, args.dry_run))
    while True:
        try:
            settings = read_settings()
            tick(settings, last_check_at=last_check_epoch(settings),
                 is_metered=args.metered, dry_run=args.dry_run)
        except Exception as exc:                       # noqa: BLE001
            # 守护进程绝不因为单次 tick 出错就退出：它退出后用户再也看不到更新提示。
            _log("tick failed: %s: %s" % (type(exc).__name__, exc))
        time.sleep(max(5, args.interval_seconds))


if __name__ == "__main__":
    sys.exit(main())
