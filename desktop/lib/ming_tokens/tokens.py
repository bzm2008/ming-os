"""令牌常量表 —— 契约 §5 的逐行转写。

**唯一权威**：docs/design/ming-desktop-config-schema.md §5（652–997 行）。
本文件不发明任何视觉数值；每张表上方注明契约行号。要改值 → 先改契约。

令牌普查（契约 §5.9 规则 1 的 12 个类别，全部输出）：

    color        26   §5.2  675–700（浅色）/ 706–731（深色）
    space        11   §5.3  752–762
    font-size     9   §5.4  772–780
    line-height   9   §5.4  772–780 的"行高"列
    radius        6   §5.5  790–795
    shadow        6   §5.6  804–809
    duration      5   §5.7  819–823
    ease          4   §5.7  824–827
    size         11   §5.8  838–848
    border-width  1   §5.8  849
    opacity       2   §5.8  850–851
    z             8   §5.8  853–859
    ------------------------------------
    合计         98
"""

from __future__ import annotations

from typing import Dict, Tuple

CONTRACT = "docs/design/ming-desktop-config-schema.md"
CONTRACT_SECTION = "§5"

# ---------------------------------------------------------------------------
# §5.2 颜色令牌（明暗两套，冻结）—— 浅色 675–700，深色 706–731
# ---------------------------------------------------------------------------
COLOR_LIGHT: Dict[str, str] = {
    "color-canvas": "#F4F7F3",            # 675
    "color-surface": "#FFFFFF",           # 676
    "color-surface-elevated": "#FBFDFB",  # 677
    "color-surface-subtle": "#EEF5F1",    # 678
    "color-surface-sunken": "#E8EFEA",    # 679
    "color-border": "#D7E4DE",            # 680
    "color-border-strong": "#B9CDC4",     # 681
    "color-text": "#1B2320",              # 682
    "color-text-muted": "#5B6B64",        # 683
    "color-text-disabled": "#9AA8A2",     # 684
    "color-text-inverse": "#FFFFFF",      # 685
    "color-accent": "#2F8A7D",            # 686
    "color-accent-strong": "#1F7668",     # 687
    "color-accent-soft": "#DCEBE6",       # 688
    "color-accent-text": "#FFFFFF",       # 689
    "color-success": "#2E8B68",           # 690
    "color-warning": "#B7791F",           # 691
    "color-danger": "#C24B4B",            # 692
    "color-danger-strong": "#A63B3B",     # 693
    "color-info": "#2F7EA8",              # 694
    "color-focus": "#3AAE99",             # 695
    "color-overlay-scrim": "rgba(12, 20, 17, 0.42)",      # 696
    "color-shadow": "rgba(23, 72, 60, 0.18)",             # 697
    "color-dock-bg": "rgba(255, 255, 255, 0.82)",         # 698
    "color-topbar-bg": "rgba(255, 255, 255, 0.88)",       # 699
    "color-notification-bg": "#FFFFFF",   # 700
}

COLOR_DARK: Dict[str, str] = {
    "color-canvas": "#121917",            # 706
    "color-surface": "#1A2421",           # 707
    "color-surface-elevated": "#212D29",  # 708
    "color-surface-subtle": "#182320",    # 709
    "color-surface-sunken": "#0E1513",    # 710
    "color-border": "#2C3B36",            # 711
    "color-border-strong": "#3F534C",     # 712
    "color-text": "#E8F0EC",              # 713
    "color-text-muted": "#A3B5AE",        # 714
    "color-text-disabled": "#6B7C76",     # 715
    "color-text-inverse": "#101715",      # 716
    "color-accent": "#4FB3A2",            # 717
    "color-accent-strong": "#6AC9B8",     # 718
    "color-accent-soft": "#1E3A34",       # 719
    "color-accent-text": "#0B1412",       # 720
    "color-success": "#4FBF94",           # 721
    "color-warning": "#E0A64B",           # 722
    "color-danger": "#E07070",            # 723
    "color-danger-strong": "#F08A8A",     # 724
    "color-info": "#6AB4D8",              # 725
    "color-focus": "#6AC9B8",             # 726
    "color-overlay-scrim": "rgba(0, 0, 0, 0.58)",         # 727
    "color-shadow": "rgba(0, 0, 0, 0.45)",                # 728
    "color-dock-bg": "rgba(26, 36, 33, 0.84)",            # 729
    "color-topbar-bg": "rgba(26, 36, 33, 0.88)",          # 730
    "color-notification-bg": "#1E2A26",   # 731
}

