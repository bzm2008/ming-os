#!/usr/bin/env python3
"""Ming Yan preferences and one-shot migration for the native desktop."""
import importlib.util
import argparse
import json
from pathlib import Path
import subprocess
import sys
import threading

if Path(__file__).name == "ming-ime":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lib/ming-os"))
from ming_ime import (DARK, ENGINES, FUZZY, LIGHT, PREEDIT_MODES, Settings, TRIGGERS, WUBI_ORDERS, action, controller,
                      active_engines, reload_settings)


def main():
    parser = argparse.ArgumentParser()
    modes = parser.add_mutually_exclusive_group()
    for flag in ("migrate", "repair", "status", "sync-theme"):
        modes.add_argument("--" + flag, action="store_true")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    settings = Settings.current()
    try:
        if args.status:
            result = settings.status()
        elif args.migrate or args.repair or args.sync_theme:
            files = settings.sync_theme() if args.sync_theme else settings.migrate()
            applied = reload_settings(files)
            result = {"ok": True, "repairs": [{"ok": True, "changed": bool(files),
                      "files": files}], "login_required": not applied}
        else:
            return run_window(settings)
    except (ValueError, OSError) as error:
        print(json.dumps({"ok": False, "error": str(error)}, ensure_ascii=False))
        return 1
    if args.json or args.status or args.repair:
        print(json.dumps(result, ensure_ascii=False))
    return 0


CSS = b"""
.ming-ime { --accent-bg-color: #007761; --accent-color: #007761; }
.ming-ime .preview { padding: 10px 12px; border-radius: 15px; background: #f8fcfa;
  color: #183834; border: 1px solid #aecbc1; }
.ming-ime .preview .chosen { background: #007761; color: white; }
.ming-ime .preview.night { background: #1a302d; color: #ecf8f4; border-color: #577c72; }
.ming-ime .preview.night .chosen { background: #87e2c2; color: #10342b; }
.ming-ime .preview .word { padding: 6px 8px; border-radius: 8px; }
.ming-ime .preview .keys { font-size: .92em; opacity: .82; }
"""


