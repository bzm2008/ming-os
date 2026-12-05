# 职责：desktop/ 集成测试的共享 fixture —— 起一个一次性的 Xvfb :99 作为
#       所有需要 X server 的用例的底座，结束时销毁。
# 契约：docs/build/desktop-build.md（验证命令清单）
# 状态：skeleton（fixture 已写，但没有任何用例使用它）
# 负责人：desktop 平台组（测试）

import os
import shutil
import subprocess

import pytest

DISPLAY = ":99"


@pytest.fixture(scope="session")
def xvfb():
    """起一个 1920x1080x24 的 Xvfb，返回 DISPLAY 字符串。"""
    if shutil.which("Xvfb") is None:
        pytest.skip("Xvfb 未安装（构建机上是 xvfb 包）")
    proc = subprocess.Popen(
        ["Xvfb", DISPLAY, "-screen", "0", "1920x1080x24", "-nolisten", "tcp"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        # TODO：轮询 /tmp/.X11-unix/X99 出现，而不是固定 sleep
        os.environ["DISPLAY"] = DISPLAY
        yield DISPLAY
    finally:
        proc.terminate()
        proc.wait(timeout=10)
