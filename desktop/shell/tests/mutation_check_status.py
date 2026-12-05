#!/usr/bin/env python3
"""变异测试：把状态区/关机菜单/ShowDesktop 的关键约束改错，确认有用例 FAIL。

用法（在仓库根跑，或任意目录——路径按本文件定位）：
    python3 desktop/shell/tests/mutation_check_status.py

每个变异：备份 → 打补丁 → 跑三套状态区测试 → 期望非 0 → 还原 → 再跑确认全绿。
任何一步失败都以非 0 退出（自备份 / 自还原，绝不留下变异副本）。

**本脚本存在的唯一理由**：证明 M3 第 3 步的硬约束被测试真的钉住了 ——
  ① 电量低时**必须**置灰"休眠"（否则用户在 10% 电量上点休眠，写盘途中掉电丢数据）
  ② Session1 不可达时**必须**置灰（否则点了没反应 —— 任务书明令禁止）
  ③ 网络断开**不许**显示成有线（假信号比没信号更坏）
  ④ 状态没变**不许**刷新/重发（"不重复"）
  ⑤ ShowDesktop 有全屏窗口时**必须**返回 Busy（EWMH §2.9:234）

照 mutation_check_launcher.py 的范式写；不写死路径（相对本文件定位仓库根）。
"""
import os
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
SHELL_DIR = os.path.dirname(HERE)
REPO = os.path.dirname(os.path.dirname(SHELL_DIR))

STATUS_MODEL = os.path.join(SHELL_DIR, "ming_shell", "status_model.py")
SHELL_MODEL = os.path.join(SHELL_DIR, "ming_shell", "shell_model.py")

TARGETS = (STATUS_MODEL, SHELL_MODEL)

# (名字, 目标文件, 原文, 变异后的文本)
MUTATIONS = [
    (
        "M1 电量低时不置灰『休眠』",
        STATUS_MODEL,
        """            elif battery_percent is not None and int(battery_percent) <= int(low_pct):
                enabled, reason = False, "电量过低，请先接通电源"
""",
        """            # MUTANT: 低电量闸门被删掉（10% 也能休眠 → 写盘途中掉电丢数据）
""",
    ),
    (
        "M2 Session1 不可达时菜单项仍可点",
        STATUS_MODEL,
        """        if not reachable:
            enabled, reason = False, unreachable_reason
""",
        """        if False:      # MUTANT: 不可达也照样可点（点了没反应）
            enabled, reason = False, unreachable_reason
""",
    ),
    (
        "M3 网络断开显示成有线",
        STATUS_MODEL,
        """    if kind == NETWORK_DISCONNECTED:
        return StatusView(
            "network", icon="net-offline", text="未连接",
            tooltip="网络已断开（没有已连接的网络设备）",
            color_token=COLOR_MUTED)
""",
        """    if kind == NETWORK_DISCONNECTED:
        # MUTANT: 断网显示成"有线"（假信号）
        return StatusView(
            "network", icon="net-wired", text="有线",
            tooltip="有线网络",
            color_token=COLOR_NORMAL)
""",
    ),
    (
        "M4 状态没变也刷新（不重复的约束被破坏）",
        STATUS_MODEL,
        """    if prev is None:
        return list(order)
    changed = []
""",
        """    return list(order)      # MUTANT: 永远报告全部变化（每秒重绘/重发）
    changed = []
""",
    ),
    (
        "M5 ShowDesktop 有全屏窗口时不再返回 Busy",
        SHELL_MODEL,
        """    if state.fullscreen_count > 0:
        # §1.4 前置条件 + EWMH §2.9:234：有全屏窗口 → 拒绝，Busy。
""",
        """    if False:   # MUTANT: 全屏时不报 Busy（§2.9:234 被破坏）
        # §1.4 前置条件 + EWMH §2.9:234：有全屏窗口 → 拒绝，Busy。
""",
    ),
]

# 三套状态区测试（纯逻辑 / 采集 / 呈现各能抓到不同的变异）
TEST_TARGETS = ("test_status_model", "test_status_collect", "test_status_render")