# §5.2 强调色变体（735–742）—— 只替换 accent 三件套。
# 值为 (浅色 accent, 浅色 strong, 浅色 soft, 深色 accent, 深色 strong, 深色 soft)
ACCENT_VARIANTS: Dict[str, Tuple[str, str, str, str, str, str]] = {
    # 737: teal（默认）  #2F8A7D / #1F7668 / #DCEBE6 / #1E3A34（深色 accent/strong 取自 717/718）
    "teal":   ("#2F8A7D", "#1F7668", "#DCEBE6", "#4FB3A2", "#6AC9B8", "#1E3A34"),
    # 738
    "blue":   ("#2F6FA8", "#245A8A", "#DCE8F1", "#5A9BD4", "#7FB5E2", "#1C3040"),
    # 739
    "green":  ("#3E8B4E", "#2F703C", "#DFEDE1", "#63B573", "#85CB93", "#1D3322"),
    # 740
    "purple": ("#7A5AA8", "#644A8C", "#E7E1F1", "#A88AD0", "#BFA6E0", "#2C2340"),
    # 741
    "orange": ("#B5762F", "#96601F", "#F3E6D6", "#D9A055", "#E8B877", "#3A2A18"),
    # 742
    "red":    ("#B04A4A", "#943B3B", "#F1DCDC", "#D97A7A", "#E89B9B", "#3A1E1E"),
}

# 深色主题下强调色"亮一档"的偏移量（百分比点）。
# 契约 744 行只要求"必须比浅色主题亮一档"，未给公式；此处取冻结 teal 对
# (#2F8A7D L=36.3 → #4FB3A2 L=50.6) 的实测差值 14.3pp 作为统一偏移。
DARK_ACCENT_LIFT = 14.3

# ---------------------------------------------------------------------------
# §5.3 间距阶梯（4 px 基准，冻结）—— 752–762
# ---------------------------------------------------------------------------
SPACE: Dict[str, str] = {
    "space-0": "0",     # 752
    "space-1": "4px",   # 753
    "space-2": "8px",   # 754
    "space-3": "12px",  # 755
    "space-4": "16px",  # 756
    "space-5": "20px",  # 757
    "space-6": "24px",  # 758
    "space-8": "32px",  # 759
    "space-10": "40px", # 760
    "space-12": "48px", # 761
    "space-16": "64px", # 762
}

# §5.10 关怀模式：space-1…space-4 各 +2px，space-5 及以上不变（契约 764–765）
CARE_SPACE_BUMP_PX = 2
CARE_SPACE_BUMPED = ("space-1", "space-2", "space-3", "space-4")

# ---------------------------------------------------------------------------
# §5.4 字号阶梯（冻结）—— 772–780
# 令牌名 -> (基准字号 px, 行高基准 px, 字重)
# ---------------------------------------------------------------------------
FONT_SCALE: Dict[str, Tuple[int, int, int]] = {
    "font-size-caption":     (11, 16, 400),  # 772
    "font-size-small":       (12, 18, 400),  # 773
    "font-size-body":        (14, 20, 400),  # 774
    "font-size-body-strong": (14, 20, 600),  # 775
    "font-size-subtitle":    (16, 24, 500),  # 776
    "font-size-title":       (20, 28, 600),  # 777
    "font-size-headline":    (24, 32, 600),  # 778
    "font-size-display":     (32, 40, 700),  # 779
    "font-size-mono":        (13, 19, 400),  # 780
}

FONT_SIZE_MIN_PX = 10   # 契约 782
FONT_SIZE_MAX_PX = 48   # 契约 782
FONT_REFERENCE_PX = 14  # 契约 782：appearance.font_size / 14

# ---------------------------------------------------------------------------
# §5.5 圆角（冻结）—— 790–795
# ---------------------------------------------------------------------------
RADIUS: Dict[str, str] = {
    "radius-none": "0",       # 790
    "radius-sm": "4px",       # 791
    "radius-md": "8px",       # 792
    "radius-lg": "10px",      # 793
    "radius-xl": "16px",      # 794
    "radius-pill": "9999px",  # 795
}

# ---------------------------------------------------------------------------
# §5.6 阴影（冻结）—— 804–809
# 深色主题把基色 rgb(23,72,60) 换成 rgb(0,0,0)，模糊半径不变（契约 811）。
# ---------------------------------------------------------------------------
SHADOW: Dict[str, str] = {
    "shadow-none": "none",                                  # 804
    "shadow-sm": "0 1px 2px rgba(23,72,60,0.10)",           # 805
    "shadow-md": "0 2px 8px rgba(23,72,60,0.14)",           # 806
    "shadow-lg": "0 8px 24px rgba(23,72,60,0.18)",          # 807
    "shadow-xl": "0 16px 48px rgba(23,72,60,0.24)",         # 808
    "shadow-dock": "0 -2px 12px rgba(23,72,60,0.16)",       # 809
}

LIGHT_SHADOW_RGB = "23,72,60"
DARK_SHADOW_RGB = "0,0,0"

# ---------------------------------------------------------------------------
# §5.7 动画（冻结）—— 819–827
# ---------------------------------------------------------------------------
DURATION: Dict[str, str] = {
    "duration-instant": "0ms",   # 819
    "duration-fast": "120ms",    # 820
    "duration-base": "180ms",    # 821
    "duration-slow": "260ms",    # 822
    "duration-slower": "400ms",  # 823
}

EASE: Dict[str, str] = {
    "ease-standard": "cubic-bezier(0.2, 0, 0, 1)",     # 824
    "ease-decelerate": "cubic-bezier(0, 0, 0, 1)",     # 825
    "ease-accelerate": "cubic-bezier(0.3, 0, 1, 1)",   # 826
    "ease-spring": "cubic-bezier(0.34, 1.56, 0.64, 1)",# 827
}

