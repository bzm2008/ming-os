#!/usr/bin/env python3
# 职责：OOBE（首次启动引导）的 GTK4 界面 —— 把 `oobe_model` 的纯逻辑接到屏幕上。
#       读写 settings.json / 进度文件；步骤机与写回映射**全在 oobe_model.py**。
# 契约：docs/design/ming-desktop-config-schema.md
#         §1.15 `oobe`（含"可中断并续做"与"禁止关闭"两条硬要求）
#         §1.4  `appearance.theme`  §1.13 `care.*`  §0.1 未知枚举回退
# 状态：M5 第 1 步
# 负责人：ming-oobe（首次启动引导）
#
# 本文件只做四件事：
#   1. 读/写 `~/.config/ming/settings.json`（原子写 + flock，与 ming-settings-backend 同一套）
#   2. 读/写 OOBE 自己的进度文件 `~/.local/state/ming/oobe-progress.json`
#   3. 按 `oobe_model.next_step()` 决定显示哪一屏
#   4. 拦截 `close-request`，禁止关闭（只允许最小化）
#
# GTK4 踩坑记录（都在这份文件里避开）：
#   · `Gio.ApplicationFlags.DEFAULT_FLAGS` 是 GLib 2.74+ 才有 → 用 `FLAGS_NONE`
#   · GTK4 没有 `Gtk.main()` → 用 `GLib.MainLoop()`
#   · GTK4 没有 `Gtk.IconSize` → 用 `set_pixel_size()`
#   · `add_provider` → `Gtk.StyleContext.add_provider_for_display()`
#   · `subprocess.run(capture_output=)` 是 Python 3.7+ → 用 `stdout=PIPE`


import contextlib
import fcntl
import json
import os
import pathlib
import sys
import tempfile

import oobe_model as model

#: 契约 §1.4 / §1.15 规定的设置文件（权威路径，`ming-settings` 独占写入）。
SETTINGS_RELPATH = ".config/ming/settings.json"

#: OOBE 自己的进度（**不是**契约的 settings 键 —— 见 oobe_model 里"布尔步骤缺口"的说明）。
PROGRESS_RELPATH = ".local/state/ming/oobe-progress.json"

#: 版本号来源（`modules/01_base.sh` 的 `configure_os_identity()` 只写这个文件）。
OS_RELEASE_PATH = "/etc/os-release"

#: 窗口尺寸。OOBE 是"第一次开机就要看懂"的界面，给足空间。
WINDOW_WIDTH = 720
WINDOW_HEIGHT = 520


# --- 设置文件读写（原子写 + flock）------------------------------------------

def _settings_path(home=None):
    return pathlib.Path(home or pathlib.Path.home()) / SETTINGS_RELPATH


def _progress_path(home=None):
    return pathlib.Path(home or pathlib.Path.home()) / PROGRESS_RELPATH


@contextlib.contextmanager
def _lock(settings_path, operation):
    """锁 settings 的同目录兄弟文件。

    与 `assets/ming-settings-backend.py` 的 `_settings_lock()` 同一套做法：
    锁文件与数据同目录共享生命周期；flock 在本地盘可靠（~/.config 一定是本地盘）。
    **不这么做的话**，OOBE 与并发的 `ming-settings` 会互相覆盖（lost update）。
    """
    lock_path = settings_path.parent / (settings_path.name + ".lock")
    settings_path.parent.mkdir(parents=True, exist_ok=True)
    lock_path.touch(exist_ok=True)
    handle = open(lock_path, "r")
    try:
        fcntl.flock(handle.fileno(), operation)
        yield handle
    finally:
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        finally:
            handle.close()


