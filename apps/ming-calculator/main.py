#!/usr/bin/python3
"""Native, local-only calculator for Ming OS."""
from pathlib import Path
import os

import importlib.util
import gi
from gi.repository import GLib

# On X11 GDK derives WM_CLASS during initialization.
if __name__ == "__main__":
    GLib.set_prgname("ming-calculator")

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
from gi.repository import Gdk, Gio, Gtk, Pango  # noqa: E402

from calculator import CalculationError, MAX_TEXT, calculate, display_result

PRO_CALCULATOR = "/usr/bin/gnome-calculator"
OPERATORS = ("+", "−", "×", "÷")
KEYS = (
    (("清除", "清除算式"), ("(", "左括号"), (")", "右括号"), ("⌫", "退格")),
    (("7", "七"), ("8", "八"), ("9", "九"), ("÷", "除")),
    (("4", "四"), ("5", "五"), ("6", "六"), ("×", "乘")),
    (("1", "一"), ("2", "二"), ("3", "三"), ("−", "减")),
    (("0", "零"), (".", "小数点"), ("%", "百分号"), ("+", "加")),
)


def text(value, css=None):
    label = Gtk.Label(label=value, xalign=0, wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR)
    if css:
        label.add_css_class(css)
    return label


class CalculatorWindow(Gtk.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app, title="铭算计算器")
        self.set_default_size(450, 665)
        self.set_size_request(300, 420)
        self.set_icon_name("ming-calculator")
        brand = Gtk.Box(spacing=7, valign=Gtk.Align.CENTER)
        brand.append(Gtk.Image(icon_name="ming-calculator", pixel_size=22))
        brand.append(Gtk.Label(label=self.get_title()))
        header = Gtk.HeaderBar(title_widget=brand)
        self.set_titlebar(header)
        try:
            spec = importlib.util.spec_from_file_location(
                "ming_window_controls", "/usr/local/lib/ming-os/ming-cursors27/window_controls.py")
            csd = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(csd)
            csd.attach(self, header, gtk_only=True)
        except (ImportError, OSError, AttributeError, TypeError):
            pass
        self.last_result = None
        self.history = []
        self.editing_internally = False

        scroller = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER)
        self.set_child(scroller)
        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        root.add_css_class("calc-shell")
        scroller.set_child(root)
        root.append(text("MING OS  /  日常工具", "calc-overline"))
        root.append(text("铭算计算器", "calc-title"))

        display = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        display.add_css_class("calc-display")
        self.previous = text("输入算式，按回车或等号。", "calc-secondary")
        self.previous.set_lines(2)
        self.previous.set_ellipsize(Pango.EllipsizeMode.END)
        display.append(self.previous)
        self.entry = Gtk.Entry(max_length=MAX_TEXT, placeholder_text="0")
        self.entry.set_alignment(1.0)
        self.entry.update_property([Gtk.AccessibleProperty.LABEL], ["算式和结果"])
        self.entry.add_css_class("calc-expression")
        self.entry.connect("activate", self.evaluate)
        self.entry.connect("changed", self.on_edit)
        display.append(self.entry)
        self.feedback = text("", "calc-feedback")
        self.feedback.set_visible(False)
        display.append(self.feedback)
        root.append(display)

        keypad = Gtk.Grid(column_spacing=6, row_spacing=6, column_homogeneous=True)
        self.buttons = {}
        for y, row in enumerate(KEYS):
            for x, (key, spoken) in enumerate(row):
                button = Gtk.Button(label=key, hexpand=True)
                button.update_property([Gtk.AccessibleProperty.LABEL], [spoken])
                button.add_css_class("calc-key")
                if key in OPERATORS:
                    button.add_css_class("calc-op")
                if key == "%":
                    button.set_tooltip_text("百分号按除以 100 计算，例如 25%=0.25。")
                button.connect("clicked", lambda _button, value=key: self.press(value))
                keypad.attach(button, x, y, 1, 1)
                self.buttons[key] = button
        equals = Gtk.Button(label="＝  计算", hexpand=True)
        equals.add_css_class("calc-primary")
        equals.connect("clicked", self.evaluate)
        keypad.attach(equals, 0, len(KEYS), 4, 1)
        self.buttons["="] = equals
        root.append(keypad)

        secondary = Gtk.FlowBox(selection_mode=Gtk.SelectionMode.NONE, max_children_per_line=2,
                                column_spacing=6, row_spacing=4)
        self.copy = Gtk.Button(label="复制结果", sensitive=False)
        self.copy.connect("clicked", self.copy_result)
        secondary.append(self.copy)
        professional = Gtk.Button(label="科学与专业模式")
        has_professional = os.path.isfile(PRO_CALCULATOR) and os.access(PRO_CALCULATOR, os.X_OK)
        professional.set_sensitive(has_professional)
        professional.set_tooltip_text("在 GNOME 计算器中打开高级模式。" if has_professional else
                                      "此系统未安装 GNOME 计算器。")
        professional.connect("clicked", self.open_professional)
        secondary.append(professional)
        root.append(secondary)

        self.history_panel = Gtk.Expander(label="本次计算记录（不保存）")
        self.history_list = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        self.history_panel.set_child(self.history_list)
        self.history_panel.set_sensitive(False)
        root.append(self.history_panel)

        shortcuts = Gtk.EventControllerKey()
        shortcuts.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        shortcuts.connect("key-pressed", self.shortcut)
        self.add_controller(shortcuts)

        css = Gtk.CssProvider()
        css.load_from_path(str(Path(__file__).with_name("style.css")))
        Gtk.StyleContext.add_provider_for_display(self.get_display(), css,
                                                  Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        self.set_focus(self.entry)

    def set_feedback(self, message="", *, error=False):
        self.feedback.set_text(message)
        self.feedback.set_visible(bool(message))
        if error:
            self.feedback.add_css_class("calc-error")
        else:
            self.feedback.remove_css_class("calc-error")

    def set_input(self, value, position=-1, select=False):
        self.editing_internally = True
        try:
            self.entry.set_text(value)
            self.entry.set_position(len(value) if position < 0 else position)
            if select:
                self.entry.select_region(0, len(value))
        finally:
            self.editing_internally = False

    def on_edit(self, *_):
        if not self.editing_internally:
            self.last_result = None
            self.previous.set_text("输入算式，按回车或等号。")
            self.copy.set_sensitive(False)
            self.set_feedback()

    def entry_has_focus(self):
        focus = self.get_focus()
        return bool(focus and (focus is self.entry or focus.is_ancestor(self.entry)))

    def focus_entry(self):
        if not self.entry_has_focus():
            self.entry.grab_focus()

    def shortcut(self, _controller, key, _code, state):
        if key == Gdk.KEY_Escape and self.history_panel.get_expanded():
            self.history_panel.set_expanded(False)
            self.focus_entry()
            return True
        if key == Gdk.KEY_Escape or (key in (Gdk.KEY_l, Gdk.KEY_L) and state & Gdk.ModifierType.CONTROL_MASK):
            self.press("清除")
            return True
        operators = {
            Gdk.KEY_plus: "+", Gdk.KEY_minus: "−", Gdk.KEY_asterisk: "×", Gdk.KEY_slash: "÷",
            Gdk.KEY_KP_Add: "+", Gdk.KEY_KP_Subtract: "−",
            Gdk.KEY_KP_Multiply: "×", Gdk.KEY_KP_Divide: "÷", Gdk.KEY_percent: "%",
        }
        # Continue with an operator after evaluation; a digit, decimal point
        # or opening bracket starts a fresh expression. Clipboard and IME
        # shortcuts remain native entry actions.
        in_entry = self.entry_has_focus()
        if (self.last_result is not None and in_entry
                and not state & (Gdk.ModifierType.CONTROL_MASK | Gdk.ModifierType.ALT_MASK
                                 | Gdk.ModifierType.SUPER_MASK)):
            value = operators.get(key)
            if value is None:
                char = chr(Gdk.keyval_to_unicode(key))
                if char in "0123456789.(":
                    value = char
            if value is not None:
                self.press(value)
                return True
        if in_entry and key in (Gdk.KEY_equal, Gdk.KEY_KP_Equal):
            self.evaluate()
            return True
        return False

    def press(self, key):
        current = self.entry.get_text()
        selection = self.entry.get_selection_bounds()
        cursor = self.entry.get_position()
        a, b = sorted(selection) if selection else (cursor, cursor)
        self.focus_entry()
        if key == "清除":
            self.set_input("")
        elif key == "⌫":
            if a == b:
                a = max(0, a - 1)
            self.set_input(current[:a] + current[b:], a)
        elif self.last_result is not None:
            continuation = key in (*OPERATORS, "%")
            self.set_input((self.last_result if continuation else "") + key)
        elif len(current) - (b - a) + len(key) <= MAX_TEXT:
            self.set_input(current[:a] + key + current[b:], a + len(key))
        else:
            self.set_feedback("算式太长，请分开计算。", error=True)
            return
        self.on_edit()

    def evaluate(self, *_):
        expression = self.entry.get_text()
        if self.last_result is not None and expression == self.last_result:
            return
        try:
            result = display_result(calculate(expression))
        except CalculationError as exc:
            self.set_feedback(str(exc), error=True)
            self.focus_entry()
            return
        self.previous.set_text(expression.strip() + " ＝")
        self.previous.set_tooltip_text(expression.strip())
        self.set_feedback()
        self.last_result = result
        self.copy.set_sensitive(True)
        self.focus_entry()
        self.set_input(result, select=True)
        self.history.insert(0, (expression.strip(), result))
        del self.history[10:]
        self.render_history()

    def render_history(self):
        while child := self.history_list.get_first_child():
            self.history_list.remove(child)
        self.history_panel.set_sensitive(bool(self.history))
        for expression, value in self.history:
            button = Gtk.Button()
            label = text(expression + " ＝ " + value)
            button.set_child(label)
            button.set_tooltip_text("点击可重新载入算式")
            button.connect("clicked", lambda _button, original=expression: self.reopen(original))
            self.history_list.append(button)

    def reopen(self, expression):
        self.focus_entry()
        self.set_input(expression)
        self.on_edit()

    def copy_result(self, *_):
        if self.last_result is not None:
            self.get_display().get_clipboard().set(self.last_result)
            self.set_feedback("结果已复制。")

    def open_professional(self, *_):
        try:
            Gio.Subprocess.new([PRO_CALCULATOR, "--mode=advanced"], Gio.SubprocessFlags.NONE)
        except GLib.Error:
            self.set_feedback("无法打开 GNOME 计算器。", error=True)


class Calculator(Gtk.Application):
    def __init__(self):
        super().__init__(application_id="os.ming.Calculator", flags=Gio.ApplicationFlags.DEFAULT_FLAGS)

    def do_activate(self):
        (self.get_active_window() or CalculatorWindow(self)).present()


if __name__ == "__main__":
    raise SystemExit(Calculator().run())
