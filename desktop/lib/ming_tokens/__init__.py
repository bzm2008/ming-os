"""ming-tokens-gen —— 设计令牌生成器（契约 §5 的可执行实现）。

权威来源：docs/design/ming-desktop-config-schema.md §5（652–997 行）。
本包**不**发明任何视觉常量；所有数值都是契约 §5 的逐行转写，
每个常量表上方标注了契约行号，改值必须先改契约。

公共入口：
    from ming_tokens import generate, render_css, render_json
"""

from .gen import (
    CARE_OVERRIDES,
    TOKENS,
    build_tokens,
    dump_json,
    generate,
    render_css,
    render_json,
)
from .settings import Settings, load_settings, settings_from_dict

__all__ = [
    "build_tokens",
    "generate",
    "render_css",
    "render_json",
    "dump_json",
    "TOKENS",
    "CARE_OVERRIDES",
    "Settings",
    "load_settings",
    "settings_from_dict",
]

__version__ = "0.1.0"