def load_settings(settings_path=None):
    """读 settings.json。文件不存在/损坏 → 返回 ``{}``（**不抛**）。

    OOBE 是第一次开机就跑的东西，**它不能因为配置损坏而起不来** ——
    契约 §4.1 D11 对配置文件损坏的要求是"用默认值启动，一次通知"，
    这里退化为"用空设置"，OOBE 会把该问的重新问一遍。
    """
    path = pathlib.Path(settings_path) if settings_path else _settings_path()
    try:
        with _lock(path, fcntl.LOCK_SH):
            raw = path.read_text(encoding="utf-8")
    except (FileNotFoundError, NotADirectoryError):
        return {}
    except OSError:
        return {}
    try:
        data = json.loads(raw)
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def save_settings(settings, settings_path=None):
    """原子写 settings.json。返回 True/False（**不抛** —— 界面不该因写盘失败崩溃）。

    三步：临时文件 → fchmod 0600（契约 §1.1：用户设置 0600）→ fsync → rename。
    """
    path = pathlib.Path(settings_path) if settings_path else _settings_path()
    try:
        with _lock(path, fcntl.LOCK_EX):
            path.parent.mkdir(parents=True, exist_ok=True)
            fd, temporary = tempfile.mkstemp(prefix="settings-", dir=str(path.parent))
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as handle:
                    json.dump(settings, handle, ensure_ascii=False, indent=2, sort_keys=True)
                    handle.write("\n")
                    handle.flush()
                    os.fsync(handle.fileno())
                os.chmod(temporary, 0o600)
                os.replace(temporary, path)
                temporary = None
            finally:
                if temporary is not None:
                    try:
                        os.unlink(temporary)
                    except OSError:
                        pass
        return True
    except OSError:
        return False


def load_progress(progress_path=None):
    """读进度文件；不可信时返回干净状态（fail-open，最多多问一次）。"""
    path = pathlib.Path(progress_path) if progress_path else _progress_path()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return model.progress_reset()
    return data if model.progress_is_sane(data) else model.progress_reset()


