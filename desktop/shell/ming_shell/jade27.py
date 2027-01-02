"""青玉玻璃。只给既有表面着色，不读屏、不解码壁纸、不增加窗口或帧回调。"""
from functools import lru_cache
import os


MODES = ("auto", "full", "lite", "solid")


def appearance(settings):
    """Normalize only visual inputs. Respect the legacy flat-key precedence."""
    settings = settings if isinstance(settings, dict) else {}

    def read(section, key, default=None):
        fields = settings.get(section)
        value = fields.get(key, default) if isinstance(fields, dict) else default
        return settings.get(section + "." + key, value)

    values = {key: read("appearance", key) for key in
              ("glass", "transparency", "shadows", "software_ui", "animations", "lightweight")}
    if read("care", "enabled") is True:
        values["high_contrast"] = read("care", "contrast") != "normal"
        values["reduced"] = read("care", "motion") != "normal"
    return values


@lru_cache(maxsize=1)
def _memory_mib():
    # Read total memory once per session, never poll changing free RAM.
    try:
        with open("/proc/meminfo", encoding="ascii") as stream:
            for line in stream:
                if line.startswith("MemTotal:"):
                    return int(line.split()[1]) // 1024
    except (OSError, IndexError, ValueError):
        pass
    return 0


def resolve(appearance, reduced=False, *, env=None, memory_mib=None):
    """Honor explicit choices except for disabled transparency / high contrast."""
    env = os.environ if env is None else env
    prefs = appearance if isinstance(appearance, dict) else {}
    if (prefs.get("transparency") is False or prefs.get("high_contrast") is True
            or env.get("GTK_THEME", "").split(":")[0].lower() == "highcontrast"):
        return "solid"
    choice = prefs.get("glass")
    if choice in ("full", "lite", "solid"):
        return choice
    if (reduced or prefs.get("reduced") is True or prefs.get("animations") is False
            or prefs.get("lightweight") is True or prefs.get("software_ui") is True
            or env.get("MING_LOW_RESOURCE") == "1" or env.get("MING_REDUCED_MOTION") == "1"
            or env.get("MING_UI_RENDER_MODE") in ("boot", "user", "no-render-node")
            or env.get("GSK_RENDERER", "").lower() == "cairo"
            or env.get("LIBGL_ALWAYS_SOFTWARE", "").lower() in ("true", "1", "yes")
            or env.get("GALLIUM_DRIVER") in ("softpipe", "llvmpipe")):
        return "lite"
    total = _memory_mib() if memory_mib is None else memory_mib
    return "lite" if total <= 4096 else "full"


# Static, low-frequency color fields approximate the tint of the landscape
# through frosted glass. The dock's only fill uses the user's exact alpha.
_DOCK = {
    "full": (
        ("#c7efe2", "#84ceba", "#95d5d9", "#c1e9f1"),
        ("#254e4b", "#164740", "#17434c", "#234f59"),
    ),
    "lite": (
        ("#edfff3", "#c6f7eb", "#dbebff"),
        ("#203c38", "#1d3d38", "#213e3d"),
    ),
    "solid": (
        ("#ecfbf5", "#dff5f0", "#e1f2f8"),
        ("#1e3d38", "#183934", "#203e41"),
    ),
}
_FULL = (
    ("linear-gradient(102deg, rgba(255,255,255,.14), rgba(255,249,186,.32) 31%, rgba(255,255,255,0) 58%, rgba(153,236,255,.28)), "
     "linear-gradient(161deg, rgba(229,251,240,.96), rgba(190,239,214,.94) 46%, rgba(129,218,194,.93) 81%, rgba(197,241,235,.96))",
     "linear-gradient(130deg, rgba(242,255,224,.27), rgba(187,255,239,.10) 45%, rgba(156,226,255,.22)), "
     "linear-gradient(158deg, rgba(158,204,185,.95), rgba(165,215,191,.96) 41%, rgba(115,207,175,.94) 73%, rgba(155,209,204,.95))",
     "linear-gradient(132deg, rgba(255,255,255,.87), rgba(240,255,249,.68))",
     "linear-gradient(125deg, rgba(216,255,242,.44), rgba(215,255,255,.61))"),
    ("linear-gradient(110deg, rgba(93,165,140,.14), rgba(85,153,143,0) 48%, rgba(64,147,194,.20)), "
     "linear-gradient(162deg, rgba(26,65,60,.97), rgba(15,52,50,.96) 55%, rgba(22,71,68,.97))",
     "linear-gradient(154deg, rgba(32,78,72,.96), rgba(16,54,54,.96) 68%, rgba(28,73,83,.97))",
     "linear-gradient(132deg, rgba(57,96,91,.96), rgba(36,77,74,.92))",
     "linear-gradient(125deg, #1e4a42, #224d51)"),
)
_LITE = (
    ("linear-gradient(135deg, rgba(241,255,251,.96), rgba(218,248,238,.94) 66%, rgba(219,241,249,.96))",
     "linear-gradient(146deg, rgba(228,249,239,.95), rgba(213,244,233,.94) 65%, rgba(219,239,247,.96))",
     "rgba(253,255,254,.84)", "rgba(215,250,241,.77)"),
    ("#173d37", "#173d37", "#30544d", "#204942"),
)
_SOLID = (
    ("linear-gradient(125deg, #f1fbf8, #e7f5ef 68%, #e8f6f7)",
     "#e7f5ef", "#fbfffd", "#e5f8f3"),
    ("#173d37", "#173d37", "#30544d", "#204942"),
)
_MATERIALS = {"full": _FULL, "lite": _LITE, "solid": _SOLID}


