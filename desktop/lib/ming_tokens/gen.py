"""生成器核心 —— settings → 令牌表 → CSS / JSON（契约 §5 的可执行实现）。

**唯一权威**：docs/design/ming-desktop-config-schema.md §5（652–997 行）。
数值全部来自 `tokens.py` 的常量表（契约逐行转写）；本文件只负责**组装与覆盖**，
不发明任何视觉常量。要改值 → 先改契约，再改 `tokens.py`。

三个产物的关系（契约 §5.9 规则 7：同一次生成、内容同源）：

    build_tokens(settings) -> {
        "css":        tokens.css 的完整文本,
        "json":       tokens.json 的扁平 dict,
        "gtk414_css": tokens-gtk414.css（GTK < 4.16 回退层，实测必需）,
        "gtk3_css":   tokens-gtk3.css（契约 §5.9 规则 9 兼容层）,
        "tokens":     98 个 CSS 令牌 + 4 个非 CSS 令牌的解析后取值,
        "changes":    关怀模式/对比度档实际改变的令牌（before → after）,
        "gaps":       契约未给出、因此**故意不实现**的覆盖（不发明数值）,
        "warnings":   settings 归一化过程中的告警,
    }

设计取舍（与契约 §5.9 规则的偏差，逐条说明理由）：

1. `:root` 里放的是**解析后的当前状态**（dark / care 已生效），而不是永远浅色 +
   只靠类切换。理由：契约 §5.1 说 GTK4 应用 `load_from_path(tokens.css)`，
   绝大多数消费方只加载文件、不加类；若 `:root` 永远是浅色，深色主题会失效。
   同时**照旧**输出 `.ming-theme-dark` 与 `.ming-care` 两个类块（契约 §5.9 规则
   3、4 的运行时切换语义），两者内容一致，因此"加不加类"都得到同一结果。
2. `@define-color` 兼容层（契约 §5.9 规则 9）**不写进** tokens.css，而是写到
   同目录的 `tokens-gtk3.css`。理由：`@define-color` 是 GTK3 语法，GTK4 的
   `GtkCssProvider` 会把它当解析错误 —— 契约 §5.1（GTK4 加载 tokens.css）与
   规则 9（GTK3 兼容层写在同一文件末尾）互相矛盾，此处以主消费方 GTK4 为准，
   兼容层另存一文件，GTK3 组件显式加载即可。
3. `care.motion != "normal"` 只在 `care.enabled` 时生效（契约 §5.7 未写明前置
   条件）。否则 `care.motion` 的默认值 `reduced` 会让**所有**用户的所有动画归零。
4. **GTK 版本前提（实测）**：`:root` 与 `--ming-*` 自定义属性需要 GTK ≥ 4.16
   （GTK 官方文档明确写"Starting with 4.16 … Older GTK builds (e.g., 4.14) do
   not support that"；本机 gpuhome 的 4.14.5 实测两者都报解析错误）。因此额外
   产出 `tokens-gtk414.css` 供 4.14 机器兜底，主产物 `tokens.css` 保持契约形态。
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional, Tuple, Union

from . import tokens as T
from .settings import Settings, load_settings

GENERATOR_NAME = "ming-tokens-gen"
GENERATOR_VERSION = "0.1.0"
CONTRACT = T.CONTRACT
CONTRACT_SECTION = T.CONTRACT_SECTION

# 非 CSS 令牌（契约 §5.10 962–965）：不进 tokens.css，只进 tokens.json。
NON_CSS_KEYS = ("cursor_size", "notification_timeout", "double_click_speed", "show_labels")


# ---------------------------------------------------------------------------
# 数值工具
# ---------------------------------------------------------------------------
def _parse_px(value: str) -> Optional[int]:
    """`"12px"` → 12；`"0"` → 0；无法解析 → None。"""
    text = str(value).strip()
    if text.endswith("px"):
        text = text[:-2]
    try:
        return int(round(float(text)))
    except (TypeError, ValueError):
        return None


def _px(value: int) -> str:
    return "%dpx" % value


def _round_half_up(value: float) -> int:
    """契约 §5.10 的 `round()` 按"四舍五入"理解（Python 的 round 是银行家舍入）。

    反例：`line-height-caption` 基准 16 × 1.25 = 20.0（无歧义），但
    16→22.5 这类 .5 结尾的值用银行家舍入会得到 22，与契约"放大"的意图相反。
    """
    return int(math.floor(value + 0.5))


def _clamp(value: int, lo: int, hi: int) -> int:
    return max(lo, min(hi, value))


# ---------------------------------------------------------------------------
# 关怀模式上下文：覆盖规则需要的所有外部输入（倍率/开关），显式传递、无全局态
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class CareContext:
    text_scale: float = 1.25      # care.text_scale（契约 262–275，默认 1.25）
    icon_scale: float = 1.25      # care.icon_scale（默认 1.25）
    cursor_scale: float = 1.5     # care.cursor_scale（默认 1.5）
    font_ratio: float = 1.0       # appearance.font_size / 14（契约 §5.4 782）
    motion: str = "reduced"       # care.motion：normal / reduced / none（契约 953）
    contrast: str = "high"        # care.contrast：normal / high / maximum（契约 967–976）
    show_labels: bool = True      # care.show_labels（契约 965）
    dark: bool = False            # 深色主题下契约未给关怀颜色 → 跳过颜色覆盖


# 覆盖规则签名：(令牌名, 基准值, 上下文) -> 新值
OverrideRule = Callable[[str, Any, CareContext], Any]


# ---------------------------------------------------------------------------
# 覆盖规则实现（每个函数只做契约写明的那一件事）
# ---------------------------------------------------------------------------
def _care_font_size(name: str, base: Any, ctx: CareContext) -> str:
    """契约 §5.10 930–936 + §5.4 782：round(基准 × care.text_scale × font_size/14)，限 10–48。"""
    raw = T.FONT_SCALE[name][0]
    scaled = _round_half_up(raw * ctx.text_scale * ctx.font_ratio)
    return _px(_clamp(scaled, T.FONT_SIZE_MIN_PX, T.FONT_SIZE_MAX_PX))


def _care_line_height(name: str, base: Any, ctx: CareContext) -> str:
    """契约 §5.10 937 + §5.4 782：行高与字号**同倍率**，禁止只放大字号。"""
    font_name = "font-size-" + name[len("line-height-"):]
    raw = T.FONT_SCALE[font_name][1]
    return _px(_round_half_up(raw * ctx.text_scale * ctx.font_ratio))


def _care_icon(name: str, base: Any, ctx: CareContext) -> str:
    """契约 §5.10 938–942：×care.icon_scale。"""
    raw = _parse_px(T.SIZE[name]) or 0
    return _px(_round_half_up(raw * ctx.icon_scale))


def _care_control_floor(name: str, base: Any, ctx: CareContext) -> str:
    """契约 §5.10 943–944：max(基准 × icon_scale, 冻结下限 44/52)。"""
    raw = _parse_px(T.SIZE[name]) or 0
    floor = T.CARE_CONTROL_FLOOR_PX[name]
    return _px(max(_round_half_up(raw * ctx.icon_scale), floor))


def _care_hit_target(name: str, base: Any, ctx: CareContext) -> str:
    """契约 §5.10 945：+4px（44 → 48），保证 ≥48×48 命中区。"""
    raw = _parse_px(T.SIZE[name]) or 0
    return _px(raw + T.CARE_HIT_TARGET_ADD_PX)


def _care_focus_ring(name: str, base: Any, ctx: CareContext) -> str:
    """契约 §5.10 946：+1px（2 → 3）。"""
    raw = _parse_px(T.SIZE[name]) or 0
    return _px(raw + T.CARE_FOCUS_RING_ADD_PX)


def _care_space(name: str, base: Any, ctx: CareContext) -> str:
    """契约 §5.10 947–950：space-1…space-4 各 +2px；space-5 及以上不变（951）。"""
    raw = _parse_px(T.SPACE[name]) or 0
    return _px(raw + T.CARE_SPACE_BUMP_PX)


def _care_border_width(name: str, base: Any, ctx: CareContext) -> str:
    """契约 §5.10 952：×2（1 → 2），轮廓更清楚。"""
    raw = _parse_px(T.BORDER_WIDTH[name]) or 0
    return _px(raw * T.CARE_BORDER_MULTIPLIER)


def _care_duration(name: str, base: Any, ctx: CareContext) -> str:
    """契约 §5.10 953：care.motion != normal 时全部归零（保留令牌名，值为 0）。"""
    if ctx.motion != "normal":
        return "0ms"
    return str(base)


def _care_cursor(name: str, base: Any, ctx: CareContext) -> int:
    """契约 §5.10 962：×care.cursor_scale（24 → 36）。"""
    return _round_half_up(int(base) * ctx.cursor_scale)


def _care_notification(name: str, base: Any, ctx: CareContext) -> int:
    """契约 §5.10 963：×1.6（5000 → 8000），阅读更慢。"""
    return _round_half_up(int(base) * 1.6)


def _care_double_click(name: str, base: Any, ctx: CareContext) -> int:
    """契约 §5.10 964：×1.5（400 → 600）。"""
    return _round_half_up(int(base) * 1.5)


def _care_show_labels(name: str, base: Any, ctx: CareContext) -> bool:
    """契约 §5.10 965：dock 标签从不显示改为显示（受 care.show_labels 控制）。"""
    return bool(ctx.show_labels)


# ---------------------------------------------------------------------------
# 关怀模式覆盖表（契约 §5.10，924–965 行）—— 显式列出，逐条标契约行号
#
# 值有两种形态：
#   str    —— 契约直接给定的目标值（照抄，不换算）
#   callable —— 契约给的**规则**（倍率/加法/取 max），需要倍率才能算出目标值
# ---------------------------------------------------------------------------
CARE_OVERRIDES: Dict[str, Union[str, OverrideRule]] = {
    # --- 字号：§5.10 930–936，×care.text_scale，round()（基准 §5.4 772–780）------
    "font-size-caption": _care_font_size,       # 932：11 → 14
    "font-size-small": _care_font_size,         # 931：12 → 15
    "font-size-body": _care_font_size,          # 930：14 → 18
    "font-size-body-strong": _care_font_size,   # 930 同档（14px，必须与 body 同步）
    "font-size-subtitle": _care_font_size,      # 933：16 → 20
    "font-size-title": _care_font_size,         # 934：20 → 25
    "font-size-headline": _care_font_size,      # 935：24 → 30
    "font-size-display": _care_font_size,       # 936：32 → 40
    "font-size-mono": _care_font_size,          # 930 同档（13px，跟随正文）
    # --- 行高：§5.10 937，与字号同倍率 ------------------------------------------
    "line-height-caption": _care_line_height,     # 937（基准 16px）
    "line-height-small": _care_line_height,       # 937（基准 18px）
    "line-height-body": _care_line_height,        # 937（基准 20px → 25px，§5.9 示例）
    "line-height-body-strong": _care_line_height, # 937（基准 20px）
    "line-height-subtitle": _care_line_height,    # 937（基准 24px）
    "line-height-title": _care_line_height,       # 937（基准 28px）
    "line-height-headline": _care_line_height,    # 937（基准 32px）
    "line-height-display": _care_line_height,     # 937（基准 40px）
    "line-height-mono": _care_line_height,        # 937（基准 19px）
    # --- 图标与 dock 项：§5.10 938–942，×care.icon_scale ------------------------
    "size-icon-sm": _care_icon,        # 938：16 → 20
    "size-icon-md": _care_icon,        # 939：24 → 30
    "size-icon-lg": _care_icon,        # 940：32 → 40
    "size-icon-xl": _care_icon,        # 941：48 → 60
    "size-dock-item": _care_icon,      # 942：48 → 60
    # --- 控件高度：§5.10 943–944，max(基准×scale, 冻结下限) ----------------------
    "size-control-height": _care_control_floor,     # 943：32 → max(40, 44) = 44
    "size-control-height-lg": _care_control_floor,  # 944：40 → max(50, 52) = 52
    # --- 命中区 / 焦点环：§5.10 945–946，加法 --------------------------------
    "size-hit-target-min": _care_hit_target,   # 945：44 → 48（+4px）
    "size-focus-ring": _care_focus_ring,       # 946：2 → 3（+1px）
    # --- 间距：§5.10 947–950，+2px；space-5 及以上不动（951） -------------------
    "space-1": _care_space,    # 947：4 → 6
    "space-2": _care_space,    # 948：8 → 10
    "space-3": _care_space,    # 949：12 → 14
    "space-4": _care_space,    # 950：16 → 18
    # --- 边框：§5.10 952，×2 -------------------------------------------------
    "border-width": _care_border_width,   # 952：1 → 2
    # --- 动画：§5.10 953，care.motion != normal → 0ms -------------------------
    "duration-instant": _care_duration,   # 953
    "duration-fast": _care_duration,      # 953：120 → 0
    "duration-base": _care_duration,      # 953：180 → 0
    "duration-slow": _care_duration,      # 953：260 → 0
    "duration-slower": _care_duration,    # 953：400 → 0
    # --- 透明度：§5.10 954–955，契约直接给定目标值 -----------------------------
    "opacity-disabled": "0.60",   # 954：0.45 → 0.60（禁用态也要看得见）
    "opacity-muted": "0.85",      # 955：0.70 → 0.85（次要文字更清楚）
    # --- 颜色：§5.10 956–961，契约只给**浅色**目标值 ----------------------------
    "color-text": "#0E1412",        # 956：加深（对比度档 high）
    "color-text-muted": "#3D4A45",  # 957
    "color-border": "#9FB5AC",      # 958
    "color-focus": "#0F8F78",       # 959（对白底 ≥ 4.5:1）
    "color-danger": "#A32525",      # 960
    "color-success": "#1C6E50",     # 961
    # --- 非 CSS 令牌：§5.10 962–965（只进 tokens.json） ------------------------
    "cursor_size": _care_cursor,                 # 962：24 → 36（×care.cursor_scale）
    "notification_timeout": _care_notification,  # 963：5000 → 8000（×1.6）
    "double_click_speed": _care_double_click,    # 964：400 → 600（×1.5）
    "show_labels": _care_show_labels,            # 965：False → True
}

# 契约 §5.10 没有给 radius 任何覆盖规则 → 圆角在关怀模式下**不变**。
# 这里显式记一条 gap，防止后来者以为"忘了做"。
CARE_RADIUS_GAP = "契约 §5.10（924–965）未规定 radius 在关怀模式下的变化，故不覆盖"

# ---------------------------------------------------------------------------
# 对比度档位（契约 §5.10 967–976）。只实现契约直接给定、且不需要发明数值的部分：
#   high    —— 禁用 transparency 的**效果**：dock/顶栏改不透明（972）
#   maximum —— 上述 + 纯黑文字 / 纯白底 + 移除阴影 + 边框 3px（974–976）
# 深色主题下契约没有给对应值（"纯白底"在深色下无意义）→ 记 gap，跳过。
# 不透明值取自契约 §5.2 已有的 surface 色（浅 #FFFFFF / 深 #1A2421），非新造值。
# ---------------------------------------------------------------------------
CONTRAST_OVERRIDES: Dict[str, Dict[str, str]] = {
    # 972：high 加深正文与边框（已由 956–958 覆盖）+ 禁用 transparency
    "high": {
        "color-dock-bg": "#FFFFFF",
        "color-topbar-bg": "#FFFFFF",
    },
    # 974–976：maximum 再加纯黑文字、纯白底、无阴影、边框 3px
    "maximum": {
        "color-dock-bg": "#FFFFFF",
        "color-topbar-bg": "#FFFFFF",
        "color-canvas": "#FFFFFF",
        "color-surface": "#FFFFFF",
        "color-notification-bg": "#FFFFFF",
        "color-text": "#000000",
        "shadow-sm": "none",
        "shadow-md": "none",
        "shadow-lg": "none",
        "shadow-xl": "none",
        "shadow-dock": "none",
        "border-width": "3px",
    },
}

# 契约 §5.9 规则 9 的 GTK3 兼容层（单独成文件，见模块 docstring 第 2 条）
GTK3_COMPAT_LAYER = """\
/* ming-tokens-gen 生成的 GTK3 兼容层（契约 §5.9 规则 9）。
 *
 * 为什么不写进 tokens.css：`@define-color` 是 GTK3 语法，GTK4 的
 * GtkCssProvider 会把它当解析错误。GTK4 主消费方加载 tokens.css，
 * 仍用 GTK3 语义色的第三方组件显式加载本文件即可。 */