def run_window(settings):
    import gi
    gi.require_version("Gtk", "4.0")
    gi.require_version("Adw", "1")
    from gi.repository import Adw, Gdk, GLib, Gtk

    class Window(Adw.ApplicationWindow):
        def __init__(self, app):
            super().__init__(application=app, title="铭言输入法", default_width=600, default_height=680)
            self.add_css_class("ming-ime")
            self.base = settings.options()
            self.edits = {}
            self.journal = {}
            self.setters = {}
            self.themes = settings.personal_themes()
            self.colors = Gtk.CssProvider()
            Gtk.StyleContext.add_provider_for_display(self.get_display(), self.colors,
                                                      Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION + 1)
            self.connect("unrealize", lambda *_: Gtk.StyleContext.remove_provider_for_display(
                self.get_display(), self.colors))
            self.stack = Gtk.Stack(vexpand=True)
            self.overlay = Adw.ToastOverlay()
            self.set_content(self.overlay)
            body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
            self.overlay.set_child(body)
            bar = Adw.HeaderBar()
            try:
                spec = importlib.util.spec_from_file_location(
                    "ming_window_controls", "/usr/local/lib/ming-os/ming-cursors27/window_controls.py")
                csd = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(csd)
                csd.attach(self, bar)
            except (ImportError, OSError, AttributeError, TypeError):
                pass
            bar.set_title_widget(Adw.WindowTitle(title="铭言输入法"))
            self.save = Gtk.Button(label="应用", sensitive=False, css_classes=["suggested-action"])
            self.save.connect("clicked", lambda *_: self.apply())
            bar.pack_end(self.save)
            self.undo_button = Gtk.Button(label="撤销", sensitive=False)
            self.undo_button.connect("clicked", lambda *_: self.guarded(self.undo))
            bar.pack_start(self.undo_button)
            body.append(bar)
            switcher = Gtk.StackSwitcher(stack=self.stack, halign=Gtk.Align.CENTER, margin_top=10)
            body.append(switcher)
            body.append(self.stack)
            panel = self.page("panel", "候选窗")
            typing = self.page("typing", "输入习惯")
            words = self.page("words", "词库与隐私")
            self.preview = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, css_classes=["preview"])
            top = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
            top.append(self.preview)
            self.entry = Gtk.Entry(placeholder_text="全拼 wangluo · 五笔 wqvb", height_request=40, enable_emoji_completion=False)
            top.append(self.entry)
            self.group(panel).add(top)
            group = self.group(panel)
            self.status = Adw.ActionRow(title="输入方案")
            menu = Gtk.MenuButton(label="切换方案", valign=Gtk.Align.CENTER)
            popover = Gtk.Popover()
            choices = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
            popover.set_child(choices)
            menu.set_popover(popover)
            for name, label in ENGINES.items():
                option = Gtk.Button(label=label, css_classes=["flat"])
                option.connect("clicked", lambda _, engine=name: (popover.popdown(), self.select(engine)))
                choices.append(option)
            self.status.add_suffix(menu)
            self.status.set_activatable_widget(menu)
            group.add(self.status)
            names = ["跟随系统", "青瓷 · 浅色", "夜色 · 深色"]
            names.extend("个人 · " + label for label, _ in self.themes.values())
            self.choice(group, "配色", "theme", ["system", LIGHT, DARK, *self.themes], names)
            self.choice(group, "候选字号", "size", list(map(str, range(9, 27))))
            self.choice(group, "拼音每页候选", "count", list(map(str, range(3, 11))),
                        note="" if settings.managed_rime() else "仅调整拼音。中州韵沿用你的自定义方案。")
            self.toggle(group, "竖排显示", "vertical", "适合长词、大字或窄屏")
            self.toggle(group, "切换时显示简短提示", "hint", "在光标附近显示，约一秒后消失")
            group = self.group(typing, "全拼与英文", "默认单按左或右 Shift 切换中英文，Ctrl + Shift + 空格轮换方案。"
                               "拼音用 Tab 选下一项，− / = 翻页，数字或空格确认，Esc 取消。")
            self.choice(group, "中英文主切换键", "shortcut", list(TRIGGERS),
                        ["Ctrl + 空格", "Ctrl + 左 Shift", "Ctrl + 右 Shift"], "保留其他快捷键")
            self.choice(group, "输入时预览", "preedit", list(PREEDIT_MODES),
                        ["候选词预览", "正在输入的拼音", "仅在候选窗显示"],
                        "词语确认后才会写入正文。若浏览器首个标点异常，请选候选词预览。")
            self.toggle(group, "中文标点", "chinese", "拼音下可用 Ctrl + 句号切换")
            self.toggle(group, "成对输入引号和括号", "paired")
            self.toggle(group, "在候选中显示符号", "symbols")
            self.toggle(group, "本地联想", "prediction", "上屏后推荐词语。请在输入隐私内容前关闭。")
            self.toggle(group, "常见拼写纠错", "typo", "例如把误写的 gn 识别成 ng")
            self.choice(group, "相邻键纠错", "correction", ["None", "QWERTY"],
                        ["关闭", "QWERTY 26 键"], "低配置设备建议先用常见拼写纠错。")
            group = self.group(typing, "五笔 · wbx", "使用系统 libime 码表，输入 wqvb 试打“你好”。左右键选词、上下键翻页。"
                               "以下选项在重新登录后生效。")
            self.choice(group, "五笔每页候选", "wubi_count", list(map(str, range(3, 11))))
            self.choice(group, "候选排序", "wubi_order", list(WUBI_ORDERS), ["按词频", "快速调序", "码表顺序"])
            self.toggle(group, "本机学习", "wubi_learning", "按使用情况学习，关闭不会删除已有词库。")
            group.add(Adw.ActionRow(title="简繁转换与自定义词",
                       subtitle="全拼和五笔默认用 Ctrl + Shift + F 切换简繁。五笔用 Ctrl + 8 编辑词条，"
                                "五笔和全拼用 Ctrl + 7 选择要忘记的候选。"))
            group = self.group(typing, "模糊拼音", "允许以下发音互换，逐项生效。")
            for name in FUZZY:
                self.toggle(group, name.lower().replace("_", "  ↔  "), name)
            group = self.group(typing, "更多设置")
            self.row(group, "输入方案与键位", "用 Fcitx 5 管理键盘布局、翻页键和其他方案。", "高级设置",
                     lambda: subprocess.Popen(["fcitx5-config-qt"]))
            self.row(group, "恢复铭言默认设置", "只还原这里提供的选项，保留词库和其他键位。", "恢复",
                     lambda: self.confirm("恢复默认设置？", "未应用的修改将被放弃。个人词库不会改变。", self.reset))
            group = self.group(words, "拼音词库", "只在本机转换。导出的文件含个人用词，请妥善保管。")
            self.row(group, "导入扩展词库", "UTF-8 文本，每行如“网络 wang'luo -3”。同名文件不会被覆盖。",
                     "导入", lambda: self.chooser(True))
            self.row(group, "导出学习词库", "保存为文本，不包含输入历史和中州韵数据。", "导出",
                     lambda: self.chooser(False))
            self.row(group, "清空拼音学习记录", "删除学到的词和使用频率，保留导入的扩展词库。",
                     "清空…", lambda: self.confirm("清空拼音学习记录？", "此操作不可撤销。建议先导出学习词库。", self.clear))
            group = self.group(words, "中州韵 · Rime", "默认可用 F4 切换简繁方案。修改方案后可在本机重新部署。")
            self.row(group, "方案及词典目录", "使用中州韵的原生文件格式。", "打开目录", self.open_rime)
            self.row(group, "重新部署", "首次部署可能需要一些时间。", "部署",
                     lambda: (action("rime/deploy"), self.toast("已请求中州韵重新部署。")))
            group = self.group(words, "隐私")
            self.privacy = Adw.ActionRow(title="离线与隐私保护")
            self.protection = self.button(self.privacy, "启用保护", self.protect)
            group.add(self.privacy)
            self.style = Adw.StyleManager.get_default()
            self.refresh()
            signal = self.style.connect("notify::dark", lambda *_: self.render())
            self.connect("unrealize", lambda *_: self.style.disconnect(signal))
            self.render()
            self.connect("notify::is-active", lambda *_: self.refresh() if self.is_active() else None)
            # The controller has no per-engine switch signal. Only check the state
            # while the user is trying input here. No key events or text are read.
            focus = Gtk.EventControllerFocus()
            self.status_timer = None
            focus.connect("enter", self.start_status)
            focus.connect("leave", self.stop_status)
            self.entry.add_controller(focus)
            self.connect("unrealize", self.stop_status)

        def start_status(self, *_):
            self.stop_status()
            self.status_timer = GLib.timeout_add(450, self.status_tick)

        def status_tick(self):
            if self.is_active():
                self.show_engine()
            return True

        def stop_status(self, *_):
            if self.status_timer:
                GLib.source_remove(self.status_timer)
                self.status_timer = None

        def page(self, key, label):
            page = Adw.PreferencesPage()
            self.stack.add_titled(page, key, label)
            return page

        def group(self, page, title="", note=""):
            group = Adw.PreferencesGroup(title=title, description=note)
            page.add(group)
            return group

        def toast(self, message):
            self.overlay.add_toast(Adw.Toast.new(message))

        def guarded(self, callback):
            try:
                callback()
            except (OSError, ValueError, subprocess.SubprocessError, GLib.Error) as error:
                self.toast(str(error)[:100])

        def button(self, row, text, callback):
            button = Gtk.Button(label=text, valign=Gtk.Align.CENTER)
            button.connect("clicked", lambda *_: self.guarded(callback))
            row.add_suffix(button)
            return button

        def row(self, group, title, note, label, callback):
            row = Adw.ActionRow(title=title, subtitle=note)
            self.button(row, label, callback)
            group.add(row)
            return row

        def toggle(self, group, title, key, note=""):
            row = Adw.ActionRow(title=title, subtitle=note)
            switch = Gtk.Switch(active=self.base[key], valign=Gtk.Align.CENTER)
            self.setters[key] = switch.set_active
            row.add_suffix(switch)
            row.set_activatable_widget(switch)
            switch.connect("notify::active", lambda *_: self.changed(key, switch.get_active()))
            group.add(row)

        def choice(self, group, title, key, choices, labels=None, note=""):
            labels = list(labels or choices)
            if self.base[key] not in choices:
                choices.append(self.base[key])
                labels.append("当前自定义值")
            row = Adw.ComboRow(title=title, subtitle=note, model=Gtk.StringList.new(labels))
            self.setters[key] = lambda value: row.set_selected(choices.index(value))
            row.set_selected(choices.index(self.base[key]))
            row.connect("notify::selected", lambda *_: self.changed(key, choices[row.get_selected()]))
            group.add(row)

        def changed(self, key, value):
            if value == self.base[key]:
                self.edits.pop(key, None)
            else:
                self.edits[key] = value
            self.update_buttons()
            self.render()

        def update_buttons(self):
            self.save.set_sensitive(bool(self.edits))
            self.undo_button.set_sensitive(bool(self.edits or self.journal))
            self.undo_button.set_tooltip_text("放弃未应用的修改" if self.edits else "撤销上次应用")

        def undo(self):
            if self.edits:
                keys = list(self.edits)
                message = "已放弃未应用的修改。"
            elif self.journal:
                applied = reload_settings(settings.undo(self.journal))
                self.journal.clear()
                keys = list(self.previous)
                self.base.update(self.previous)
                message = "已撤销上次应用。" if applied else "已还原，重新登录后生效。"
            else:
                return
            for key in keys:
                self.setters[key](self.base[key])
            self.edits.clear()
            self.update_buttons()
            self.render()
            self.refresh()
            self.toast(message)

        def render(self):
            state = {**self.base, **self.edits}
            dark = state["theme"] == DARK or (state["theme"] == "system" and self.style.get_dark())
            personal = self.themes.get(state["theme"])
            if personal:
                bg, fg, accent, selected = personal[1]
                css = (f".ming-ime .preview.personal {{background: {bg}; color: {fg};}}"
                       f".ming-ime .preview.personal .chosen {{background: {accent}; color: {selected};}}")
                self.colors.load_from_data(css.encode())
                self.preview.set_css_classes(["preview", "personal"])
            else:
                self.preview.set_css_classes(["preview", "night"] if dark else ["preview"])
            while self.preview.get_first_child():
                self.preview.remove(self.preview.get_first_child())
            head = Gtk.Box()
            head.append(Gtk.Label(label="wang luo", xalign=0, hexpand=True, css_classes=["keys"]))
            head.append(Gtk.Label(label="个人配色示意" if personal else "排版预览  ·  拼音",
                                  xalign=1, ellipsize=3, css_classes=["keys"]))
            self.preview.append(head)
            viewport = Gtk.ScrolledWindow(max_content_height=204, propagate_natural_height=True)
            line = Gtk.Box(orientation=Gtk.Orientation.VERTICAL if state["vertical"] else Gtk.Orientation.HORIZONTAL)
            viewport.set_child(line)
            self.preview.append(viewport)
            size = int(state["size"]) if state["size"].isdigit() else 13
            count = int(state["count"]) if state["count"].isdigit() else 5
            for i, word in enumerate("网络 网罗 王洛 网 往 王 望 忘 旺 汪".split()[:count]):
                text = Gtk.Label(xalign=0, valign=Gtk.Align.CENTER,
                                 css_classes=["word", "chosen"] if not i else ["word"])
                text.set_markup(f'<span size="{max(9, min(26, size)) * 1024}"><small>{(i + 1) % 10}.</small> {word}</span>')
                line.append(text)

        def show_engine(self):
            try:
                name, = controller("CurrentInputMethod")
            except (OSError, GLib.Error):
                name = None
            label = {**ENGINES,
                     "": "点击上方试打框查看", None: "未连接"}.get(name, name)
            if self.status.get_subtitle() != label:
                self.status.set_subtitle(GLib.markup_escape_text(label))
            return name

        def refresh(self):
            scheme = {"dark": Adw.ColorScheme.FORCE_DARK, "light": Adw.ColorScheme.FORCE_LIGHT}
            self.style.set_color_scheme(scheme.get(settings.native_theme(), Adw.ColorScheme.DEFAULT))
            self.show_engine()
            protected = settings.private()
            self.protection.set_label("已启用" if protected else "启用保护")
            self.protection.set_sensitive(not protected)
            self.privacy.set_subtitle("已配置关闭云拼音、上屏联想和输入法剪贴板。应用标明的密码框直接输入。"
                                      if protected else "关闭云拼音、上屏联想和输入法剪贴板，并保护应用标明的密码框。")

        def select(self, engine):
            if engine == "rime" and not (settings.data / "rime/build/default.yaml").is_file():
                self.toast("中州韵首次使用时需要准备本地词库，请稍候再输入。")
            self.entry.grab_focus()
            def switch():
                if engine not in active_engines():
                    self.toast("当前组没有此方案，请在高级设置中添加" + ENGINES[engine] + "。")
                    return
                controller("SetCurrentIM", "(s)", engine)
                if self.show_engine() != engine:
                    self.toast("切换失败，请在高级设置中检查当前输入方案。")
            GLib.timeout_add(100, lambda: self.guarded(switch))

        def apply(self):
            def save():
                journal = {}
                applied = reload_settings(settings.apply(self.edits, journal))
                self.journal = journal
                self.previous = {key: self.base[key] for key in self.edits}
                self.base.update(self.edits)
                self.edits.clear()
                self.update_buttons()
                self.refresh()
                self.toast("设置已应用。" if applied else "设置已保存，重新登录后生效。")
            self.guarded(save)

        def protect(self):
            reload_settings(settings.apply({"offline": True}))
            self.base["prediction"] = False
            self.edits.pop("prediction", None)
            self.setters["prediction"](False)
            self.journal.clear()
            self.update_buttons()
            self.refresh()
            self.toast("已保存，请重新登录以完全停用输入法插件。")

        def confirm(self, title, text, callback):
            box = Adw.MessageDialog.new(self, title, text)
            box.add_response("cancel", "取消")
            box.add_response("yes", "确认")
            box.set_default_response("cancel")
            box.set_close_response("cancel")
            box.set_response_appearance("yes", Adw.ResponseAppearance.DESTRUCTIVE)
            box.connect("response", lambda _, answer: self.guarded(callback) if answer == "yes" else None)
            box.present()

        def reset(self):
            edits = {"theme": "system", "size": 13, "count": 5, "shortcut": TRIGGERS[0],
                     "vertical": False, "hint": True, "prediction": False, "symbols": False, "preedit": PREEDIT_MODES[0],
                     "chinese": True, "paired": False, "offline": True, "typo": True,
                     "correction": "None", "wubi_order": "Freq", "wubi_learning": True, "wubi_count": 5,
                     **dict.fromkeys(FUZZY, False)}
            applied = reload_settings(settings.apply(edits))
            window = Window(self.get_application())
            window.present()
            window.toast("已恢复默认设置。" if applied else "已保存，重新登录后生效。")
            self.destroy()

        def clear(self):
            action("pinyin/clearalldict")
            controller("Save")
            self.toast("已清空拼音学习记录。")

        def open_rime(self):
            folder = settings.data / "rime"
            folder.mkdir(mode=0o700, parents=True, exist_ok=True)
            subprocess.Popen(["xdg-open", str(folder)])

        def chooser(self, importing):
            mode = Gtk.FileChooserAction.OPEN if importing else Gtk.FileChooserAction.SAVE
            label = "导入" if importing else "导出"
            dialog = Gtk.FileChooserNative.new(label + "拼音词库", self, mode, label, "取消")
            if not importing:
                dialog.set_current_name("铭言学习词库.txt")

            def response(dialog, code):
                if code != Gtk.ResponseType.ACCEPT:
                    return
                path = dialog.get_file().get_path()
                if not path:
                    self.toast("请选择本地文件。")
                    return

                def convert_file():
                    try:
                        if importing:
                            count = settings.import_dict(Path(path))
                            try:
                                action("pinyin/dictmanager")
                                msg = f"已导入 {count} 条词语。"
                            except OSError:
                                msg = "词库已导入，重新登录后生效。"
                        else:
                            controller("Save")
                            settings.export_dict(Path(path))
                            msg = "学习词库已导出。"
                    except FileExistsError:
                        msg = "同名词库已存在，请先更改文件名。"
                    except (OSError, ValueError, subprocess.SubprocessError, GLib.Error):
                        msg = "词库操作失败，请检查文件格式、权限和输入法状态。"
                    GLib.idle_add(self.toast, msg)
                threading.Thread(target=convert_file, daemon=True).start()

            dialog.connect("response", response)
            dialog.show()

    def activate(app):
        if app.get_active_window():
            app.get_active_window().present()
            return
        provider = Gtk.CssProvider()
        provider.load_from_data(CSS)
        Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(), provider,
                                                  Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        window = Window(app)
        window.present()
        window.entry.grab_focus()

    app = Adw.Application(application_id="os.ming.InputPreferences")
    app.connect("activate", activate)
    return app.run([sys.argv[0]])


if __name__ == "__main__":
    raise SystemExit(main())
