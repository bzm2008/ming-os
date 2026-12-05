"""Papyrus visual tokens for GTK. Motion uses GTK's system preference."""
import gi
gi.require_version("Gtk", "3.0")
from gi.repository import Gdk, Gtk

CSS = """
window.papyrus { background-color:#eef3f7; color:#19283b; }
.pap-label { color:#526780; font-size:12px; }
.pap-small { color:#526780; font-size:11px; }
.pap-heading { color:#18283c; font-size:20px; font-weight:800; }
.pap-logo { color:#ffffff; background-image:linear-gradient(140deg,#0d9a86,#087e74); border-radius:12px; padding:7px 12px; font-size:19px; font-weight:900; }
.pap-brand { color:#0d253d; font-size:18px; font-weight:800; }
.pap-top { background-color:#ffffff; border-bottom:1px solid #dce5ec; }
.pap-badge { color:#087a68; background-color:#e0f5ef; border-radius:18px; padding:5px 11px; font-size:11px; font-weight:700; }
.pap-hero, .pap-slide { background-image:linear-gradient(125deg,#112d46,#11575c 82%,#167d6f); border-radius:17px; }
.pap-hero-title { color:#ffffff; font-size:25px; font-weight:800; }
.pap-hero-copy { color:#ddf3f1; font-size:13px; }
.pap-hero-kicker { color:#aaf1db; font-weight:800; font-size:11px; }
.pap-card { border-radius:13px; border:1px solid #dbe6ed; }
button.pap-card { background-color:#ffffff; background-image:none; color:#18283c; padding:12px; box-shadow:none; }
button.pap-card:hover { background-color:#f8fdff; border-color:#7caeab; }
.pap-card-name { font-size:15px; font-weight:800; color:#192a41; }
.pap-card-icon { font-size:14px; padding:7px 10px; border-radius:9px; font-weight:900; }
.pap-docx { color:#205fc6; background-color:#e6efff; }
.pap-pptx { color:#b34c27; background-color:#ffede3; }
.pap-xlsx { color:#147459; background-color:#e1f5ed; }
.pap-pdf { color:#a93c68; background-color:#fce8f1; }
.pap-surface { background-color:#ffffff; border-radius:13px; border:1px solid #dce5ec; }
.pap-list, .pap-list row { background-color:#ffffff; color:#19283b; }
.pap-list row:hover { background-color:#f4fafb; }
.pap-list-title { color:#1d3047; font-weight:700; }
.pap-divider { background-color:#edf2f6; min-height:1px; }
.pap-inline { color:#32635d; background-color:#eff9f7; padding:8px 10px; border-radius:8px; }
button.pap-secondary { background-color:#f7fafc; background-image:none; color:#223750; border-radius:9px; border:1px solid #dce6ee; box-shadow:none; padding:6px 10px; }
button.pap-secondary:hover { background-color:#e8f3f5; border-color:#a9c7ca; }
button.pap-primary { color:#fff; background-image:none; background-color:#087e70; border:1px solid #087e70; border-radius:9px; padding:6px 12px; box-shadow:none; text-shadow:none; font-weight:700; }
button.pap-primary:hover { background-color:#0b6e64; }
button.pap-primary:disabled { background-color:#e7edef; color:#6d7b86; border-color:#dce5e8; }
entry.pap-input { background-image:none; background-color:#f8fbfe; color:#14283e; border:1px solid #dbe6ee; border-radius:8px; padding:6px 10px; }
entry.pap-input:focus { border-color:#138778; }
.pap-editor text { color:#26374b; background-color:#fff; }
.pap-chat text { background-color:#f5faf9; color:#223751; }
.pap-chat { background-color:#f5faf9; }
.pap-tip { color:#35546b; background-color:#eaf5fb; padding:8px 10px; border-radius:8px; }
.pap-chat-head { color:#13453d; font-size:15px; font-weight:800; }
.pap-work-title { font-size:16px; font-weight:700; }
.pap-motion button.pap-card, .pap-motion button.pap-secondary, .pap-motion button.pap-primary { transition: background-color 140ms ease-out, border-color 140ms ease-out; }
"""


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