@define-color theme_bg_color var(--ming-color-canvas);
@define-color theme_fg_color var(--ming-color-text);
@define-color theme_base_color var(--ming-color-surface);
@define-color theme_text_color var(--ming-color-text);
@define-color theme_selected_bg_color var(--ming-color-accent);
@define-color theme_selected_fg_color var(--ming-color-accent-text);
@define-color insensitive_fg_color var(--ming-color-text-disabled);
@define-color borders var(--ming-color-border);
@define-color unfocused_borders var(--ming-color-border-strong);
@define-color warning_color var(--ming-color-warning);
@define-color error_color var(--ming-color-danger);
@define-color success_color var(--ming-color-success);
@define-color accent_color var(--ming-color-accent);
@define-color accent_bg_color var(--ming-color-accent);
@define-color accent_fg_color var(--ming-color-accent-text);
@define-color window_bg_color var(--ming-color-canvas);
@define-color window_fg_color var(--ming-color-text);
@define-color view_bg_color var(--ming-color-surface);
@define-color view_fg_color var(--ming-color-text);
@define-color headerbar_bg_color var(--ming-color-topbar-bg);
@define-color popover_bg_color var(--ming-color-surface-elevated);
"""

# ---------------------------------------------------------------------------
# GTK 4.14 回退层（实测结论，见 render_gtk414）
#
# **实测**（gpuhome, GTK 4.14.5, `Gtk.CssProvider.load_from_path`）：
#   `:root { }`                    → "Unknown name of pseudo-class"（4.14 不认 :root）
#   `* { --x: red; }`              → "No property named \"--x\""（4.14 不支持自定义属性）
#   `@define-color a #F4F7F3;`     → ✅ 通过，且支持 alpha()/shade() 颜色表达式
#   `@define-color a 4px;`         → ❌ "Expected a valid color"（只收颜色）
# GTK 官方文档（docs.gtk.org/gtk4/css-properties.html）确认：
#   "Starting with 4.16, GTK supports custom properties … Older GTK builds
#    (e.g., 4.14) do not support that."
#
# 契约 §5.1 写的是 GTK4 + `:root` + `var()`，即**隐含 GTK ≥ 4.16**。
# 因此 tokens.css 保持契约形态不变（主产物，GTK≥4.16 全量可用）；另生成
# tokens-gtk414.css 给 4.14 机器兜底：颜色走 `@define-color`（字面值），
# 非颜色令牌以注释形式列出（4.14 无法在 CSS 层表达非颜色变量，只能由
# ming-ui-tokens.c 从 tokens.json 读取后按属性下发 —— 契约 §5.1 的 C 侧加载器）。
# ---------------------------------------------------------------------------
def render_gtk414(
    tokens: Dict[str, Any],
    settings: Settings,
    changes: List[Dict[str, Any]],
) -> str:
    """GTK < 4.16 回退样式表：只含 `@define-color` + 类规则，零 `:root`/零 `--var`。"""
    css_names = [n for n in tokens if n not in NON_CSS_KEYS]
    color_names = sorted(n for n in css_names if T.category_of(n) == "color")
    other_names = sorted(
        (n for n in css_names if T.category_of(n) != "color"),
        key=lambda n: (T.CATEGORY_ORDER.index(T.category_of(n)), n),
    )

    out: List[str] = []
    out.append("/* ming-tokens-gen %s —— GTK < 4.16 回退样式表（自动生成，请勿手改）。"
               % GENERATOR_VERSION)
    out.append(" * 为什么需要：GTK 4.16 才支持 `:root` 与 CSS 自定义属性；4.14 及更早")
    out.append(" * 只认 `@define-color`（且只收颜色值）。主产物 tokens.css 按契约 §5.9")
    out.append(" * 使用 `:root` + `--ming-*`，需要 GTK ≥ 4.16。")
    out.append(" * 本文件给 4.14 机器兜底：颜色可用；非颜色令牌见文件末尾注释，")
    out.append(" * 由 ming-ui-tokens.c 从 tokens.json 读取后按属性下发（契约 §5.1）。")
    out.append(" * 当前状态：dark=%s, care=%s, accent=%s。"
               % (str(settings.dark).lower(), str(settings.care_enabled).lower(), settings.accent))
    out.append(" */")
    out.append("")

    # 当前生效的颜色（字面值；4.14 不支持 define-color 之间的引用）
    out.append("/* 颜色令牌 —— 当前生效值 */")
    for name in color_names:
        out.append("@define-color %s %s;" % (T.css_var(name), tokens[name]))
    out.append("")

    # 深色调色板（另一套明暗值，供运行时切换）
    other_palette = T.COLOR_LIGHT if settings.dark else T.COLOR_DARK
    suffix = "light" if settings.dark else "dark"
    out.append("/* 颜色令牌 —— %s 调色板（运行时切换用） */" % ("浅色" if settings.dark else "深色"))
    for name in color_names:
        value = other_palette.get(name)
        if value is None:
            continue
        if name.startswith("color-accent"):
            continue  # accent 三件套单独按 accent 变体输出，见下
        out.append("@define-color %s-%s %s;" % (T.css_var(name), suffix, value))
    out.append("")

    # accent 三件套的另一套明暗值（§5.2 735–742）
    light_a, light_s, light_soft, dark_a, dark_s, dark_soft = T.ACCENT_VARIANTS.get(
        settings.accent if settings.accent in T.ACCENT_VARIANTS else "teal"
    )
    if settings.dark:
        alt = (light_a, light_s, light_soft)
    else:
        alt = (dark_a, dark_s, dark_soft)
    for suffix_name, value in zip(
        ("color-accent", "color-accent-strong", "color-accent-soft"), alt
    ):
        out.append("@define-color %s-%s %s;" % (T.css_var(suffix_name), suffix, value))
    out.append("")

    # 关怀模式：4.14 下只有颜色能表达；字号/间距等以注释列出实际值
    care_color = [c for c in changes if c["token"].startswith("color")]
    out.append("/* 关怀模式（契约 §5.10）：4.14 只能表达颜色，其余见下方注释 */")
    out.append(".ming-care {")
    if care_color:
        for change in care_color:
            out.append("  /* %s: %s（care=true 时由 C 侧按 tokens.json 下发） */"
                       % (T.css_var(change["token"]), change["after"]))
    else:
        out.append("  /* care.enabled=false：无覆盖 */")
    out.append("}")
    out.append("")

    out.append("/* 非颜色令牌的当前生效值 —— GTK 4.14 的 CSS 层无法表达变量，")
    out.append(" * 仅供人工核对 / ming-ui-tokens.c 读取 tokens.json 时对照。")
    for name in other_names:
        out.append(" *   %s: %s;" % (T.css_var(name), tokens[name]))
    out.append(" */")
    out.append("")
    return "\n".join(out)


# ---------------------------------------------------------------------------
# 1. 组装基准令牌表（未应用关怀模式）
# ---------------------------------------------------------------------------
def _accent_triplet(settings: Settings, dark: Optional[bool] = None) -> Tuple[str, str, str]:
    """按 appearance.accent 取 (accent, accent-strong, accent-soft)（契约 §5.2 735–742）。

    `dark` 显式指定要取哪一套明暗值；缺省时跟随 `settings.dark`。
    `.ming-theme-dark` 块必须用 `dark=True` 调用 —— 该块表达的是"另一套明暗值"，
    与当前 `settings.dark` 无关（见 `render_css`）。
    """
    accent = settings.accent
    if accent not in T.ACCENT_VARIANTS:
        # custom：契约只给"亮度 ×0.85 / ×0.92 + 去饱和"的定性描述，没有可复现算法
        # → 不发明，回退 teal（调用方会在 gaps 里记一条）。
        accent = "teal"
    light_a, light_s, light_soft, dark_a, dark_s, dark_soft = T.ACCENT_VARIANTS[accent]
    if settings.dark if dark is None else dark:
        return dark_a, dark_s, dark_soft
    return light_a, light_s, light_soft


def _color_tokens(settings: Settings) -> Dict[str, str]:
    """明/暗两套颜色表 + 强调色三件套替换（契约 §5.2 675–700 / 706–731 / 735–742）。"""
    table = dict(T.COLOR_DARK if settings.dark else T.COLOR_LIGHT)
    accent, accent_strong, accent_soft = _accent_triplet(settings)
    table["color-accent"] = accent
    table["color-accent-strong"] = accent_strong
    table["color-accent-soft"] = accent_soft
    return table


def _font_tokens(settings: Settings) -> Dict[str, str]:
    """字号 + 行高**基准值**（契约 §5.4 772–780）。

    这里只应用 `appearance.font_size / 14` 的用户倍率（契约 782），**不**应用
    `care.text_scale` —— 关怀模式必须且只能经由 `CARE_OVERRIDES` 生效，否则
    同一件事有两处实现（`changes` 里看不到字号变化，`.ming-care` 块也会漏掉字号）。
    实际字号 = round(基准 × care.text_scale × appearance.font_size/14)，限 10–48。
    """
    ratio = settings.font_size / float(T.FONT_REFERENCE_PX)
    result: Dict[str, str] = {}
    for name, (size_px, line_px, _weight) in T.FONT_SCALE.items():
        scaled = _clamp(
            _round_half_up(size_px * ratio),
            T.FONT_SIZE_MIN_PX,
            T.FONT_SIZE_MAX_PX,
        )
        result[name] = _px(scaled)
        result["line-height-" + name[len("font-size-"):]] = _px(
            _round_half_up(line_px * ratio)
        )
    return result


def _radius_tokens(settings: Settings) -> Dict[str, str]:
    """圆角（契约 §5.5 790–795）：radius-lg = appearance.corner_radius（793 注释）。"""
    table = dict(T.RADIUS)
    table["radius-lg"] = _px(settings.corner_radius)
    return table


def _shadow_tokens(settings: Settings) -> Dict[str, str]:
    """阴影（契约 §5.6 804–809）：深色换基色（811）；shadows=false 全部 none（813）。"""
    if not settings.shadows:
        return {name: "none" for name in T.SHADOW}
    rgb = T.DARK_SHADOW_RGB if settings.dark else T.LIGHT_SHADOW_RGB
    return {name: value.replace(T.LIGHT_SHADOW_RGB, rgb) for name, value in T.SHADOW.items()}


def _duration_tokens(settings: Settings) -> Dict[str, str]:
    """动画时长（契约 §5.7 819–823）：animations=false 全部 0ms（§5.7 末尾）。"""
    if not settings.animations:
        return {name: "0ms" for name in T.DURATION}
    return dict(T.DURATION)


def _size_tokens(settings: Settings) -> Dict[str, str]:
    return dict(T.SIZE)


def _non_css_tokens(settings: Settings) -> Dict[str, Any]:
    """非 CSS 令牌的基准值（契约 §5.10 962–965 + §2 默认值 110 行）。"""
    base: Dict[str, Any] = dict(T.NON_CSS_DEFAULTS)
    base["show_labels"] = False
    return base


def base_token_map(settings: Settings) -> Dict[str, Any]:
    """组装 98 个 CSS 令牌 + 4 个非 CSS 令牌（顺序 = 契约 §5.9 规则 1 的类别顺序）。"""
    groups: Dict[str, Dict[str, Any]] = {
        "color": _color_tokens(settings),
        "space": dict(T.SPACE),
        "font-size": {},
        "line-height": {},
        "radius": _radius_tokens(settings),
        "shadow": _shadow_tokens(settings),
        "duration": _duration_tokens(settings),
        "ease": dict(T.EASE),
        "size": _size_tokens(settings),
        "border-width": dict(T.BORDER_WIDTH),
        "opacity": dict(T.OPACITY),
        "z": dict(T.Z_INDEX),
    }
    fonts = _font_tokens(settings)
    for name, value in fonts.items():
        groups[T.category_of(name)][name] = value

    ordered: Dict[str, Any] = {}
    for category in T.CATEGORY_ORDER:
        for name in sorted(groups[category]):
            ordered[name] = groups[category][name]
    ordered.update(_non_css_tokens(settings))
    return ordered


# ---------------------------------------------------------------------------
# 2. 应用覆盖（关怀模式 §5.10 + 对比度档位 967–976）
# ---------------------------------------------------------------------------
def _apply_overrides(
    base: Dict[str, Any],
    settings: Settings,
    ctx: CareContext,
) -> Tuple[Dict[str, Any], List[Dict[str, Any]], List[str]]:
    """返回 (覆盖后的表, changes 明细, gaps)。纯函数，不读写文件。"""
    result = dict(base)
    changes: List[Dict[str, Any]] = []
    gaps: List[str] = []

    def apply(name: str, new_value: Any, reason: str, line: str) -> None:
        before = result.get(name)
        if new_value == before:
            return
        result[name] = new_value
        changes.append(
            {
                "token": name,
                "before": before,
                "after": new_value,
                "reason": reason,
                "contract": line,
            }
        )

    if settings.accent == "custom":
        gaps.append(
            "appearance.accent=custom：契约 §5.2（735–742）只给'亮度 ×0.85 / ×0.92 + 去饱和'"
            "的定性描述，没有可复现算法；本生成器回退 teal，不发明数值"
        )

    if not settings.care_enabled:
        return result, changes, gaps

    # --- 契约 §5.10 表（924–965）------------------------------------------------
    for name, rule in CARE_OVERRIDES.items():
        if name not in result:
            continue
        is_color = name.startswith("color-")
        if is_color and ctx.dark:
            # 契约只给浅色目标值（956–961 表头 "正常值/关怀模式值" 均为浅色）
            continue
        before = result[name]
        after = rule if isinstance(rule, str) else rule(name, before, ctx)
        line = _contract_line_for(name)
        apply(name, after, "care §5.10", line)

    if ctx.dark:
        gaps.append(
            "care.enabled + 深色主题：契约 §5.10（956–961）只给浅色关怀颜色，"
            "深色下的关怀颜色未定义 → 颜色覆盖跳过（不发明数值）"
        )
    gaps.append(CARE_RADIUS_GAP)

    # --- 契约 §5.10 对比度档位（967–976）---------------------------------------
    tier = CONTRAST_OVERRIDES.get(ctx.contrast, {})
    if tier and ctx.dark:
        gaps.append(
            "care.contrast=%s + 深色主题：契约 974–976 的'纯黑文字/纯白底'只适用于浅色"
            " → 对比度覆盖跳过" % ctx.contrast
        )
        tier = {}
    for name, value in tier.items():
        apply(name, value, "care.contrast=%s" % ctx.contrast, "§5.10 967–976")

    return result, changes, gaps


# 令牌名 → 契约行号（用于 changes 明细与代码审查时对表）
_CONTRACT_LINES: Dict[str, str] = {
    "font-size-caption": "§5.10 932",
    "font-size-small": "§5.10 931",
    "font-size-body": "§5.10 930",
    "font-size-body-strong": "§5.10 930",
    "font-size-subtitle": "§5.10 933",
    "font-size-title": "§5.10 934",
    "font-size-headline": "§5.10 935",
    "font-size-display": "§5.10 936",
    "font-size-mono": "§5.10 930",
    "size-icon-sm": "§5.10 938",
    "size-icon-md": "§5.10 939",
    "size-icon-lg": "§5.10 940",
    "size-icon-xl": "§5.10 941",
    "size-dock-item": "§5.10 942",
    "size-control-height": "§5.10 943",
    "size-control-height-lg": "§5.10 944",
    "size-hit-target-min": "§5.10 945",
    "size-focus-ring": "§5.10 946",
    "space-1": "§5.10 947",
    "space-2": "§5.10 948",
    "space-3": "§5.10 949",
    "space-4": "§5.10 950",
    "border-width": "§5.10 952",
    "opacity-disabled": "§5.10 954",
    "opacity-muted": "§5.10 955",
    "color-text": "§5.10 956",
    "color-text-muted": "§5.10 957",
    "color-border": "§5.10 958",
    "color-focus": "§5.10 959",
    "color-danger": "§5.10 960",
    "color-success": "§5.10 961",
    "cursor_size": "§5.10 962",
    "notification_timeout": "§5.10 963",
    "double_click_speed": "§5.10 964",
    "show_labels": "§5.10 965",
}


def _contract_line_for(name: str) -> str:
    if name in _CONTRACT_LINES:
        return _CONTRACT_LINES[name]
    if name.startswith("line-height-"):
        return "§5.10 937"
    if name.startswith("duration-"):
        return "§5.10 953"
    return "§5.10"


# ---------------------------------------------------------------------------
# 3. 渲染 CSS（契约 §5.9）
# ---------------------------------------------------------------------------
_CATEGORY_LABELS = {
    "color": "颜色",
    "space": "间距",
    "font-size": "字号",
    "line-height": "行高",
    "radius": "圆角",
    "shadow": "阴影",
    "duration": "动画时长",
    "ease": "缓动",
    "size": "尺寸",
    "border-width": "边框宽度",
    "opacity": "透明度",
    "z": "层级",
}


def _css_block(token_map: Dict[str, Any], names: List[str], indent: str = "  ") -> List[str]:
    """按类别分组输出 `--ming-*: value;` 行（类别顺序 = CATEGORY_ORDER）。"""
    lines: List[str] = []
    for category in T.CATEGORY_ORDER:
        members = [n for n in names if T.category_of(n) == category]
        if not members:
            continue
        lines.append("%s/* %s（%d） */" % (indent, _CATEGORY_LABELS[category], len(members)))
        for name in members:
            lines.append("%s%s: %s;" % (indent, T.css_var(name), token_map[name]))
        lines.append("")
    if lines and lines[-1] == "":
        lines.pop()
    return lines


def render_css(
    tokens: Dict[str, Any],
    settings: Settings,
    changes: Optional[List[Dict[str, Any]]] = None,
) -> str:
    """渲染 tokens.css 文本。确定性：不含时间戳/随机量，类别顺序固定。"""
    css_names = [n for n in tokens if n not in NON_CSS_KEYS]
    css_names = sorted(css_names, key=lambda n: (T.CATEGORY_ORDER.index(T.category_of(n)), n))

    out: List[str] = []
    out.append("/* ming-tokens-gen %s —— 自动生成，请勿手改。" % GENERATOR_VERSION)
    out.append(" * 权威：%s %s（设计令牌）。" % (CONTRACT, CONTRACT_SECTION))
    out.append(" * 改值流程：改契约 → 改 tokens.py → 重新生成（契约 §5.9 规则 5）。")
    out.append(" * 本文件是解析后的**当前状态**（dark=%s, care=%s, accent=%s）。"
               % (str(settings.dark).lower(), str(settings.care_enabled).lower(), settings.accent))
    out.append(" */")
    out.append("")
    out.append(":root {")
    out.extend(_css_block(tokens, css_names))
    out.append("}")
    out.append("")

    # 契约 §5.9 规则 3：深色通过类覆盖颜色令牌（运行时切换，无需重新生成）
    dark_names = sorted(n for n in css_names if T.category_of(n) == "color")
    out.append("/* 主题作用域（契约 §5.9 规则 3）：加 .ming-theme-dark 即切到深色调色板。 */")
    out.append(".ming-theme-dark {")
    # 非 accent 令牌照旧取冻结深色表；accent 三件套必须跟随所选 accent 变体，
    # 否则 accent=blue/green/… 的用户运行时切深色会掉回 teal（契约 §5.2 735–742）。
    dark_accent, dark_accent_strong, dark_accent_soft = _accent_triplet(settings, dark=True)
    dark_accent_values = {
        "color-accent": dark_accent,
        "color-accent-strong": dark_accent_strong,
        "color-accent-soft": dark_accent_soft,
    }
    for name in dark_names:
        value = dark_accent_values.get(name, T.COLOR_DARK[name])
        out.append("  %s: %s;" % (T.css_var(name), value))
    out.append("}")
    out.append("")

    # 契约 §5.9 规则 4 + §5.10：关怀模式只覆盖被影响的令牌
    care_names = [c["token"] for c in (changes or []) if c["token"] not in NON_CSS_KEYS]
    out.append("/* 关怀模式覆盖（契约 §5.9 规则 4 / §5.10 924–965）：只覆盖受影响的令牌。 */")
    out.append(".ming-care {")
    if care_names:
        for name in sorted(care_names, key=lambda n: (T.CATEGORY_ORDER.index(T.category_of(n)), n)):
            out.append("  %s: %s;" % (T.css_var(name), tokens[name]))
    else:
        out.append("  /* care.enabled=false：无覆盖 */")
    out.append("}")
    out.append("")
    return "\n".join(out)


# ---------------------------------------------------------------------------
# 4. 渲染 JSON（契约 §5.9 规则 7：与 CSS 同源；§5.11：键按字母序、无时间戳）
# ---------------------------------------------------------------------------
def render_json(
    tokens: Dict[str, Any],
    settings: Settings,
    changes: List[Dict[str, Any]],
    gaps: List[str],
    warnings: List[str],
) -> Dict[str, Any]:
    """扁平 dict：`--ming-*` 变量名 → 值，外加 4 个非 CSS 令牌与 `_meta`。"""
    payload: Dict[str, Any] = {}
    counts: Dict[str, int] = {}
    for name, value in tokens.items():
        if name in NON_CSS_KEYS:
            payload[name] = value
            continue
        payload[T.css_var(name)] = value
        category = T.category_of(name)
        counts[category] = counts.get(category, 0) + 1

    payload["_meta"] = {
        "generator": GENERATOR_NAME,
        "version": GENERATOR_VERSION,
        "contract": CONTRACT,
        "contract_section": CONTRACT_SECTION,
        "settings": settings.as_dict(),
        "counts": {c: counts[c] for c in T.CATEGORY_ORDER if c in counts},
        "css_token_total": sum(counts.values()),
        "non_css_tokens": list(NON_CSS_KEYS),
        "care_changes": changes,
        "gaps": gaps,
        "warnings": warnings,
    }
    return payload


def dump_json(payload: Dict[str, Any]) -> str:
    """确定性序列化：sort_keys + 固定缩进 + 末尾换行（契约 §5.11）。"""
    return json.dumps(payload, sort_keys=True, ensure_ascii=False, indent=2) + "\n"


# ---------------------------------------------------------------------------
# 5. 公共入口
# ---------------------------------------------------------------------------
def coerce_settings(settings: Union[Settings, Dict[str, Any], None]) -> Settings:
    """接受 Settings / settings.json 的原始 dict / None（None → 读默认路径）。"""
    if isinstance(settings, Settings):
        return settings
    if settings is None:
        return load_settings(None)
    if isinstance(settings, dict):
        from .settings import settings_from_dict

        return settings_from_dict(settings)
    raise TypeError("settings 必须是 Settings、dict 或 None，收到 %r" % (type(settings),))


def build_tokens(settings: Union[Settings, Dict[str, Any], None] = None) -> Dict[str, Any]:
    """主入口：`build_tokens(settings) -> {'css': ..., 'json': {...}, ...}`。

    纯函数：同样的输入 → 逐字节相同的 css / json（契约 §5.9 规则 5）。
    """
    resolved = coerce_settings(settings)

    base = base_token_map(resolved)
    ctx = CareContext(
        text_scale=resolved.care_text_scale,
        icon_scale=resolved.care_icon_scale,
        cursor_scale=resolved.care_cursor_scale,
        font_ratio=resolved.font_size / float(T.FONT_REFERENCE_PX),
        motion=resolved.care_motion,
        contrast=resolved.care_contrast,
        show_labels=resolved.care_show_labels,
        dark=resolved.dark,
    )
    tokens, changes, gaps = _apply_overrides(base, resolved, ctx)

    css = render_css(tokens, resolved, changes)
    json_payload = render_json(tokens, resolved, changes, gaps, list(resolved.warnings))

    return {
        "css": css,
        "json": json_payload,
        "json_text": dump_json(json_payload),
        "gtk3_css": GTK3_COMPAT_LAYER,
        "gtk414_css": render_gtk414(tokens, resolved, changes),
        "tokens": tokens,
        "changes": changes,
        "gaps": gaps,
        "warnings": list(resolved.warnings),
        "settings": resolved,
    }


def generate(settings: Union[Settings, Dict[str, Any], None] = None) -> Dict[str, Any]:
    """`build_tokens` 的别名（`__init__.py` 的公共 API 名称）。"""
    return build_tokens(settings)


# 默认（浅色 / teal / 无关怀）下的令牌表，供快速查询与快照对比。
TOKENS: Dict[str, Any] = build_tokens(Settings())["tokens"]