# ---------------------------------------------------------------------------
# §5.8 尺寸与其他令牌（冻结）—— 838–859
# ---------------------------------------------------------------------------
SIZE: Dict[str, str] = {
    "size-icon-sm": "16px",             # 838
    "size-icon-md": "24px",             # 839
    "size-icon-lg": "32px",             # 840
    "size-icon-xl": "48px",             # 841
    "size-control-height": "32px",      # 842
    "size-control-height-lg": "40px",   # 843
    "size-titlebar": "32px",            # 844
    "size-topbar": "32px",              # 845
    "size-dock-item": "48px",           # 846
    "size-focus-ring": "2px",           # 847
    "size-hit-target-min": "44px",      # 848
}

BORDER_WIDTH: Dict[str, str] = {
    "border-width": "1px",              # 849
}

OPACITY: Dict[str, str] = {
    "opacity-disabled": "0.45",         # 850
    "opacity-muted": "0.70",            # 851
}

Z_INDEX: Dict[str, str] = {
    "z-overlay-scrim": "100",           # 853
    "z-dock": "200",                    # 854
    "z-topbar": "210",                  # 855
    "z-launcher": "300",                # 856
    "z-osd": "400",                     # 857
    "z-notification": "500",            # 858
    "z-dialog": "600",                  # 859
    "z-lockscreen": "900",              # 860
}

# ---------------------------------------------------------------------------
# §5.10 关怀模式覆盖表（冻结）—— 928–965
# ---------------------------------------------------------------------------
# 图标类：×care.icon_scale（默认 1.25）—— 938–942
CARE_ICON_SCALED = (
    "size-icon-sm",
    "size-icon-md",
    "size-icon-lg",
    "size-icon-xl",
    "size-dock-item",
)

# 控件高度：max(base × scale, floor)。floor 取表里的冻结关怀值（944–945）。
CARE_CONTROL_FLOOR_PX: Dict[str, int] = {
    "size-control-height": 44,     # 944：32px → 44px
    "size-control-height-lg": 52,  # 945：40px → 52px
}

# 加法类覆盖（946–951）
CARE_HIT_TARGET_ADD_PX = 4       # 946：44 → 48
CARE_FOCUS_RING_ADD_PX = 1       # 947：2 → 3
CARE_BORDER_MULTIPLIER = 2       # 952：1 → 2

# 透明度覆盖（954–955）
CARE_OPACITY = {
    "opacity-disabled": "0.60",  # 954
    "opacity-muted": "0.85",     # 955
}

# 颜色覆盖（956–961）。注意：这些是**浅色**主题的目标值。
# 契约没有给出深色主题的关怀颜色，故本生成器只对浅色调色板应用，
# 并在 tokens.json 的 `gaps` 里记一条（不发明数值）。
CARE_COLOR_LIGHT = {
    "color-text": "#0E1412",       # 956
    "color-text-muted": "#3D4A45", # 957
    "color-border": "#9FB5AC",     # 958
    "color-focus": "#0F8F78",      # 959
    "color-danger": "#A32525",     # 960
    "color-success": "#1C6E50",    # 961
}

# 对比度档位（967–976）
CONTRAST_MIN_RATIO = {"normal": 4.5, "high": 7.0, "maximum": 10.0}

# 非 CSS 令牌（962–965）：光标尺寸 / 通知停留 / 双击间隔 / dock 标签。
# 这些不进入 CSS，但要进 tokens.json 供非 GTK 组件使用。
NON_CSS_DEFAULTS = {
    "cursor_size": 24,          # 契约 110（appearance.cursor_size 默认 24）
    "notification_timeout": 5000,
    "double_click_speed": 400,
    "show_labels": False,
}

# 类别 -> 令牌名列表的稳定顺序（§5.9 规则 1 的 12 个类别）
CATEGORY_ORDER = (
    "color",
    "space",
    "font-size",
    "line-height",
    "radius",
    "shadow",
    "duration",
    "ease",
    "size",
    "border-width",
    "opacity",
    "z",
)


def category_of(token_name: str) -> str:
    """令牌名 → 契约 §5.9 规则 1 的类别。"""
    for prefix, category in (
        ("color-", "color"),
        ("space-", "space"),
        ("font-size-", "font-size"),
        ("line-height-", "line-height"),
        ("radius-", "radius"),
        ("shadow-", "shadow"),
        ("duration-", "duration"),
        ("ease-", "ease"),
        ("size-", "size"),
        ("border-width", "border-width"),
        ("opacity-", "opacity"),
        ("z-", "z"),
    ):
        if token_name == prefix or token_name.startswith(prefix):
            return category
    raise KeyError("未知令牌类别：%s" % token_name)


def css_var(token_name: str) -> str:
    """令牌名 → CSS 变量名（§5.9 规则 1：`.`/`_` 转 `-`，前缀 --ming-）。"""
    return "--ming-" + token_name.replace(".", "-").replace("_", "-")