def run_tests():
    """跑三套状态区测试。

    ⚠ 必须设 PYTHONDONTWRITEBYTECODE=1：变异与还原发生在同一秒内，
    .pyc 的 mtime 校验因此认为缓存**仍然有效**，还原后 python 会继续读
    **变异后的字节码** —— 表现为"后面的变异莫名其妙多出一堆失败用例"。
    关掉写字节码是最省事的解法（比删 __pycache__ 可靠）。
    """
    env = dict(os.environ)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return subprocess.run(
        [sys.executable, "-B", "-m", "unittest", "-v"] + list(TEST_TARGETS),
        cwd=HERE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, env=env)


def clear_pycache():
    """删掉本包与 tests 目录的字节码缓存（还原后保证读到源码）。

    ⚠ macOS 上的系统 python 把 .pyc 写到
    ~/Library/Caches/com.apple.python/<源文件绝对路径>.pyc，**不是** __pycache__。
    只删 __pycache__ 会漏掉它（实测：还原后仍读到变异后的字节码，把变异测试
    变成假通过）。两处都清；清不掉不致命（-B + PYTHONDONTWRITEBYTECODE 已挡写入）。
    """
    for directory in (os.path.join(SHELL_DIR, "ming_shell"), HERE):
        cache = os.path.join(directory, "__pycache__")
        if os.path.isdir(cache):
            shutil.rmtree(cache, ignore_errors=True)
    apple_cache = os.path.expanduser("~/Library/Caches/com.apple.python")
    if os.path.isdir(apple_cache):
        prefix = os.path.join(apple_cache, SHELL_DIR.lstrip("/"))
        if os.path.isdir(prefix):
            shutil.rmtree(prefix, ignore_errors=True)


def main():
    for path in TARGETS:
        if not os.path.exists(path):
            print("找不到 %s" % path)
            return 2

    clear_pycache()
    baseline = run_tests()
    if baseline.returncode != 0:
        print("基线不绿，先修测试：\n" + baseline.stderr[-2000:])
        return 2
    print("基线：%s" % baseline.stderr.strip().splitlines()[-1])

    failures = 0
    backups = {}
    for path in TARGETS:
        backups[path] = path + ".mutation-backup"
        shutil.copy2(path, backups[path])
    try:
        for name, target, original, mutated in MUTATIONS:
            with open(target, "r", encoding="utf-8") as handle:
                text = handle.read()
            if original not in text:
                print("❌ %s：锚点文本没找到，变异无效" % name)
                failures += 1
                continue
            clear_pycache()
            with open(target, "w", encoding="utf-8") as handle:
                handle.write(text.replace(original, mutated, 1))

            result = run_tests()
            failed_names = [line.split(" ")[1].split("(")[0]
                            for line in result.stderr.splitlines()
                            if line.startswith(("FAIL:", "ERROR:"))]
            print()
            print("== %s ==" % name)
            print("  退出码 => %d（期望非 0）" % result.returncode)
            print("  失败用例数 => %d" % len(failed_names))
            for line in result.stderr.splitlines():
                if line.startswith(("FAIL:", "ERROR:", "Ran ", "FAILED")):
                    print("  " + line)
            if result.returncode == 0:
                print("  ❌ 变异未被发现 —— 用例不够狠")
                failures += 1
            else:
                print("  ✅ 变异被 %d 条用例抓住" % len(failed_names))

            clear_pycache()
            with open(target, "w", encoding="utf-8") as handle:
                handle.write(text)
    finally:
        for path, backup in backups.items():
            shutil.copy2(backup, path)
            os.unlink(backup)

    clear_pycache()
    final = run_tests()
    print()
    print("还原后：%s（退出码 %d）"
          % (final.stderr.strip().splitlines()[-1], final.returncode))
    if final.returncode != 0:
        print("❌ 还原后不绿 —— 目标文件可能没恢复干净")
        failures += 1
    print()
    print("变异测试：%d/%d 被抓" % (len(MUTATIONS) - failures, len(MUTATIONS)))
    return 0 if failures == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
