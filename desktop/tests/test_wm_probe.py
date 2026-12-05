# 职责：验证 ming-wm 探针的契约行为（退出码 + 输出格式）。这是 skeleton 阶段
#       唯一"能跑绿"的集成测试，用来证明 desktop/tests 的 pytest + Xvfb 链路是通的。
# 契约：docs/build/desktop-build.md（退出码表格）
#       desktop/wm/include/ming-wm.h（MING_WM_EXIT_* 枚举）
# 状态：skeleton（依赖构建产物，未在 CI 里启用）
# 负责人：desktop 平台组（测试）

import os
import subprocess

import pytest

EXIT_OK = 0
EXIT_NO_DISPLAY = 2
EXIT_NO_PROPERTY = 4


@pytest.fixture(scope="module")
def probe():
    """定位构建出来的 ming-wm 探针。"""
    path = os.environ.get("MING_WM_BIN", "build-desktop/wm/ming-wm")
    if not os.path.isfile(path):
        pytest.skip(f"ming-wm 未构建：{path}（先跑 docs/build/desktop-build.md 的构建命令）")
    return path


def test_no_display_exits_2(probe):
    env = dict(os.environ)
    env.pop("DISPLAY", None)
    result = subprocess.run([probe, "--display", ":65535"], env=env,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, timeout=30)
    assert result.returncode == EXIT_NO_DISPLAY


def test_version_exits_0(probe):
    result = subprocess.run([probe, "--version"], stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, timeout=30)
    assert result.returncode == EXIT_OK
    assert result.stdout.startswith("ming-wm ")


def test_probe_against_xvfb(probe, xvfb):
    # Xvfb 刚起来时没有任何 EWMH 客户端，_NET_SUPPORTED atom 尚不存在 → exit 4。
    result = subprocess.run([probe], stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, timeout=30,
                            env={**os.environ, "DISPLAY": xvfb})
    assert result.returncode in (EXIT_OK, EXIT_NO_PROPERTY)
    assert "screen=" in result.stdout