def _dock_fill(mode, night, opacity):
    stops = _DOCK[mode][night]
    if mode != "solid":
        alpha = max(35, min(100, opacity)) / 100 if type(opacity) is int else .94
        stops = ["rgba(%d,%d,%d,%.2f)" % (*bytes.fromhex(color[1:]), alpha) for color in stops]
    return "linear-gradient(115deg, " + ", ".join(stops) + ")"


def shell_css(night, opacity, reduced, appearance=None, *, mode=None):
    """GTK 4 color overrides only. Geometry, font scaling and focus stay in shell.css."""
    night = bool(night)
    prefs = appearance if isinstance(appearance, dict) else {}
    mode = mode or resolve(prefs, reduced)
    menu, control, cell, footer = _MATERIALS[mode][night]
    frame = _dock_fill(mode, night, opacity)
    edge = "#526f6c" if night else "#faffff"
    shine = "rgba(160,235,224,.20)" if night else "rgba(255,255,255,.78)"
    tint = "rgba(51,166,163,.18)" if night else "rgba(96,223,200,.24)"
    depth = "none"
    rim = "none"
    if prefs.get("shadows") is not False and prefs.get("high_contrast") is not True:
        if mode == "full":
            rim = f"inset 0 2px 3px {shine}, inset 0 -5px 15px {tint}"
            depth = f"{rim}, 0 6px 18px rgba(0,44,43,.17)"
        elif mode == "lite":
            rim = f"inset 0 1px {shine}"
            depth = "0 3px 10px rgba(0,44,43,.13)"
    if prefs.get("high_contrast") is True:
        edge = "#abcac2" if night else "#395d54"
        menu = control = frame = "#102924" if night else "#ffffff"
    css = f"""
.ming27 .glass {{
    background: {frame}; border-color: {edge}; box-shadow: {rim};
}}
.ming27 .start27, .ming27 .power-panel, .ming27 popover > contents {{
    background: {menu}; border-color: {edge}; box-shadow: {depth};
}}
.ming27 popover.control27 > contents {{
    background: {control}; border-color: {edge}; box-shadow: {depth};
}}
.ming27 .start-footer {{ background: {footer}; border-color: {edge}; }}
.ming27 .control27 .tile:not(.on):not(:hover):not(:focus-visible),
.ming27 .control27 .meter, .ming27 .control27 .bubble {{
    background: {cell}; box-shadow: {rim};
}}
"""
    if not night:
        css += """
.ming27 .start27 .muted, .ming27 .power-panel .power-hint { color: #324f48; }
.ming27 .start27 .section-row button, .ming27 .start27 .start-key { color: #004d40; }
.ming27 .control27 .tile:not(.on) .detail { color: #3a5953; }
.ming27 .app27.ming-launcher-item-selected { background: #c6f7e8; color: #123b31; }
.ming27 .start27 .start-search { background: #f9fffc; border-color: #b5dcd1; }
.ming27 .start27 .start-search:focus-within { background: #ffffff; border-color: #087358; }
"""
    if prefs.get("high_contrast") is True:
        css += """
.ming27 .start27 .app27.ming-launcher-item-selected,
.ming27 .start27 .app-category > button:focus-visible {
    outline: 3px solid currentColor; outline-offset: -3px;
}
.ming27 .start27 .muted { color: inherit; }
"""
    if mode != "solid" and type(opacity) is int and opacity < 80:
        # A compact underlay beneath the clock protects text at low opacity.
        backing = "rgba(14,43,41,.89)" if night else "rgba(241,255,250,.90)"
        css += f"\n.ming27 .glass .clock, .ming27 .glass .date {{ background: {backing}; }}\n"
    return css
