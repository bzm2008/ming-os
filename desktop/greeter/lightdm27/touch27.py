"""Local GTK4 controls only. Never capture, inject, submit or retain keystrokes."""
from pathlib import Path
import re
import weakref


# A fixed printable US layout. Other scripts continue to use physical input.
LETTERS = ("1234567890", "qwertyuiop", "asdfghjkl", "zxcvbnm")
SYMBOLS = ("!@#$%^&*()", "-_=+[]{}<>", "\\|/:;'\"\x60~", ".,?")


def edit(field, key):
    """Operate on one explicit editable, without even reading its text."""
    if not (field and field.get_mapped() and field.is_sensitive() and field.get_editable()):
        return
    if key != "⌫" and not (len(key) == 1 and " " <= key <= "~"):
        return
    selected = field.get_selection_bounds()
    pos = field.get_position()
    if selected:
        pos, end = sorted(selected)
        field.delete_text(pos, end)
    elif key == "⌫" and pos > 0:
        field.delete_text(pos - 1, pos)
        pos -= 1
    if key != "⌫":
        pos = field.insert_text(key, pos)
    field.set_position(pos)


def keyboard(field):
    """One non-submitting popover per field, built only on request."""
    from gi.repository import Gtk

    reference = weakref.ref(field)
    menu = Gtk.MenuButton(icon_name="input-keyboard-symbolic", valign=Gtk.Align.CENTER,
                          tooltip_text="屏幕键盘 · 英文、数字和符号")
    menu.update_property([Gtk.AccessibleProperty.LABEL], ["屏幕键盘"])
    menu.set_size_request(44, 44)
    menu.set_focus_on_click(False)

    def create(button, *_args):
        # First-boot Xorg has no compositor. Do not depend on transparent
        # margins for a shadow or arrow. Scope compact sizing to this panel.
        popup = Gtk.Popover(has_arrow=False)
        popup.add_css_class("ming-keypad")
        style = Gtk.CssProvider()
        style.load_from_data(b"""
            popover.ming-keypad > contents {
                box-shadow: none; border-radius: 0;
                border: 1px solid #77a59a; padding: 8px;
            }
            .ming-touch-keys button {
                min-width: 28px; min-height: 38px; padding: 0 5px;
            }
            .ming-login .ming-touch-keys button {
                background: #e6f2ed; color: #165c49; border-radius: 9px;
            }
            .ming-login .ming-touch-keys button:active { background: #c2e5d8; }
        """)
        popup.connect("show", lambda p: Gtk.StyleContext.add_provider_for_display(
            p.get_display(), style, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION + 65))
        popup.connect("hide", lambda p: Gtk.StyleContext.remove_provider_for_display(
            p.get_display(), style))
        keys = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
        keys.add_css_class("ming-touch-keys")
        # Keep compact layouts reachable even on a rotated or low-resolution display.
        scroll = Gtk.ScrolledWindow()
        scroll.set_max_content_width(560)
        scroll.set_max_content_height(262)
        scroll.set_propagate_natural_width(True)
        scroll.set_propagate_natural_height(True)
        scroll.set_child(keys)
        popup.set_child(scroll)
        rows = []
        for _ in range(4):
            row = Gtk.Box(spacing=3, homogeneous=True, halign=Gtk.Align.CENTER)
            keys.append(row)
            rows.append(row)
        controls = Gtk.Box(spacing=4, homogeneous=True)
        keys.append(controls)

        def add(parent, label, callback):
            key = Gtk.Button(label=label, focus_on_click=False, width_request=44, height_request=44)
            key.connect("clicked", callback)
            parent.append(key)
            return key

        def press(key):
            edit(reference(), key.get_label())

        def layout(*_):
            symbols = switch.get_label() == "ABC"
            shift.set_sensitive(not symbols)
            for row, letters in zip(rows, SYMBOLS if symbols else LETTERS):
                while row.get_first_child():
                    row.remove(row.get_first_child())
                for ch in (letters.upper() if shift.get_label() == "abc" else letters):
                    add(row, ch, press)

        def toggle(key, first, second):
            key.set_label(second if key.get_label() == first else first)
            layout()

        shift = add(controls, "ABC", lambda k: toggle(k, "ABC", "abc"))
        switch = add(controls, "#+=", lambda k: toggle(k, "#+=", "ABC"))
        add(controls, "空格", lambda _: edit(reference(), " "))
        add(controls, "⌫", press).set_tooltip_text("退格")
        add(controls, "收起", lambda _: popup.popdown())
        layout()
        button.set_popover(popup)

    menu.set_create_popup_func(create)
    return menu


def touch_nodes(seat, inputs=Path("/sys/class/input"), udev=Path("/run/udev/data")):
    """Report input event nodes, not hardware models or proof that contact works."""
    detected = set()
    ignored = set()
    unreadable = 0
    for path in inputs.glob("event[0-9]*"):
        try:
            number = (path / "dev").read_text().strip()
            if not re.fullmatch(r"[0-9]+:[0-9]+", number):
                raise ValueError()
            fields = (udev / ("c" + number)).read_text(errors="replace").splitlines()
        except (OSError, ValueError):
            unreadable += 1
            continue
        flags = dict(line[2:].split("=", 1) for line in fields if line.startswith("E:") and "=" in line)
        if (flags.get("ID_INPUT_TOUCHSCREEN") != "1" or flags.get("ID_SEAT", "seat0") != seat):
            continue
        group = ignored if flags.get("LIBINPUT_IGNORE_DEVICE", "0") != "0" else detected
        group.add(number)
    return len(detected), len(ignored), unreadable


def touch_summary(nodes, active):
    count, ignored, unavailable = nodes
    if active:
        message = f"当前会话识别到 {active} 个触摸屏输入设备。轻点操作、滑动滚动，长按文件打开菜单，铭阅支持双指缩放。"
    elif count:
        message = "系统识别到触摸屏，但图形会话尚未接入。请检查设备连接及驱动。"
    elif unavailable:
        message = "未发现可用触摸屏，部分输入设备信息不可读。"
    else:
        message = "当前会话未检测到触摸屏。"
    if ignored:
        message += f" 有 {ignored} 个触摸输入节点被 libinput 忽略。"
    return message
