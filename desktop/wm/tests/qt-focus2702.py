#!/usr/bin/env python3
"""Only run with a private, disposable Xvfb. No key subscriptions or credentials."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time


def exercise(binary, mode):
    baseline = mode == "baseline"
    from PyQt6.QtWidgets import QApplication, QWidget, QDialog, QVBoxLayout, QLineEdit, QPushButton
    from Xlib import display, X, protocol

    app = QApplication(["focus-fixture"])
    d = display.Display()
    atom = d.intern_atom
    root = d.screen().root
    wm = subprocess.Popen([binary], stdout=subprocess.DEVNULL)

    def prop(win, name):
        p = win.get_full_property(atom(name), X.AnyPropertyType)
        return list(p.value) if p else []

    def active(win):
        return prop(root, "_NET_ACTIVE_WINDOW") == [win.id]

    def focus():
        target = d.get_input_focus().focus
        return getattr(target, "id", target)

    def wait(test, label, timeout=2):
        end = time.monotonic() + timeout
        while time.monotonic() < end and wm.poll() is None:
            app.processEvents()
            if test():
                return
            time.sleep(.01)
        raise AssertionError((label, focus(), prop(root, "_NET_ACTIVE_WINDOW"), wm.poll()))

    def settle():
        start = time.monotonic()
        wait(lambda: time.monotonic() - start > .15, "settle")

    def win(widget):
        return d.create_resource_object("window", int(widget.winId()))

    def click(target, x, y):
        p = root.translate_coords(target, x, y)
        subprocess.run(["xdotool", "mousemove", str(p.x), str(p.y), "click", "1"],
                       check=True, timeout=2)
        settle()

    def press(widget):
        p = widget.mapTo(widget.window(), widget.rect().center())
        click(win(widget.window()), p.x(), p.y())

    def combo_trial(use_keys):
        from PyQt6.QtWidgets import QComboBox, QSpinBox

        # The real editor opens from a mouse click on its parent. The first
        # click matters: it can change PointerRoot to a fixed parent XID.
        press(first)
        initial = focus()
        dialog = QDialog(parent)
        dialog.setModal(True)
        form = QVBoxLayout(dialog)
        size = QSpinBox()
        size.setRange(1, 4096)
        size.setValue(512)
        size.setSuffix("MiB")
        combo = QComboBox()
        combo.setEditable(True)
        combo.addItems(["/", "/boot", "/boot/efi", "/home", "/opt", "/srv", "/usr", "/var"])
        if not use_keys:
            combo.setCurrentIndex(-1)
        button = QPushButton("Apply")
        button.clicked.connect(dialog.accept)
        for widget in (size, combo, button):
            form.addWidget(widget)
        dialog.resize(490, 240)
        dialog.show()
        child = win(dialog)
        wait(lambda: child.get_attributes().map_state == X.IsViewable, "editor mapped")
        settle()
        before = focus()
        local = combo.mapTo(dialog, combo.rect().center())
        click(child, combo.x() + combo.width() - 10, local.y())
        settle()
        view = combo.view()
        visible = (view.isVisible() and
                   win(view.window()).get_attributes().map_state == X.IsViewable)
        print(mode, "keys" if use_keys else "mouse", "parent", main.id, "dialog", child.id,
              "after-initial-click", initial, "before-arrow", before, "after-arrow", focus(),
              "popup", visible, "rows", view.model().rowCount(), flush=True)
        selected = False
        if visible:
            if use_keys:
                subprocess.run(["xdotool", "key", "Down", "Down", "Return"],
                               check=True, timeout=3)
                settle()
            else:
                idx = view.model().index(2, 0)
                pt = view.visualRect(idx).center()
                assert view.viewport().rect().contains(pt)
                pos = view.viewport().mapTo(view.window(), pt)
                click(win(view.window()), pos.x(), pos.y())
            selected = (not view.isVisible() and combo.currentIndex() == 2
                        and combo.currentText() == "/boot/efi")
        if view.isVisible():
            combo.hidePopup()  # cleanup only; this trial already failed
            settle()
        press(button)
        accepted = dialog.result() == QDialog.DialogCode.Accepted.value
        dialog.destroy()
        wait(lambda: active(main), "parent active after editor")
        settle()
        returned = focus()
        first.clear()
        second.clear()
        press(first)
        subprocess.run(["xdotool", "key", "m", "i", "n", "g", "Tab", "o", "s"],
                       check=True, timeout=3)
        settle()
        typed = active(main) and first.text() == "ming" and second.text() == "os"
        print(mode, "selected", selected, "accepted", accepted, "return-focus", returned,
              "post-click", focus(), "text-and-tab", typed, flush=True)
        return visible and selected and accepted and typed

    def orphan():
        # Deterministically recreate the measured None state with X11's own
        # reversion on destruction. Keep this distinct from the natural case.
        aux = root.create_window(3, 3, 8, 8, 0, X.CopyFromParent, override_redirect=1)
        aux.map()
        aux.set_input_focus(X.RevertToNone, X.CurrentTime)
        d.sync()
        assert focus() == aux.id
        aux.destroy()
        d.sync()
        settle()
        assert focus() == X.NONE

    try:
        wait(lambda: prop(root, "_NET_WORKAREA"), "WM startup")
        parent = QWidget()
        layout = QVBoxLayout(parent)
        first, second = QLineEdit(), QLineEdit()
        layout.addWidget(first)
        layout.addWidget(second)
        parent.resize(440, 160)
        parent.show()
        main = win(parent)
        wait(lambda: main.get_attributes().map_state == X.IsViewable and active(main), "Qt mapped")
        settle()
        hints = prop(main, "WM_HINTS")
        take = atom("WM_TAKE_FOCUS") in prop(main, "WM_PROTOCOLS")
        print("Qt input flag/value and TAKE_FOCUS", hints[0] & 1, hints[1], take, flush=True)
        assert hints[0] & 1 and hints[1] == 1 and take
        if mode.startswith("combo-"):
            results = [combo_trial(use_keys) for use_keys in (False, True)]
            if mode == "combo-patched":
                assert all(results), results
            return
        for fault in (False, True):
            dialog = QDialog(parent)
            dialog.setModal(True)
            button = QPushButton("Apply", dialog)
            button.clicked.connect(dialog.accept)
            QVBoxLayout(dialog).addWidget(button)
            dialog.show()
            child = win(dialog)
            wait(lambda: child.get_attributes().map_state == X.IsViewable, "modal mapped")
            settle()
            press(button)
            wait(lambda: dialog.result() == QDialog.DialogCode.Accepted.value, "modal accepted")
            dialog.destroy()
            wait(lambda: active(main), "parent active")
            settle()
            if fault:
                orphan()
                assert active(main)
            before = focus()
            first.clear()
            second.clear()
            press(first)
            subprocess.run(["xdotool", "key", "m", "i", "n", "g", "Tab", "o", "s"],
                           check=True, timeout=3)
            settle()
            expected = main.id if fault or before == X.NONE else before
            ok = (focus() == expected and first.text() == "ming" and second.text() == "os")
            print("Qt", "forced-reversion" if fault else "natural-close",
                  "pre-XID", before, "post-XID", focus(), "active-parent", active(main),
                  "first-complete", first.text() == "ming", "tab-complete", second.text() == "os",
                  flush=True)
            if baseline:
                if fault:
                    assert focus() == X.NONE and not first.text() and not second.text()
            else:
                assert ok and active(main)
        if baseline:
            return

        def raw(wants, take_focus):
            w = root.create_window(50, 50, 200, 130, 0, X.CopyFromParent)
            w.change_property(atom("WM_HINTS"), atom("WM_HINTS"), 32, [1, wants] + [0]*7)
            if take_focus:
                w.set_wm_protocols([atom("WM_TAKE_FOCUS")])
            w.map()
            d.sync()
            wait(lambda: w.get_attributes().map_state == X.IsViewable, "raw mapped")
            return w

        for take_focus in (False, True):
            w = raw(0, take_focus)
            orphan()
            click(w, 55, 55)
            assert active(w) and focus() == X.NONE
            w.destroy()
            d.sync()
            settle()
        w = raw(1, True)
        orphan()
        request = protocol.event.ClientMessage(window=w, client_type=atom("_NET_ACTIVE_WINDOW"),
                                               data=(32, [2, 0, 0, 0, 0]))
        root.send_event(request, event_mask=X.SubstructureRedirectMask | X.SubstructureNotifyMask)
        d.flush()
        settle()
        assert active(w) and focus() == X.NONE
        result = root.grab_keyboard(False, X.GrabModeAsync, X.GrabModeAsync, X.CurrentTime)
        assert getattr(result, "status", result) == X.GrabSuccess
        click(w, 55, 55)
        d.ungrab_keyboard(X.CurrentTime)
        d.sync()
        settle()
        assert focus() == X.NONE
        click(w, 55, 55)
        assert focus() == w.id
        for owner in (w, root):
            sub = owner.create_window(1, 1, 12, 12, 0, X.CopyFromParent, override_redirect=1)
            sub.map()
            sub.set_input_focus(X.RevertToNone, X.CurrentTime)
            d.sync()
            click(w, 55, 55)
            assert focus() == sub.id
            sub.destroy()
            d.sync()
        print("PASS explicit click, NoInput, GloballyActive, pager, grab, child and OR owner", flush=True)
    finally:
        wm.terminate()
        wm.wait(timeout=5)
        d.close()


if __name__ == "__main__":
    assert os.getuid() and len(sys.argv) == 3 and sys.argv[2] in {
        "baseline", "patched", "combo-baseline", "combo-early", "combo-patched"}
    with tempfile.TemporaryDirectory(prefix="ming-qt-focus-") as home:
        env = dict(PATH="/usr/bin:/bin", HOME=home, XDG_RUNTIME_DIR=home, XDG_CONFIG_HOME=home,
                   LANG="C.UTF-8", QT_QPA_PLATFORM="xcb")
        subprocess.run(["xvfb-run", "-a", "-s", "-screen 0 1280x800x24 -nolisten tcp",
                        sys.executable, "-IB", "-c",
                        "import runpy,sys; runpy.run_path(sys.argv[1])['exercise'](sys.argv[2],sys.argv[3])",
                        __file__, str(Path(sys.argv[1]).resolve(strict=True)), sys.argv[2]],
                       timeout=30, env=env, check=True)
