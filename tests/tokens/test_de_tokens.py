"""`discover -s tests/tokens` 的入口转发模块。

为什么存在这个文件：
  * 契约 §5.11 明文规定测试文件名是 **`tests/test_de_tokens.py`**（放在 `tests/` 根），
    该文件因此会被主套件 `discover -s tests` 递归发现（主套件 1702 → 1738）。
  * 但快照数据在 `tests/tokens/snapshots/`，而 `tests/tokens/` 与 `tests/desktop/`、
    `tests/ota/` 一样**故意没有 `__init__.py`** —— 主套件不会递归进这个目录，
    所以这里的转发模块不会造成用例重复计数。

它只做一件事：按**路径**加载 `tests/test_de_tokens.py`（不能 `import test_de_tokens`，
因为本模块同名，会命中自己），再把其中的 TestCase 重新导出，使
`python3 -m unittest discover -s tests/tokens -v` 也能跑同一套 36 个用例。
真正的断言与快照逻辑全在 `tests/test_de_tokens.py`，本文件不含任何测试逻辑。
"""

import importlib.util
import pathlib
import sys

_REAL = pathlib.Path(__file__).resolve().parents[1] / "test_de_tokens.py"

# 真实实现依赖 desktop/lib 在 sys.path 上；它自己会处理，这里只需避免同名遮蔽。
_spec = importlib.util.spec_from_file_location("_de_tokens_impl", _REAL)
_impl = importlib.util.module_from_spec(_spec)
sys.modules["_de_tokens_impl"] = _impl
_spec.loader.exec_module(_impl)

from _de_tokens_impl import (  # noqa: E402,F401
    ContractAccentTests,
    ContractCareModeTests,
    DeterminismTests,
    KnownContractDeviationsTests,
    TokenCompletenessTests,
    TokenSnapshotTests,
)

__all__ = [
    "ContractAccentTests",
    "ContractCareModeTests",
    "DeterminismTests",
    "KnownContractDeviationsTests",
    "TokenCompletenessTests",
    "TokenSnapshotTests",
]
