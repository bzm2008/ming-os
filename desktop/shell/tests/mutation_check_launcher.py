#!/usr/bin/env python3
"""变异测试：把启动器的四处关键约束改错，确认有用例 FAIL。

用法（在仓库根跑）：
    python3 desktop/shell/tests/mutation_check_launcher.py

每个变异：备份 → 打补丁 → 跑启动器三套测试 → 期望非 0 → 还原 → 再跑确认全绿。
任何一步失败都以非 0 退出（自备份 / 自还原，绝不留下变异副本）。

**本脚本存在的唯一理由**：证明 M3 第 4 步的三条硬约束被测试真的钉住了 ——
  ① `launcher_available` 必须是**运行时真实探测**，改成恒 True 必须被抓
  ② `NoDisplay` 过滤不能被顺手删掉
  ③ Toggle 的可见性状态机不能被改成"总是打开"
  ④ 500 ms 去抖（契约 §1.3 第 150 行）不能被删掉

照 mutation_check_shell.py（Shell1 那一套）的范式写；不写死路径
（相对本文件定位仓库根）。
"""
import os
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
SHELL_DIR = os.path.dirname(HERE)
REPO = os.path.dirname(os.path.dirname(SHELL_DIR))

MODEL = os.path.join(SHELL_DIR, "ming_shell", "launcher_model.py")
APP_GTK = os.path.join(SHELL_DIR, "ming_shell", "app_gtk.py")
SHELL_MODEL = os.path.join(SHELL_DIR, "ming_shell", "shell_model.py")

TARGETS = (MODEL, APP_GTK, SHELL_MODEL)

# (名字, 目标文件, 原文, 变异后的文本)
MUTATIONS = [
    (
        "M1 launcher_available 改成**恒 True**（不再探测 UI 是否建成）",
        APP_GTK,
        """        # 能力位 = **探测结果**（不是"我们写了这个类"）。
        self._state.launcher_available = built""",
        """        # MUTANT: 恒 True（不探测 UI 是否真的建成）
        self._state.launcher_available = True""",
    ),
    (
        "M2 去掉 NoDisplay 过滤",
        MODEL,
        """    if entry.no_display:
        return False, "NoDisplay=true"
""",
        """    # MUTANT: 不过滤 NoDisplay
""",
    ),
    (
        "M3 toggle 状态机改成『总是打开』",
        MODEL,
        """        self.last_toggle_ms = now_ms
        if self.visible:
            self.visible = False
            return True, False
        self.visible = True
        return True, False""",
        """        self.last_toggle_ms = now_ms
        self.visible = True          # MUTANT: 永远打开，从不关闭
        return True, False""",
    ),
    (
        "M4 删掉 §1.3 的 500 ms 去抖",
        MODEL,
        """    if last_ms is None or now_ms is None:
        return False
    elapsed = int(now_ms) - int(last_ms)
    return 0 <= elapsed < TOGGLE_DEBOUNCE_MS""",
        """    return False    # MUTANT: 不去抖（长按 Win 会疯狂闪烁）""",
    ),
]

# 每个变异都要跑这三套（策略层 / 呈现层 / 接线层各能抓到不同的变异）
TEST_TARGETS = ("test_launcher_model", "test_launcher_render",
                "test_launcher_service")


def run_tests():
    """跑三套启动器测试。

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
