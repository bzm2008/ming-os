#!/usr/bin/env python3
"""变异测试：把 Shell1 的三处关键约束改错，确认有用例 FAIL。

用法（在仓库根跑）：
    python3 desktop/shell/tests/mutation_check_shell.py

每个变异：备份 → 打补丁 → 跑 test_shell1_logic + test_shell1_service →
期望非 0 → 还原 → 再跑确认全绿。任何一步失败都以非 0 退出。

**本脚本存在的唯一理由**：任务书要求证明"不许假成功"被钉住了。
M1 把 ShowLauncher 的 NotSupported 改成返回 ok —— 如果测试没红，
那"做不到就明说"就只是一句口号。

照 mutation_check.py（通知那一套）的范式写；不写死路径（相对本文件定位仓库根）。
"""
import os
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
SHELL_DIR = os.path.dirname(HERE)
REPO = os.path.dirname(os.path.dirname(SHELL_DIR))
MODEL = os.path.join(SHELL_DIR, "ming_shell", "shell_model.py")
CONTRACT = os.path.join(SHELL_DIR, "ming_shell", "shell_contract.py")
DOCK = os.path.join(SHELL_DIR, "ming_shell", "dock.py")

# (名字, 目标文件, 原文, 变异后的文本)
MUTATIONS = [
    (
        "M1 ShowLauncher 的 NotSupported 改成『假装成功』",
        MODEL,
        """    if not state.launcher_available:
        return failure(
            contract.ERROR_NOT_SUPPORTED,
            "这个版本还不能打开应用列表",
            "ShowLauncher: 启动器尚未实现（M3 第 4 步）；"
            "ShellState.launcher_available=False",
            log="ShowLauncher -> NotSupported（启动器未实现，M3 第 4 步）")
""",
        """    if not state.launcher_available:
        return success("MUTANT: 假装启动器已经显示了",
                       log="ShowLauncher -> ok（MUTANT 假成功）",
                       signal=("LauncherVisibleChanged", True))
""",
    ),
    (
        "M2 内省 XML 删掉一个方法（ShowLauncher）",
        CONTRACT,
        '    <method name="ShowLauncher"/>\n',
        '',
    ),
    (
        "M3 错误名从 NotSupported 改成编造的 NotAvailable",
        CONTRACT,
        'ERROR_NOT_SUPPORTED = "os.ming.Error.NotSupported"',
        'ERROR_NOT_SUPPORTED = "os.ming.Error.NotAvailable"',
    ),
    (
        "M4 ShowOSD 的 NotSupported 改成『假装画出来了』",
        MODEL,
        """    if not state.osd_available:
        return failure(
            contract.ERROR_NOT_SUPPORTED,
            "这个版本还不能显示屏幕提示",
            "ShowOSD: OSD 层尚未实现（M3 第 4/5 步，osd.py 仍是骨架）；"
            "ShellState.osd_available=False",
            log="ShowOSD -> NotSupported（kind=%r 合法，但 OSD 未实现）"
                % kind)
""",
        """    if not state.osd_available:
        return success("MUTANT: 假装 OSD 画出来了",
                       log="ShowOSD -> ok（MUTANT 假成功）")
""",
    ),
    (
        "M5 全屏抑制改成『返回 ok 且真的动窗口』（effect=True）",
        MODEL,
        """            log="SetDockVisible -> ok（全屏抑制：意图=%s，实际仍=%s，不发信号）"
                % (visible, visibility.visible),
            effect=False)""",
        """            log="SetDockVisible -> ok（MUTANT 全屏也照做）"
                % (visible, visibility.visible))""",
    ),
    (
        "M6 隐藏时把『先清 strut 再 unmap』改成『先 unmap 再清 strut』",
        DOCK,
        """        if not visible:
            self._clear_strut()
            if self._display is not None and self._lib is not None:
                try:
                    self._lib.XFlush(self._display)
                except Exception:            # noqa: BLE001
                    pass
        try:
            self.window.set_visible(visible)""",
        """        try:
            self.window.set_visible(visible)      # MUTANT: 先 unmap
        except Exception as exc:             # noqa: BLE001 - 不能因此崩外壳
            _log("warning: dock set_visible(%s) 失败: %s" % (visible, exc))
            return False
        if not visible:
            self._clear_strut()                   # MUTANT: 后清 strut
            if self._display is not None and self._lib is not None:
                try:
                    self._lib.XFlush(self._display)
                except Exception:            # noqa: BLE001
                    pass
        try:
            pass""",
    ),
]

# 每个变异都要跑这些文件（策略层 + 协议层各能抓到不同的变异）
TEST_TARGETS = ("test_shell1_logic", "test_shell1_service",
                "test_dock_render")


def run_tests():
    """跑两个测试文件。

    ⚠ 必须设 PYTHONDONTWRITEBYTECODE=1：变异与还原发生在同一秒内，
    .pyc 的 mtime 校验因此认为缓存**仍然有效**，还原后 python 会继续读
    **变异后的字节码** —— 表现为"后面的变异莫名其妙多出一堆失败用例"
    （实测：M3 的变异污染了 M4/M5 的失败清单）。关掉写字节码是最省事的解法，
    比"删 __pycache__"可靠（不会误删别人的缓存，也不需要 os.walk）。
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
    只删 __pycache__ 会漏掉它（实测：还原后仍读到变异后的字节码，导致
    后面每个变异都"多出一堆失败用例"，把变异测试变成假通过）。
    两处都清；清不掉不致命（-B + PYTHONDONTWRITEBYTECODE 已经挡住了写入）。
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
    for path in (MODEL, CONTRACT, DOCK):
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
    for path in (MODEL, CONTRACT, DOCK):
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
