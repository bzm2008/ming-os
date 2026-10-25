"""settings.json 的读取与归一化（只读，绝不写回）。

职责边界：本模块**只**负责把 `~/.config/ming/settings.json` 里与令牌相关的
少数键读出来并补齐默认值。它不实现 settings 的 schema 校验、不做迁移、
不写文件 —— 那是 `ming-session` / 设置应用（M3/M5）的职责。

契约来源：docs/design/ming-desktop-config-schema.md
  - `appearance.*` 见 95–112 行（§2 外观）
  - `care.*`       见 262–275 行（§2 关怀模式）
"""

from __future__ import annotations

import json
import os
import pathlib
from dataclasses import dataclass, field
from typing import Any, Dict, Optional

# 契约 §2 默认值（95–112、262–275 行）
DEFAULTS: Dict[str, Any] = {
    "appearance.theme": "auto",
    "appearance.accent": "teal",
    "appearance.accent_custom": "",
    "appearance.font_size": 14,
    "appearance.corner_radius": 10,
    "appearance.transparency": True,
    "appearance.shadows": True,
    "appearance.animations": True,
    "appearance.dark": False,
    "care.enabled": False,
    "care.icon_scale": 1.25,
    "care.text_scale": 1.25,
    "care.contrast": "high",
    "care.motion": "reduced",
    "care.cursor_scale": 1.5,
    "care.larger_hit_targets": True,
    "care.show_labels": True,
}

ACCENTS = ("teal", "blue", "green", "purple", "orange", "red", "custom")
CONTRASTS = ("normal", "high", "maximum")
MOTIONS = ("normal", "reduced", "none")


@dataclass(frozen=True)
class Settings:
    """生成器真正消费的那一小撮设置。字段顺序即快照顺序（确定性）。"""

    accent: str = "teal"
    accent_custom: str = ""
    dark: bool = False
    theme_raw: str = "auto"
    font_size: int = 14
    corner_radius: int = 10
    transparency: bool = True
    shadows: bool = True
    animations: bool = True
    care_enabled: bool = False
    care_text_scale: float = 1.25
    care_icon_scale: float = 1.25
    care_contrast: str = "high"
    care_motion: str = "reduced"
    care_cursor_scale: float = 1.5
    care_larger_hit_targets: bool = True
    care_show_labels: bool = True
    warnings: tuple = field(default_factory=tuple)

    def as_dict(self) -> Dict[str, Any]:
        return {
            "accent": self.accent,
            "accent_custom": self.accent_custom,
            "dark": self.dark,
            "theme_raw": self.theme_raw,
            "font_size": self.font_size,
            "corner_radius": self.corner_radius,
            "transparency": self.transparency,
            "shadows": self.shadows,
            "animations": self.animations,
            "care_enabled": self.care_enabled,
            "care_text_scale": self.care_text_scale,
            "care_icon_scale": self.care_icon_scale,
            "care_contrast": self.care_contrast,
            "care_motion": self.care_motion,
            "care_cursor_scale": self.care_cursor_scale,
            "care_larger_hit_targets": self.care_larger_hit_targets,
            "care_show_labels": self.care_show_labels,
            "warnings": list(self.warnings),
        }


def _dig(raw: Dict[str, Any], dotted: str, default: Any) -> Any:
    node: Any = raw
    for part in dotted.split("."):
        if not isinstance(node, dict) or part not in node:
            return default
        node = node[part]
    return node


