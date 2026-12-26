"""Ming desktop palette and bundled vector illustrations for Papyrus."""
from functools import lru_cache

import gi
gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, GdkPixbuf, GLib, Gtk

CSS = """
window.papyrus, .pap-paper { background-color:#fff; color:#193633; font-size:14px; }
.pap-rail { background-image:linear-gradient(165deg,#eef8f4,#f3f6f5); border-right:1px solid #dbe9e4; }
.pap-brand { color:#1b3431; font-weight:800; font-size:21px; }
.pap-heading { color:#183631; font-size:21px; font-weight:800; }
.pap-section { color:#183631; font-size:17px; font-weight:700; }
.pap-small { color:#5c7470; font-size:12px; }
.pap-kicker { color:#126956; font-size:12px; font-weight:700; }
.pap-badge { color:#076650; background-color:#e1f4ed; border-radius:16px; padding:4px 10px; font-size:12px; font-weight:600; }
.pap-hero, .pap-slide { background-image:linear-gradient(120deg,#e2f6ef,#b4e3d2); border-radius:16px; }
.pap-hero-title { color:#143f36; font-size:24px; font-weight:800; }
.pap-hero-copy { color:#335f54; font-size:14px; }
.pap-slide { padding:10px; }
.pap-hero-kicker { color:#0b6c55; font-weight:700; font-size:12px; }
.papyrus button.pap-nav, .papyrus button.pap-secondary, .papyrus button.pap-primary,
.papyrus button.pap-card, .papyrus button.pap-quiet, .pap-view-switch button {
    background-image:none; background-color:transparent; color:#223f3a; border:1px solid transparent;
    border-radius:9px; box-shadow:none; text-shadow:none; padding:5px 10px; min-height:23px;
}
.papyrus button.pap-nav { padding:8px 11px; }
.papyrus button.pap-nav:hover, .papyrus button.pap-quiet:hover { background-color:#e0efea; }
.papyrus button.pap-nav.pap-current, .pap-view-switch button:checked {
    color:#00654e; background-color:#cdece1; font-weight:700;
}
.papyrus button.pap-card { border-color:#dce9e4; padding:13px 11px; }
.papyrus button.pap-card:hover { background-color:#f3fcf8; border-color:#66b59e; }
.pap-card-name { font-size:15px; font-weight:700; color:#183631; }
.papyrus button.pap-secondary { background-color:#f1f6f4; color:#135e4e; }
.papyrus button.pap-secondary:hover { background-color:#dfeeeb; }
.papyrus button.pap-primary { background-color:#087458; color:white; font-weight:700; padding:5px 15px; }
.papyrus button.pap-primary:hover { background-color:#005c49; }
.papyrus button:disabled { opacity:0.52; }
.papyrus button:focus { outline-color:#128365; outline-offset:-3px; }
.pap-surface { background-color:#fff; border:1px solid #dce9e4; border-radius:14px; }
.pap-list, .pap-list row { background-color:#fff; color:#193633; }
.pap-list row { border-bottom:1px solid #edf3f1; padding:1px 6px; }
.pap-list row:hover { background-color:#f5fbf8; }
.pap-list row:selected { background-color:#dbf2ea; }
.pap-list-title { color:#1a3932; font-weight:600; }
.pap-divider { background-color:#dfeae6; min-height:1px; }
.pap-input, entry.pap-input { background-image:none; background-color:#f1f6f4; color:#163c32;
    border:1px solid transparent; border-radius:10px; padding:6px 10px; min-height:23px; box-shadow:none; }
entry.pap-input:focus { border-color:#43a78c; background-color:#fff; }
entry.pap-work-title { font-size:22px; font-weight:700; background-color:white; padding:6px 2px; }
entry.pap-work-title:focus { border-color:transparent; border-bottom-color:#6ec7aa; border-radius:0; }
.pap-editor text { color:#25443b; background-color:#fff; font-size:16px; }
.pap-chat, .pap-chat text { background-color:#f5faf8; color:#253f39; font-size:13px; }
.pap-inline { color:#44675d; background-color:#f3f9f6; font-size:13px; padding:8px 12px; border-radius:8px; }
.pap-chat-head { color:#124c40; font-size:15px; font-weight:700; }
.pap-motion button.pap-card, .pap-motion button.pap-nav, .pap-motion button.pap-secondary,
.pap-motion button.pap-primary { transition: background-color 140ms ease-out, border-color 140ms ease-out; }
"""

