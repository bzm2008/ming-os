#!/usr/bin/env python3
"""变异测试：把 notify_model 的三处关键策略改错，确认有用例 FAIL。

用法（在仓库根跑）：
    python3 desktop/shell/tests/mutation_check.py

每个变异：备份 → 打补丁 → 跑 test_notify → 期望非 0 → 还原 → 再跑确认全绿。
任何一步失败都以非 0 退出。**不写死路径**（相对本文件定位仓库根）。
"""
import os
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
SHELL_DIR = os.path.dirname(HERE)
REPO = os.path.dirname(os.path.dirname(SHELL_DIR))
TARGET = os.path.join(SHELL_DIR, "ming_shell", "notify_model.py")

# (名字, 原文, 变异后的文本, 期望看到失败的用例关键词)
MUTATIONS = [
    (
        "M1 replaces_id 的替换改成『总是新增』",
        """        if replaces_id:
            existing = self.get(replaces_id)
            if existing is not None:
                return self._refresh(existing, app, title, cleaned_body,
                                     app_icon, urgency, normalized, actions,
                                     timeout_ms, moment, REASON_REPLACED)
""",
        """        if False:      # MUTANT: 忽略 replaces_id，永远新建
            existing = self.get(replaces_id)
            if existing is not None:
                return self._refresh(existing, app, title, cleaned_body,
                                     app_icon, urgency, normalized, actions,
                                     timeout_ms, moment, REASON_REPLACED)
""",
        "ReplacesIdTest",
    ),
    (
        "M2 历史淘汰改成『淘汰最新』",
        """        while len(self.history) > self.history_size:
            oldest = self.history.pop(0)""",
        """        while len(self.history) > self.history_size:
            oldest = self.history.pop()   # MUTANT: 淘汰最新""",
        "HistoryCapacityTest",
    ),
    (
        "M3 去掉 DND 检查",
        """        if self.is_dnd_active() and urgency < URGENCY_CRITICAL:
            return REASON_DND""",
        """        if False:      # MUTANT: DND 检查被去掉
            return REASON_DND""",
        "DndTest",
    ),
]


def run_tests():
    return subprocess.run(
        [sys.executable, "-m", "unittest", "test_notify", "-v"],
        cwd=HERE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True)


def main():
    if not os.path.exists(TARGET):
        print("找不到 %s" % TARGET)
        return 2

    baseline = run_tests()
    if baseline.returncode != 0:
        print("基线不绿，先修测试：\n" + baseline.stderr[-2000:])
        return 2
    print("基线：%s" % baseline.stderr.strip().splitlines()[-1])

    failures = 0
    backup = TARGET + ".mutation-backup"
    shutil.copy2(TARGET, backup)
    try:
        for name, original, mutated, expect in MUTATIONS:
            with open(TARGET, "r", encoding="utf-8") as handle:
                text = handle.read()
            if original not in text:
                print("❌ %s：锚点文本没找到，变异无效" % name)
                failures += 1
                continue
            with open(TARGET, "w", encoding="utf-8") as handle:
                handle.write(text.replace(original, mutated, 1))

            result = run_tests()
            failed_names = [line.split(" ")[1].split("(")[0]
                            for line in result.stderr.splitlines()
                            if line.startswith(("FAIL:", "ERROR:"))]
            matched = [n for n in failed_names if expect in
                       "".join(failed_names)]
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

            with open(TARGET, "w", encoding="utf-8") as handle:
                handle.write(text)
    finally:
        shutil.copy2(backup, TARGET)
        os.unlink(backup)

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