def _as_bool(value: Any, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    return default


def _as_int(value: Any, default: int, lo: int, hi: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        return default
    return max(lo, min(hi, value))


def _as_float(value: Any, default: float, lo: float, hi: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return default
    return max(lo, min(hi, float(value)))


def load_settings(path: Optional[str] = None) -> Settings:
    """读 settings.json。文件缺失/损坏一律退回默认值并记 warning（不崩）。"""
    warnings = []
    raw: Dict[str, Any] = {}

    if path is None:
        path = os.path.expanduser("~/.config/ming/settings.json")

    try:
        with open(path, "r", encoding="utf-8") as handle:
            loaded = json.load(handle)
        if isinstance(loaded, dict):
            raw = loaded
        else:
            warnings.append("settings.json 顶层不是对象，已忽略")
    except FileNotFoundError:
        warnings.append("settings.json 不存在，使用契约默认值")
    except (OSError, ValueError) as exc:
        warnings.append("settings.json 读取失败（%s），使用契约默认值" % exc)

    return settings_from_dict(raw, warnings)


def settings_from_dict(raw: Any, warnings: Optional[list] = None) -> Settings:
    """把 settings.json 的原始 dict 归一化为 Settings（`build_tokens(dict)` 用）。

    与 `load_settings` 共用同一套归一化逻辑，保证"从文件读"与"从 dict 来"
    得到完全一致的 Settings —— 否则快照测试与实际运行会漂移。
    """
    warnings = list(warnings or [])
    if not isinstance(raw, dict):
        if raw is not None:
            warnings.append("settings 顶层不是对象，已忽略")
        raw = {}

    theme_raw = _dig(raw, "appearance.theme", DEFAULTS["appearance.theme"])
    if theme_raw not in ("light", "dark", "auto"):
        warnings.append("appearance.theme=%r 非法，回退 auto" % (theme_raw,))
        theme_raw = "auto"

    # theme 是权威；`appearance.dark` 是给 theme=auto 用的布尔快捷方式。
    dark_flag = _as_bool(
        _dig(raw, "appearance.dark", DEFAULTS["appearance.dark"]), False
    )
    if theme_raw == "dark":
        dark = True
    elif theme_raw == "light":
        dark = False
    else:
        # theme=auto 的解析（18:00–06:00 或环境光）由 ming-session 负责；
        # 生成器必须保持纯函数，因此只认调用方给出的布尔值。
        dark = dark_flag

    accent = _dig(raw, "appearance.accent", DEFAULTS["appearance.accent"])
    if accent not in ACCENTS:
        warnings.append("appearance.accent=%r 非法，回退 teal" % (accent,))
        accent = "teal"

    contrast = _dig(raw, "care.contrast", DEFAULTS["care.contrast"])
    if contrast not in CONTRASTS:
        warnings.append("care.contrast=%r 非法，回退 high" % (contrast,))
        contrast = "high"

    motion = _dig(raw, "care.motion", DEFAULTS["care.motion"])
    if motion not in MOTIONS:
        warnings.append("care.motion=%r 非法，回退 reduced" % (motion,))
        motion = "reduced"

    return Settings(
        accent=accent,
        accent_custom=str(_dig(raw, "appearance.accent_custom", "") or ""),
        dark=dark,
        theme_raw=theme_raw,
        font_size=_as_int(
            _dig(raw, "appearance.font_size", DEFAULTS["appearance.font_size"]), 14, 10, 24
        ),
        corner_radius=_as_int(
            _dig(raw, "appearance.corner_radius", DEFAULTS["appearance.corner_radius"]), 10, 0, 24
        ),
        transparency=_as_bool(
            _dig(raw, "appearance.transparency", DEFAULTS["appearance.transparency"]), True
        ),
        shadows=_as_bool(_dig(raw, "appearance.shadows", True), True),
        animations=_as_bool(_dig(raw, "appearance.animations", True), True),
        care_enabled=_as_bool(_dig(raw, "care.enabled", False), False),
        care_text_scale=_as_float(
            _dig(raw, "care.text_scale", DEFAULTS["care.text_scale"]), 1.25, 1.0, 2.0
        ),
        care_icon_scale=_as_float(
            _dig(raw, "care.icon_scale", DEFAULTS["care.icon_scale"]), 1.25, 1.0, 1.6
        ),
        care_contrast=contrast,
        care_motion=motion,
        care_cursor_scale=_as_float(
            _dig(raw, "care.cursor_scale", DEFAULTS["care.cursor_scale"]), 1.5, 1.0, 2.0
        ),
        care_larger_hit_targets=_as_bool(
            _dig(raw, "care.larger_hit_targets", True), True
        ),
        care_show_labels=_as_bool(_dig(raw, "care.show_labels", True), True),
        warnings=tuple(warnings),
    )


def default_settings_path() -> pathlib.Path:
    return pathlib.Path(os.path.expanduser("~/.config/ming/settings.json"))


def default_out_dir() -> pathlib.Path:
    return pathlib.Path(os.path.expanduser("~/.cache/ming"))