def save_progress(progress, progress_path=None):
    path = pathlib.Path(progress_path) if progress_path else _progress_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, temporary = tempfile.mkstemp(prefix="oobe-", dir=str(path.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(progress, handle, ensure_ascii=False, sort_keys=True)
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, path)
            temporary = None
        finally:
            if temporary is not None:
                try:
                    os.unlink(temporary)
                except OSError:
                    pass
        return True
    except OSError:
        return False


def read_system_version(path=OS_RELEASE_PATH):
    """读系统版本；读不到返回 ``"unknown"``（不抛）。"""
    try:
        text = pathlib.Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return "unknown"
    return model.read_version_from_os_release(text)


# --- 选项数据（写成常量，便于单测与翻译）------------------------------------

#: 语言选项：(BCP-47, 显示名)。契约要 BCP-47。
#:
#: ⚠ **本版本只有 zh-CN 可选**（见 `LANGUAGE_ENFORCED`）。
#: 为什么保留完整列表：契约 §1.15 有 `oobe.language` 键，值是 BCP-47，
#: 将来做 i18n 时这张表直接能用；现在只把不可用的项**置灰**，不删。
LANGUAGE_CHOICES = (
    ("zh-CN", "简体中文"),
    ("zh-TW", "繁體中文"),
    ("en-US", "English (United States)"),
)

#: 本版本唯一真正生效的界面语言。
#:
#: **为什么需要一个常量而不是直接把别的项删掉**：
#:   · 契约 §1.15 要求 `oobe.language` 写 BCP-47 ⇒ 键必须继续写，值是 "zh-CN"
#:   · 用户看到完整列表才知道"以后会支持"，比直接藏起来诚实
#:   · 置灰（而不是隐藏）让"为什么不能选"有解释 —— 正文写明了
LANGUAGE_ENFORCED = "zh-CN"

#: 时区选项：(IANA 名, 显示名)。第一版给中国与常见区。
TIMEZONE_CHOICES = (
    ("Asia/Shanghai", "中国标准时间（北京 / 上海）"),
    ("Asia/Hong_Kong", "香港"),
    ("Asia/Taipei", "台北"),
    ("Asia/Tokyo", "东京"),
    ("Europe/London", "伦敦"),
    ("America/New_York", "纽约"),
)

#: 主题选项：值与 `oobe.theme_choice` / `appearance.theme` 一致（契约 §1.15 / §1.4）。
THEME_CHOICES = (
    ("light", "浅色"),
    ("dark", "深色"),
    ("auto", "跟随时间（18:00–06:00 自动深色）"),
)

#: 每一步的标题与说明（小白友好：说"会发生什么"，不说术语）。
#:
#: ⚠ **文案纪律：只承诺本版本真的做得到的事。**
#:   曾经的缺陷（2026-10-28，第三方复核 C 角发现、PM 逐条核实）：
#:     `STEP_LANGUAGE` 原文写「界面会立即切换成你选的语言。」
#:     但全仓 `gettext` **0 个文件**、`.po` **0 个**、2433 处硬编码中文字面量
#:     ⇒ 用户选 English，界面纹丝不动。**这是对用户撒谎。**
#:   一个"谎报功能"的 Beta 比"功能不全"的 Beta 更危险 ——
#:   用户会以为是自己不会用，而不是软件没做。
#:   护栏测试：`tests/test_oobe_model.py::test_no_i18n_promise_without_gettext`
STEP_COPY = {
    model.STEP_LANGUAGE: ("选择语言",
                          "界面语言将在后续版本支持。本版本界面固定为简体中文，"
                          "你在这里选择的语言会被记录下来。"),
    # ⚠ 第二个"撒谎"（同一轮复核发现）：原文写「系统时间会按这个时区显示。」
    #   但全仓**没有任何地方调 `timedatectl set-timezone`** —— OOBE 只是把值写进
    #   `settings.json` 的 `oobe.timezone`，而 `ming-session` 也不读它。
    #   （`modules/01_base.sh` 只有构建时的 `timedatectl set-ntp true`，与时区无关。）
    #   OOBE 以普通用户运行，`timedatectl set-timezone` 需要提权 ——
    #   所以"应用时区"属 M6 系统集成，不在本轮范围。**文案必须先诚实。**
    model.STEP_TIMEZONE: ("设置时区",
                          "时区会被记录下来。系统时间目前由安装器设定，"
                          "暂时还不能在这里切换。"),
    model.STEP_THEME: ("选择外观", "随时可以在「设置 → 外观」里改。"),
    model.STEP_CARE: ("关怀模式",
                      "字更大、对比度更高、动画更少。\n给长辈用，或屏幕看着累时打开。"),
    model.STEP_ACCOUNT: ("在线账户（可跳过）",
                         "登录后可以同步应用与更新。现在不登录也能正常使用。"),
}


# --- 界面 --------------------------------------------------------------------

def run_gui(settings_path=None, progress_path=None, os_release_path=OS_RELEASE_PATH,
            app_id="os.ming.OOBE"):
    """起 GTK4 界面。返回进程退出码。

    单独抽成函数，便于入口脚本与测试各自调用；无 GTK 时返回 2 而不是抛
    （让 `ming-shell` 能据此判断"OOBE 起不来"并走降级）。
    """
    try:
        import gi
        gi.require_version("Gtk", "4.0")
        gi.require_version("Gdk", "4.0")
        from gi.repository import Gdk, Gio, GLib, Gtk
    except (ImportError, ValueError) as exc:
        sys.stderr.write("ming-oobe: GTK4 不可用（%s），OOBE 无法显示。\n" % (exc,))
        return 2

    settings_path_obj = pathlib.Path(settings_path) if settings_path else _settings_path()
    progress_path_obj = pathlib.Path(progress_path) if progress_path else _progress_path()

    state = {
        "settings": load_settings(settings_path_obj),
        "progress": load_progress(progress_path_obj),
        "version": read_system_version(os_release_path),
        "choice": None,          # 当前屏上用户选中的值
    }

    def warn(message):
        sys.stderr.write("ming-oobe: %s\n" % message)

    class OobeWindow(Gtk.ApplicationWindow):
        """OOBE 主窗口。

        **禁止关闭**（契约 §1.15）：拦 `close-request` 返回 True，只允许最小化。
        例外：`oobe.completed == true` 时允许关闭 —— 这份界面以后也会被手动打开
        做"新功能介绍"，那时候关闭是正常需求。
        """

        def __init__(self, application):
            super().__init__(application=application)
            self.set_title("欢迎使用 Ming OS")
            self.set_default_size(WINDOW_WIDTH, WINDOW_HEIGHT)
            # --- 关闭策略 ---
            self.connect("close-request", self._on_close_request)

            self._root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
            self.set_child(self._root)

            # 顶部：步骤指示（"第 2 步，共 5 步"）
            self._header = Gtk.HeaderBar()
            self._step_label = Gtk.Label()
            self._step_label.add_css_class("oobe-step")
            self._header.pack_end(self._step_label)
            # 最小化按钮：GTK4 用 header 的 minimize-button（CSD 自带）
            self.set_titlebar(self._header)

            # 内容区（每次切换步骤时清空重建）
            self._content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18)
            self._content.set_margin_top(28)
            self._content.set_margin_bottom(28)
            self._content.set_margin_start(40)
            self._content.set_margin_end(40)
            self._content.set_vexpand(True)
            self._root.append(self._content)

            # 底部：上一步 / 下一步
            footer = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
            footer.set_margin_bottom(24)
            footer.set_margin_start(40)
            footer.set_margin_end(40)
            self._back_button = Gtk.Button(label="上一步")
            self._back_button.connect("clicked", self._on_back)
            footer.append(self._back_button)
            spacer = Gtk.Box()
            spacer.set_hexpand(True)
            footer.append(spacer)
            self._next_button = Gtk.Button(label="下一步")
            self._next_button.add_css_class("suggested-action")
            self._next_button.connect("clicked", self._on_next)
            footer.append(self._next_button)
            self._root.append(footer)

        # --- 关闭策略 ---
        def _on_close_request(self, _window):
            if model.is_completed(state["settings"]):
                return False          # 已完成 → 允许关闭（"新功能介绍"场景）
            # 未完成 → 拒绝关闭，只允许最小化。
            # 提示一句，避免用户以为"点了没反应"。
            self._flash_hint("首次设置还没完成 —— 可以点右上角最小化，随时回来继续。")
            return True

        def _flash_hint(self, text):
            try:
                toast = Gtk.Label(label=text)
                toast.add_css_class("oobe-hint")
                self._header.pack_start(toast)
                # 4 秒后移除，避免堆叠
                def remove():
                    parent = toast.get_parent()
                    if parent is not None:
                        parent.remove(toast)
                    return False
                GLib.timeout_add(4000, remove)
            except (AttributeError, TypeError):
                pass

        # --- 渲染 ---
        def refresh(self):
            step = model.next_step(state["settings"], state["progress"])
            if step == model.STEP_DONE:
                self._render_done()
                return
            index = model.step_index(step)
            total = len(model.STEPS)
            self._step_label.set_text("第 %d 步，共 %d 步" % (index + 1, total))
            self._back_button.set_sensitive(index > 0)
            self._next_button.set_label("完成" if step == model.STEP_ACCOUNT else "下一步")
            self._next_button.set_sensitive(step != model.STEP_ACCOUNT)
            self._render_step(step)

        def _clear_content(self):
            child = self._content.get_first_child()
            while child is not None:
                following = child.get_next_sibling()
                self._content.remove(child)
                child = following

        def _add_heading(self, step):
            title, description = STEP_COPY[step]
            heading = Gtk.Label()
            heading.set_markup("<span size='xx-large' weight='bold'>%s</span>"
                               % GLib.markup_escape_text(title))
            heading.set_halign(Gtk.Align.START)
            self._content.append(heading)
            body = Gtk.Label(label=description)
            body.set_halign(Gtk.Align.START)
            body.set_wrap(True)
            body.add_css_class("oobe-body")
            self._content.append(body)

        def _add_choices(self, step, options, current, disabled_values=()):
            """一组单选（Gtk.CheckButton + group）。

            `disabled_values`：其中列出的值**可见但不可点**。
            为什么"可见但置灰"而不是"直接隐藏"：
              用户看到完整列表才知道"以后会支持"；藏起来只会让人以为这系统
              天生只认中文。而置灰必须配正文解释（`STEP_COPY` 里写明了原因），
              否则小白会一直点它。
            """
            group = []
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
            disabled_values = tuple(disabled_values)
            for value, label in options:
                button = Gtk.CheckButton(label=label)
                if group:
                    button.set_group(group[0])
                group.append(button)
                if current is not None and value == current:
                    button.set_active(True)
                # 置灰必须在 set_active 之后：置灰不会阻止 toggled 回调，
                # 而我们要保证 `current` 那一项仍然写进 state["choice"]。
                if value in disabled_values:
                    button.set_sensitive(False)
                    button.set_tooltip_text("本版本暂不支持，将在后续版本提供")
                # 用闭包把 value 绑进回调（lambda 默认参数避免晚绑定）
                button.connect("toggled", self._on_choice_toggled, value)
                box.append(button)
            if current is None and group:
                group[0].set_active(True)
                state["choice"] = options[0][0]
            self._content.append(box)

        def _on_choice_toggled(self, button, value):
            if button.get_active():
                state["choice"] = value

        def _render_step(self, step):
            self._clear_content()
            oobe = state["settings"].get("oobe")
            oobe = oobe if isinstance(oobe, dict) else {}
            state["choice"] = None

            if step == model.STEP_LANGUAGE:
                self._add_heading(step)
                # 本版本只有 `LANGUAGE_ENFORCED` 生效，其余**可见但置灰**。
                # 为什么强制把 current 定成 enforced（而不是照 settings 里存的）：
                #   如果老 settings 里留着 "en-US"，照读会让界面上"English 被选中"
                #   —— 那正是本 bug 的原形（选了英文但界面没变）。
                #   现在固定选中 zh-CN，让"当前生效的就是中文"这件事**在界面上自洽**。
                others = tuple(v for v, _ in LANGUAGE_CHOICES if v != LANGUAGE_ENFORCED)
                self._add_choices(step, LANGUAGE_CHOICES, LANGUAGE_ENFORCED,
                                  disabled_values=others)
            elif step == model.STEP_TIMEZONE:
                self._add_heading(step)
                self._add_choices(step, TIMEZONE_CHOICES, oobe.get("timezone") or "Asia/Shanghai")
            elif step == model.STEP_THEME:
                self._add_heading(step)
                self._add_choices(step, THEME_CHOICES, oobe.get("theme_choice") or "auto")
            elif step == model.STEP_CARE:
                self._add_heading(step)
                switch = Gtk.Switch()
                switch.set_active(bool(oobe.get("care_choice")))
                switch.connect("notify::active",
                               lambda widget, _p: state.__setitem__(
                                   "choice", bool(widget.get_active())))
                state["choice"] = bool(oobe.get("care_choice"))
                row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
                row.append(Gtk.Label(label="开启关怀模式"))
                row.append(switch)
                self._content.append(row)
            elif step == model.STEP_ACCOUNT:
                self._add_heading(step)
                note = Gtk.Label(label="这一步可以跳过 —— 直接点右上角最小化，以后再登录。")
                note.set_halign(Gtk.Align.START)
                note.set_wrap(True)
                self._content.append(note)

        def _render_done(self):
            self._clear_content()
            self._step_label.set_text("完成")
            self._back_button.set_sensitive(False)
            self._next_button.set_label("开始使用")
            self._next_button.set_sensitive(True)
            heading = Gtk.Label()
            heading.set_markup("<span size='xx-large' weight='bold'>准备就绪</span>")
            heading.set_halign(Gtk.Align.START)
            self._content.append(heading)
            body = Gtk.Label(
                # ⚠ 只列**设置里真的有的页**。
                # 曾经的缺陷：原文写「随时可以在「设置」里修改语言、时区和外观」，
                # 而设置页只有 11 个（home/account/network/storage/appearance/
                # update/display/care/advanced/hardware/restore）——
                # **没有语言页，也没有时区页。** 用户照着去找，找不到，
                # 只会以为系统坏了。三件里两件是假的。
                # 现在只承诺外观（appearance 页确实存在，见 ming-settings.py）。
                label="Ming OS %s 已设置完成。\n"
                      "外观（主题 / 字号 / 光标）随时可以在「设置 → 外观」里修改。"
                      % state["version"])
            body.set_halign(Gtk.Align.START)
            body.set_wrap(True)
            self._content.append(body)

        # --- 动作 ---
        def _persist(self, step, value):
            """写回 settings + 进度，**每一步完成即落盘**（契约 §1.15）。"""
            state["settings"] = model.apply_step(
                state["settings"], step, value, warn=warn)
            state["progress"] = model.progress_mark(state["progress"], step)
            if not save_settings(state["settings"], settings_path_obj):
                warn("settings.json 写入失败（磁盘满 / 权限不足）；本次 OOBE 继续运行。")
            save_progress(state["progress"], progress_path_obj)

        def _on_back(self, _button):
            step = model.next_step(state["settings"], state["progress"])
            index = model.step_index(step)
            if index <= 0:
                return
            # "上一步"不撤销已写回的值 —— 只是让用户回去改。
            # 因为 next_step 是按已答状态前进的，直接回到上一屏需要临时忽略该步；
            # 第一版用最简单可靠的语义：回到上一屏并从 progress 里移除该步标记，
            # 让用户改完再前进时重新写回。
            previous = model.STEPS[index - 1]
            progress = dict(state["progress"])
            answered = progress.get("answered")
            if isinstance(answered, list) and previous in answered:
                progress["answered"] = [s for s in answered if s != previous]
                state["progress"] = progress
                save_progress(state["progress"], progress_path_obj)
            # 字符串步骤：清空该键，让 next_step 回到它
            oobe = state["settings"].get("oobe")
            if isinstance(oobe, dict):
                key = {model.STEP_LANGUAGE: "language",
                       model.STEP_TIMEZONE: "timezone",
                       model.STEP_THEME: "theme_choice"}.get(previous)
                if key and oobe.get(key):
                    oobe[key] = ""
                    save_settings(state["settings"], settings_path_obj)
            self.refresh()

        def _on_next(self, _button):
            step = model.next_step(state["settings"], state["progress"])
            if step == model.STEP_DONE:
                self.get_application().quit()
                return
            choice = state.get("choice")
            if step == model.STEP_CARE:
                choice = bool(choice)
            elif step == model.STEP_ACCOUNT:
                choice = bool(choice)
            elif choice is None:
                # 没选中（不该发生，渲染时已给默认）→ 不前进，避免写入空值
                self._flash_hint("请先选一项。")
                return
            self._persist(step, choice)
            # 走完最后一步 → 标记完成
            if model.next_step(state["settings"], state["progress"]) == model.STEP_DONE:
                state["settings"] = model.finish(state["settings"], state["version"])
                if not save_settings(state["settings"], settings_path_obj):
                    warn("完成标记写入失败；下次开机可能再次显示 OOBE。")
            self.refresh()

    class OobeApplication(Gtk.Application):
        # GTK4/GLib：DEFAULT_FLAGS 是 2.74+ 的名字，FLAGS_NONE 同值且更早就有。
        def __init__(self):
            super().__init__(application_id=app_id,
                             flags=Gio.ApplicationFlags.FLAGS_NONE)
            self.window = None

        def do_activate(self):
            if self.window is None:
                self.window = OobeWindow(self)
                self._load_css()
                self.window.refresh()
                self.window.present()
            else:
                self.window.present()

        def _load_css(self):
            """最小的内联样式。

            **不用 tokens**：OOBE 在 `ming-tokens-gen` 首次运行之前就要显示，
            而 tokens 依赖 settings.json —— 这里读 tokens 会形成先有鸡还是先有蛋。
            所以 OOBE 用固定的、高对比度的中性配色（也是"小白友好"的选择）。
            """
            try:
                provider = Gtk.CssProvider()
                css = (
                    ".oobe-body { font-size: 15px; opacity: 0.85; }"
                    ".oobe-step { font-size: 13px; opacity: 0.65; }"
                    ".oobe-hint { font-size: 13px; opacity: 0.75; }"
                )
                loader = getattr(provider, "load_from_string", None)
                if loader is not None:
                    loader(css)
                else:
                    provider.load_from_data(css.encode("utf-8"))
                display = Gdk.Display.get_default()
                if display is not None:
                    Gtk.StyleContext.add_provider_for_display(
                        display, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
            except (AttributeError, TypeError) as exc:
                warn("CSS 加载失败（%s）；界面会用 GTK 默认样式。" % (exc,))

    app = OobeApplication()
    # GTK4 没有 Gtk.main()；Gtk.Application.run() 自带主循环。
    return app.run([])


def main(argv=None):
    """入口。返回退出码。

    ``--print-next-step``：不开窗口，只把"下一步是哪一屏"打到 stdout 后退出 ——
    给 `ming-shell` 与测试用（也不需要 GTK）。
    """
    args = list(argv if argv is not None else sys.argv[1:])
    if "--print-next-step" in args:
        settings = load_settings()
        progress = load_progress()
        print(model.next_step(settings, progress))
        return 0
    if "--version" in args:
        print(read_system_version())
        return 0
    if "--help" in args or "-h" in args:
        print("用法: ming-oobe [--print-next-step|--version|--help]")
        return 0
    return run_gui()


if __name__ == "__main__":
    sys.exit(main())