# The only SVG inputs are these fixed illustrations. No document content is interpolated.
ART = {
    "papyrus": (40, 40, """
    <defs><linearGradient id="ink" x2="0.6" y2="1"><stop stop-color="#9995ff"/><stop offset="1" stop-color="#5654d9"/></linearGradient></defs>
    <rect width="40" height="40" rx="11" fill="url(#ink)"/>
    <path d="M22 9H12Q10 9 10 11V29Q10 31 12 31H26Q28 31 28 29V21 M7 14H13 M7 20H13 M7 26H13 M19 21L20 16L29 7Q33 6 33 11L24 20Z"
          stroke="white" stroke-width="2" fill="none" stroke-linecap="round" stroke-linejoin="round"/>"""),
    "desk": (260, 112, """
    <circle cx="152" cy="153" r="149" fill="#fff" opacity=".24"/>
    <circle cx="152" cy="153" r="116" fill="#fff" opacity=".29"/>
    <g transform="translate(32 34) rotate(-16 31 30)">
      <rect width="60" height="68" rx="8" fill="#479ee4"/><rect width="60" height="64" rx="8" fill="#f9ffff"/>
      <path d="M12 16H34 M12 27H48 M12 37H48 M12 47H28" stroke="#53a2eb" stroke-width="4" stroke-linecap="round"/>
    </g>
    <g transform="translate(153 30) rotate(16 30 32)">
      <rect width="63" height="71" rx="8" fill="#f49b53"/><rect width="63" height="67" rx="8" fill="#fffffc"/>
      <path d="M29 13A17 17 0 1 0 46 30H29Z" fill="#ff9654"/><path d="M33 9A17 17 0 0 1 50 26H33Z" fill="#ffcc5c"/>
      <path d="M14 55H49" stroke="#ffc690" stroke-width="4" stroke-linecap="round"/>
    </g>
    <g transform="translate(82 11) rotate(-5 37 40)">
      <rect y="6" width="78" height="85" rx="9" fill="#11765d" opacity=".23"/>
      <rect y="4" width="78" height="84" rx="9" fill="#18a888"/><rect width="78" height="84" rx="9" fill="white"/>
      <path d="M11 39H67 M11 52H67 M11 65H67 M29 24V65 M48 24V65" stroke="#aadfcf" stroke-width="3"/>
      <rect x="10" y="11" width="58" height="16" rx="3" fill="#1cbd94"/>
    </g>
    <g transform="translate(191 8) rotate(35)">
      <rect width="13" height="80" rx="3" fill="#ffb334"/><path d="M0 13H6V80H0Z" fill="#ffdc68"/>
      <rect width="13" height="10" rx="2" fill="#fa796e"/><rect y="9" width="13" height="5" fill="#d0e3df"/>
      <path d="M0 80L6.5 94L13 80Z" fill="#ffdfab"/><path d="M4 88L6.5 94L9 88Z" fill="#26534c"/>
    </g>"""),
    "empty": (60, 45, """
    <path d="M4 12Q4 7 9 7H22L28 13H51Q55 13 55 17V39H4Z" fill="#95d5bf"/>
    <rect x="12" y="4" width="36" height="32" rx="4" fill="white" stroke="#8dc9b4"/>
    <path d="M19 12H39M19 18H30" stroke="#96cdb9" stroke-width="3" stroke-linecap="round"/>
    <path d="M2 23H58L54 40Q53 42 50 42H10Q7 42 6 40Z" fill="#51b79a"/>"""),
}
for kind, tint, detail in (
        ("docx", "#408ee4", 'M10 14H20 M10 20H26 M10 26H26 M10 32H20'),
        ("pptx", "#f28a47", 'M8 13H28V27H8Z M18 27V32 M13 32H23 M13 22L17 18L20 21L24 17'),
        ("xlsx", "#1aa479", 'M8 13H28V31H8Z M8 19H28 M8 25H28 M15 13V31'),
        ("pdf", "#e26364", 'M9 31Q19 18 17 12Q13 6 15 17Q18 29 26 27Q32 23 22 23Q12 23 8 29Q7 33 11 30')):
    ART[kind] = (36, 42, f"""
    <path fill="{tint}" d="M6 1H23L35 13V36Q35 41 30 41H6Q1 41 1 36V6Q1 1 6 1Z"/>
    <path d="M23 1V9Q23 13 27 13H35Z" fill="#fff" opacity=".48"/>
    <path d="{detail}" fill="none" stroke="white" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>""")


@lru_cache(maxsize=24)
def pixbuf(name, height):
    width, base, body = ART[name]
    loader = GdkPixbuf.PixbufLoader.new_with_type("svg")
    loader.set_size(round(height * width / base), height)
    loader.write(f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{base}" viewBox="0 0 {width} {base}">{body}</svg>'.encode())
    loader.close()
    return loader.get_pixbuf()


def illustration(name, height):
    try:
        return Gtk.Image.new_from_pixbuf(pixbuf(name, height))
    except GLib.Error:
        return Gtk.Image.new_from_icon_name("x-office-document", Gtk.IconSize.LARGE_TOOLBAR)


def style(widget, *classes):
    for name in classes:
        widget.get_style_context().add_class(name)
    return widget


def install(window):
    screen = Gdk.Screen.get_default()
    if screen is not None:
        provider = Gtk.CssProvider()
        provider.load_from_data(CSS.encode())
        Gtk.StyleContext.add_provider_for_screen(screen, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
    style(window, "papyrus")
    settings = Gtk.Settings.get_default()
    motion = bool(settings and settings.get_property("gtk-enable-animations"))
    if motion:
        style(window, "pap-motion")
    return motion
