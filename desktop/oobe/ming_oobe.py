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
#   3. 按 `oobe_model.resume_page()` 还原当前页面或首个未答步骤
#   4. 通过“稍后设置”或完整引导写入完成标记。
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
import subprocess
import tempfile

import oobe_model as model

#: 契约 §1.4 / §1.15 规定的设置文件（权威路径，`ming-settings` 独占写入）。
SETTINGS_RELPATH = ".config/ming/settings.json"

#: OOBE 自己的进度（**不是**契约的 settings 键 —— 见 oobe_model 里"布尔步骤缺口"的说明）。
PROGRESS_RELPATH = ".local/state/ming/oobe-progress.json"

#: 版本号来源（`modules/01_base.sh` 的 `configure_os_identity()` 只写这个文件）。
OS_RELEASE_PATH = "/etc/os-release"
FIRST_RUN_HELPER = "/usr/libexec/ming-first-run"

#: 窗口尺寸。OOBE 是"第一次开机就要看懂"的界面，给足空间。
WINDOW_WIDTH = 996
WINDOW_HEIGHT = 596
ART = pathlib.Path(__file__).resolve().with_name("oobe-art27")
WALLPAPER = pathlib.Path("/usr/share/backgrounds/ming/terrace.png")


# --- 设置文件读写（原子写 + flock）------------------------------------------

def _settings_path(home=None):
    if home is None and os.environ.get("XDG_CONFIG_HOME"):
        return pathlib.Path(os.environ["XDG_CONFIG_HOME"]) / "ming/settings.json"
    return pathlib.Path(home or pathlib.Path.home()) / SETTINGS_RELPATH


def _progress_path(home=None):
    if home is None and os.environ.get("XDG_STATE_HOME"):
        return pathlib.Path(os.environ["XDG_STATE_HOME"]) / "ming/oobe-progress.json"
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
    except (FileNotFoundError, NotADirectoryError, UnicodeDecodeError):
        return {}
    except OSError:
        return {}
    try:
        data = json.loads(raw)
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def _replace_json(path, data):
    fd, temporary = tempfile.mkstemp(prefix=path.stem + "-", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle, ensure_ascii=False, indent=2, sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        # 在持久化跨槽位完成确认前，确保目录项也已提交。
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(temporary)


def save_settings(settings, settings_path=None):
    """兼容原有完整保存入口，原子替换并保持私有权限。"""
    path = pathlib.Path(settings_path) if settings_path else _settings_path()
    try:
        with _lock(path, fcntl.LOCK_EX):
            _replace_json(path, settings)
        return True
    except OSError:
        return False


def record_choice(path, step=None, value=None, version=None, *, dock_layout=None):
    """锁内读取最新值并只合并本次选择。损坏的配置不得被空字典覆盖。"""
    path = pathlib.Path(path)
    with _lock(path, fcntl.LOCK_EX):
        try:
            current = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            current = {}
        if not isinstance(current, dict):
            raise ValueError("设置文件不是对象")
        if dock_layout is not None:
            dock = current.setdefault("dock", {})
            if not isinstance(dock, dict) or dock_layout not in ("split", "classic", "unified"):
                raise ValueError("无法识别任务栏设置")
            dock["layout"] = dock_layout
            current.pop("dock.layout", None)
        if step is not None:
            current = model.apply_step(current, step, value)
        if version is not None:
            current = model.finish(current, version)
            language = current["oobe"].get("language")
            if not isinstance(language, str) or not language.strip():
                current["oobe"]["language"] = LANGUAGE_ENFORCED
        _replace_json(path, current)
        return current


def notify_completion(action, helper=FIRST_RUN_HELPER):
    """仅传送本机完成事件。缺失或失败时，settings.json 仍是有效完成凭据。"""
    if action not in ("finish", "skip"):
        raise ValueError("未知的完成操作")
    if not os.path.isfile(helper) or not os.access(helper, os.X_OK):
        return
    try:
        subprocess.run([helper, action], timeout=2, check=True,
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        sys.stderr.write("ming-oobe: 未能写入额外的本机完成记录。\n")


def complete_setup(path, version, action):
    """写入失败不得发出完成事件。外部程序在释放设置锁后运行。"""
    saved = record_choice(path, version=version)
    notify_completion(action)
    return saved


def login_protection():
    """Informational only. The screen locker performs separate checks at both ends."""
    try:
        result = subprocess.run(["/usr/libexec/ming-login-state"], stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                check=True, timeout=3)
    except (OSError, subprocess.SubprocessError):
        return "unavailable"
    return {b"password\n": "password", b"empty\n": "empty", b"deferred\n": "deferred"}.get(result.stdout, "unavailable")


def open_settings(page):
    """用户主动操作才打开系统设置；登录、取消及错误处理都留在已有的账户页。"""
    if page not in ("network", "account"):
        return False
    for program in ("/usr/local/bin/ming-settings", "/usr/bin/ming-settings"):
        if os.access(program, os.X_OK):
            try:
                subprocess.Popen([program, "--page", page], close_fds=True,
                                 stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL)
                return True
            except OSError:
                continue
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
        _replace_json(path, progress)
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
    model.STEP_LANGUAGE: ("选择语言", "本版本的界面使用简体中文。其他语言暂不可用。"),
    # ⚠ 第二个"撒谎"（同一轮复核发现）：原文写「系统时间会按这个时区显示。」
    #   但全仓**没有任何地方调 `timedatectl set-timezone`** —— OOBE 只是把值写进
    #   `settings.json` 的 `oobe.timezone`，而 `ming-session` 也不读它。
    #   （`modules/01_base.sh` 只有构建时的 `timedatectl set-ntp true`，与时区无关。）
    #   OOBE 以普通用户运行，`timedatectl set-timezone` 需要提权 ——
    #   所以"应用时区"属 M6 系统集成，不在本轮范围。**文案必须先诚实。**
    model.STEP_TIMEZONE: ("设置时区",
                          "时区会被记录下来。系统时间目前由安装器设定，"
                          "暂时还不能在这里切换。"),
    model.STEP_THEME: ("选择桌面外观", "以后可以在「设置 → 外观与指针」里调整。"),
    model.STEP_CARE: ("关怀模式",
                      "字更大、对比度更高、动画更少。\n给长辈用，或屏幕看着累时打开。"),
    model.STEP_STORAGE: ("认识「我的存储」",
                         "在文件管理器里查看本机文件，插入的 U 盘会单独显示。"),
    model.STEP_SCALLION: ("连接 Scallion 账户",
                          "登录后，支持的应用可以共享订阅和额度。离线也能使用本机，"
                          "系统更新无需登录。"),
    model.STEP_QUICKSTART: ("快速上手", "从桌面底部的任务栏开始。"),
}

QUICK_TIPS = (
    ("开始菜单与智能搜索", "在开始菜单输入关键词找应用，选择「智能搜索」继续查找。"),
    ("控制中心", "点击任务栏上的时间，打开控制中心。"),
    ("应用商店与系统更新", "在应用商店找软件，在「设置 → 系统更新」检查系统版本。"),
)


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

    def picture(name, size):
        image = Gtk.Image.new_from_file(str(ART / (name + ".svg")))
        image.set_pixel_size(size)
        image.set_valign(Gtk.Align.CENTER)
        return image

    def label(value, css=""):
        item = Gtk.Label(label=value, xalign=0, wrap=True)
        if css:
            item.add_css_class(css)
        return item

    def column(spacing=0):
        return Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=spacing)

    class OobeWindow(Gtk.ApplicationWindow):
        def __init__(self, application):
            super().__init__(application=application, title="欢迎使用 Ming OS")
            self.set_decorated(False)
            self.add_css_class("welcome27")
            monitors = Gdk.Display.get_default().get_monitors()
            geo = monitors.get_item(0).get_geometry()
            self.set_default_size(geo.width, geo.height)
            self.fullscreen()
            compact = geo.width < 1200 or geo.height < 800
            if compact:
                self.add_css_class("compact")
            self.connect("close-request", self._on_close_request)
            keys = Gtk.EventControllerKey()
            keys.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
            keys.connect("key-pressed", self._key_pressed)
            keys.connect("key-released", self._key_released)
            self.add_controller(keys)
            self._report = None
            self._report_escape = False
            self.shortcut = False
            self.save_failed = False
            self.step = None

            # 缩小壁纸再放大，只在启动时解码一次背景，避免持续的全屏模糊。
            stage = Gtk.Overlay()
            self.set_child(stage)
            background = Gtk.Box()
            if WALLPAPER.is_file():
                try:
                    from gi.repository import GdkPixbuf
                    small = GdkPixbuf.Pixbuf.new_from_file_at_scale(
                        str(WALLPAPER), 60, 42, True)
                    background = Gtk.Picture.new_for_pixbuf(small)
                    if hasattr(Gtk, "ContentFit"):
                        background.set_content_fit(Gtk.ContentFit.COVER)
                except (GLib.Error, ImportError) as exc:
                    warn("无法读取壁纸：%s" % exc)
            stage.set_child(background)
            veil = Gtk.Box()
            veil.add_css_class("veil")
            stage.add_overlay(veil)
            width = min(WINDOW_WIDTH, geo.width - (64 if compact else 80))
            height = min(WINDOW_HEIGHT, geo.height - 54)
            card = Gtk.Box(halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER)
            card.set_size_request(width, height)
            card.add_css_class("card")
            stage.add_overlay(card)
            self._card = card

            landscape = column()
            landscape.add_css_class("landscape")
            landscape.set_size_request(round(width * .48), -1)
            landscape.set_visible(geo.width >= 900)
            brand = Gtk.Box(spacing=13, halign=Gtk.Align.START)
            brand.add_css_class("brand")
            brand.append(picture("app-mark", 41))
            brand.append(label("Ming OS　27 · 青岚流光"))
            landscape.append(brand)
            card.append(landscape)
            right = column()
            right.set_hexpand(True)
            right.set_margin_start(34 if compact else 50)
            right.set_margin_end(34 if compact else 50)
            right.set_margin_top(42 if compact else 54)
            right.set_margin_bottom(24 if compact else 30)
            card.append(right)
            header = Gtk.Box(spacing=7)
            header.append(label("初次设置", "stage-title"))
            self._dots = []
            for _ in model.STEPS:
                dot = Gtk.Box(valign=Gtk.Align.CENTER)
                dot.add_css_class("dot")
                self._dots.append(dot)
                header.append(dot)
            right.append(header)
            self._scroll = Gtk.ScrolledWindow(vexpand=True)
            self._scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
            self._content = column()
            self._scroll.set_child(self._content)
            right.append(self._scroll)

            self._hint = label("", "oobe-hint")
            self._hint.set_visible(False)
            right.append(self._hint)
            footer = Gtk.Box(spacing=6)
            self._skip_button = Gtk.Button(label="稍后设置")
            self._skip_button.connect("clicked", self._skip)
            footer.append(self._skip_button)
            self._back_button = Gtk.Button(label="上一步")
            self._back_button.connect("clicked", self._on_back)
            footer.append(self._back_button)
            footer.append(Gtk.Box(hexpand=True))
            row = Gtk.Box(spacing=12)
            self._next_title = label("开始设置")
            row.append(self._next_title)
            row.append(picture("arrow-right", 20))
            self._next_button = Gtk.Button(child=row)
            self._next_button.add_css_class("primary")
            self._next_button.connect("clicked", self._on_next)
            footer.append(self._next_button)
            right.append(footer)
            self.set_default_widget(self._next_button)
            links = Gtk.Box(spacing=8)
            links.add_css_class("links")
            links.set_margin_top(18 if compact else 26)
            for name, title, step in (("accessibility", "辅助功能", model.STEP_CARE),
                                      ("languages", "简体中文", model.STEP_LANGUAGE)):
                link = Gtk.Box(spacing=7)
                link.append(picture(name, 18))
                link.append(label(title, "note"))
                btn = Gtk.Button(child=link)
                btn.connect("clicked", self._jump, step)
                links.append(btn)
            links.append(Gtk.Box(hexpand=True))
            links.append(label("Esc 稍后设置", "note"))
            self._links = links
            right.append(links)

        def _on_close_request(self, _window):
            if self._report is not None:
                self._dismiss_report()
                return True
            if model.is_completed(state["settings"]):
                return False
            self._flash_hint("可按 Esc 稍后设置，或继续完成引导。")
            return True

        def _key_pressed(self, _controller, key, _code, modifiers):
            # This controller runs before the focused widget. A held Escape
            # must not repeat through the report into "skip first setup".
            if key == Gdk.KEY_Escape and self._report_escape:
                return True
            if self._report is not None:
                if key == Gdk.KEY_Escape:
                    self._report_escape = True
                    self._dismiss_report()
                    return True
                return bool(modifiers & Gdk.ModifierType.ALT_MASK and
                            key in (Gdk.KEY_Left, Gdk.KEY_s, Gdk.KEY_S))
            if (modifiers & Gdk.ModifierType.ALT_MASK and key == Gdk.KEY_Left
                    and self.step in model.STEPS):
                self._on_back(None)
                return True
            if (key == Gdk.KEY_Escape or
                    (modifiers & Gdk.ModifierType.ALT_MASK and key in (Gdk.KEY_s, Gdk.KEY_S))):
                self._skip()
                return True
            return False

        def _key_released(self, _controller, key, *_):
            if key == Gdk.KEY_Escape:
                self._report_escape = False

        def _flash_hint(self, message):
            self._hint.set_text(message)
            self._hint.set_visible(True)

        def _jump(self, _button, step):
            self.shortcut = True
            self.refresh(step)

        def _open_settings(self, _button, page):
            if not open_settings(page):
                self._flash_hint("设置暂时打不开。可以离线继续，稍后再到设置中心连接。")
            elif page == "account":
                self._next_title.set_text("继续")

        def _welcome(self):
            self._content.append(label("你好，欢迎使用 Ming OS", "title"))
            # A skipped setup is never a request to change login protection.
            protection = login_protection()
            if protection in ("empty", "deferred"):
                self._content.append(label(
                    "建议设置本机密码。当前只能遮屏，任何人都能唤醒并查看文件。", "oobe-body"))
                options = Gtk.Box(spacing=8)
                protect = Gtk.Button(label="设置本机密码")
                protect.connect("clicked", self._open_settings, "account")
                options.append(protect)
                later = Gtk.Button(label="暂不设置，继续")
                later.connect("clicked", self._on_next)
                options.append(later)
                self._content.append(options)
                self._next_title.set_text("继续")
            elif protection == "password":
                self._content.append(label(
                    "登录和解锁使用你设置的本机密码，与云账户相互独立。", "oobe-body"))
            else:
                self._content.append(label(
                    "可在「设置 · Ming 账户」确认本机登录和锁屏保护。", "oobe-body"))
            for i, (name, title, note, step) in enumerate((
                    ("wifi", "连接网络", "选择无线网络，也可以离线继续。", None),
                    ("palette", "选择桌面外观", "选择主题，也可以开启关怀模式。", model.STEP_THEME),
                    ("folders", "认识「我的存储」", "了解本机文件和外接设备的位置。", model.STEP_STORAGE))):
                row = Gtk.Box(spacing=16)
                art = picture(name, 21)
                art.add_css_class("tile")
                row.append(art)
                details = column(4)
                details.append(label(title, "preview-title"))
                details.append(label(note, "description"))
                row.append(details)
                btn = Gtk.Button(child=row)
                btn.add_css_class("preview")
                if i:
                    btn.add_css_class("divided")
                if step:
                    btn.connect("clicked", self._jump, step)
                else:
                    btn.connect("clicked", self._open_settings, "network")
                self._content.append(btn)

        def refresh(self, step=None):
            entering_done = step == model.STEP_DONE
            if step is None:
                step, self.shortcut = model.resume_page(state["settings"], state["progress"])
            self.step = step
            self.save_failed = False
            self.choice_unsaved = False
            self._skip_button.set_label("稍后设置")
            self._clear_content()
            self._hint.set_visible(False)
            welcome = step == model.STEP_WELCOME
            done = step == model.STEP_DONE
            index = 0 if welcome else min(model.step_index(step), len(self._dots) - 1)
            for i, dot in enumerate(self._dots):
                (dot.add_css_class if i == index else dot.remove_css_class)("current")
            self._back_button.set_visible(not welcome and not done)
            self._back_button.set_label("返回" if self.shortcut else "上一步")
            self._skip_button.set_visible(not done)
            self._links.set_visible(welcome)
            self._next_title.set_text("开始设置" if welcome else "开始使用" if done
                                      else "返回欢迎页" if self.shortcut else
                                      "跳过登录" if step == model.STEP_SCALLION else
                                      "完成" if step == model.STEP_QUICKSTART else "下一步")
            if welcome:
                self._welcome()
            elif done:
                self._render_done()
            else:
                self._render_step(step)
            if not done or entering_done:
                state["progress"] = model.progress_page(state["progress"], step, self.shortcut)
                if not save_progress(state["progress"], progress_path_obj) and not done:
                    self._flash_hint("无法记录当前步骤。可以继续，下次可能需要重新确认。")
            self._scroll.get_vadjustment().set_value(0)
            self._next_button.grab_focus()

        def _clear_content(self):
            child = self._content.get_first_child()
            while child is not None:
                following = child.get_next_sibling()
                self._content.remove(child)
                child = following

        def _add_heading(self, step):
            title, description = STEP_COPY[step]
            self._content.append(label(title, "title"))
            self._content.append(label(description, "oobe-body"))

        def _add_choices(self, step, options, current, disabled_values=()):
            """一组单选（Gtk.CheckButton + group）。

            `disabled_values`：其中列出的值**可见但不可点**。
            为什么"可见但置灰"而不是"直接隐藏"：
              用户看到完整列表才知道"以后会支持"；藏起来只会让人以为这系统
              天生只认中文。而置灰必须配正文解释（`STEP_COPY` 里写明了原因），
              否则小白会一直点它。
            """
            if current not in [v for v, _title in options]:
                current = options[0][0]
            state["choice"] = current
            group = []
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
            disabled_values = tuple(disabled_values)
            for value, title in options:
                button = Gtk.CheckButton()
                button.set_child(label(title))
                if group:
                    button.set_group(group[0])
                group.append(button)
                if current is not None and value == current:
                    button.set_active(True)
                # 置灰必须在 set_active 之后：置灰不会阻止 toggled 回调，
                # 而我们要保证 `current` 那一项仍然写进 state["choice"]。
                if value in disabled_values:
                    button.set_sensitive(False)
                    button.set_tooltip_text("本版本暂不支持")
                # 用闭包把 value 绑进回调（lambda 默认参数避免晚绑定）
                button.connect("toggled", self._on_choice_toggled, value)
                box.append(button)
            self._content.append(box)

        def _on_choice_toggled(self, button, value):
            if button.get_active():
                self._choose(value)

        def _choose(self, value):
            # 用户主动改变选项就保存，但不推进游标。返回或突然断电后仍见原选择。
            state["choice"] = value
            self.choice_unsaved = not self._persist(self.step, value)

        def _render_appearance(self, oobe):
            # 欢迎页快捷入口和正常流程共用此页。
            self._add_heading(model.STEP_THEME)
            appearance = state["settings"].get("appearance")
            existing = appearance.get("theme") if isinstance(appearance, dict) else None
            current = oobe.get("theme_choice") or existing or "auto"
            self._add_choices(model.STEP_THEME, THEME_CHOICES, model.normalize_theme(current))
            source = pathlib.Path(__file__).resolve().parents[2] / "assets"
            if (not ART.with_name("ming_dock_layout27.py").exists()
                    and (source / "ming_dock_layout27.py").is_file() and str(source) not in sys.path):
                sys.path.insert(0, str(source))
            from ming_dock_layout27 import build_picker
            dock = load_settings(settings_path_obj).get("dock")
            initial = dock.get("layout") if isinstance(dock, dict) else None
            self.dock_picker = build_picker(self, initial=initial, save=self._save_layout)
            self._content.append(self.dock_picker)

        def _save_layout(self, mode):
            try:
                state["settings"] = record_choice(settings_path_obj, dock_layout=mode)
            except (ValueError, OSError):
                self._flash_hint("未能保存任务栏布局。请重试，或稍后在设置中更改。")
                return False
            return True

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
                self._render_appearance(oobe)
            elif step == model.STEP_CARE:
                self._add_heading(step)
                switch = Gtk.Switch()
                care = state["settings"].get("care")
                existing = isinstance(care, dict) and care.get("enabled") is True
                switch.set_active(bool(oobe.get("care_choice", existing)))
                switch.connect("notify::active",
                               lambda widget, _p: self._choose(bool(widget.get_active())))
                state["choice"] = switch.get_active()
                row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
                row.append(Gtk.Label(label="开启关怀模式"))
                row.append(switch)
                self._content.append(row)
            elif step == model.STEP_STORAGE:
                self._add_heading(step)
                self._content.append(label("从任务栏打开「我的存储」，查找文档、图片和下载。", "oobe-body"))
                self._content.append(label("旧硬盘中的资料可在「磁盘与保存位置」里只读打开。", "oobe-body"))
                source = pathlib.Path(__file__).resolve().parents[2] / "assets"
                if (not ART.with_name("ming_disk_preview.py").is_file()
                        and (source / "ming_disk_preview.py").is_file() and str(source) not in sys.path):
                    sys.path.insert(0, str(source))
                from ming_disk_preview import disk_button
                disks = disk_button(Gtk, GLib)
                disks.set_halign(Gtk.Align.START)
                self._content.append(disks)
                self._content.append(label("你可以离线使用本机，无需登录云账户。", "oobe-body"))
                report = Gtk.Button(label="查看本机兼容性", halign=Gtk.Align.START)
                report.connect("clicked", self._compatibility)
                self._content.append(report)
                self._content.append(label("此项可跳过。检查仅在本机运行，不会上传资料。", "oobe-body"))
            elif step == model.STEP_SCALLION:
                self._add_heading(step)
                self._content.append(label("在「设置 → Ming 账户」选择「浏览器登录」。"
                                           "如果网络不可用或登录失败，可以跳过，稍后再试。", "oobe-body"))
                account = Gtk.Button(label="打开账户设置", halign=Gtk.Align.START)
                account.add_css_class("connect-account")
                account.connect("clicked", self._open_settings, "account")
                self._content.append(account)
            elif step == model.STEP_QUICKSTART:
                self._add_heading(step)
                for title, note in QUICK_TIPS:
                    self._content.append(label(title, "preview-title"))
                    self._content.append(label(note, "oobe-body"))

        def _compatibility(self, opener):
            if self._report is not None:
                return
            try:
                import ming_compat_report27
                content, close = ming_compat_report27.build_content(self._dismiss_report)
            except (ImportError, AttributeError, OSError, ValueError, RuntimeError):
                self._flash_hint("暂时无法显示报告。可继续设置，稍后从“硬件与诊断”打开。")
                return

            # A fullscreen X11 parent has no reliable transient placement.
            # Let GTK center the report inside the existing stage instead.
            shade = column()
            shade.add_css_class("report-shade")
            panel = Gtk.Box(orientation=Gtk.Orientation.VERTICAL,
                            accessible_role=Gtk.AccessibleRole.DIALOG,
                            valign=Gtk.Align.CENTER, halign=Gtk.Align.CENTER, vexpand=True)
            panel.update_property([Gtk.AccessibleProperty.LABEL, Gtk.AccessibleProperty.MODAL],
                                  ["兼容性报告", True])
            panel.add_css_class("report-panel")
            panel.set_overflow(Gtk.Overflow.HIDDEN)
            panel.set_size_request(min(660, self.get_width() - 32),
                                   min(640, self.get_height() - 32))
            panel.append(label("兼容性报告", "report-title"))
            close.add_css_class("primary")
            panel.append(content)
            shade.append(panel)
            self._report = shade, opener
            self.set_default_widget(None)
            self._card.set_sensitive(False)
            self.get_child().add_overlay(shade)
            close.grab_focus()

        def _dismiss_report(self):
            if self._report is None:
                return
            shade, opener = self._report
            self._report = None
            self.get_child().remove_overlay(shade)
            self._card.set_sensitive(True)
            self.set_default_widget(self._next_button)
            opener.grab_focus()

        def _render_done(self):
            self._content.append(label("准备就绪", "title"))
            self._content.append(label("Ming OS 已设置完成。", "oobe-body"))
            self._content.append(label("以后可以在设置中心调整主题、字号和指针。"))

        def _persist(self, step=None, value=None, completion=None):
            try:
                if completion:
                    state["settings"] = complete_setup(settings_path_obj, state["version"], completion)
                else:
                    state["settings"] = record_choice(settings_path_obj, step, value)
            except (ValueError, OSError):
                warn("无法保存设置。")
                self._flash_hint("无法保存设置，请检查配置文件、可用空间和写入权限。")
                return False
            self.choice_unsaved = False
            return True

        def _flush_choice(self):
            if self.step == model.STEP_THEME and not self.dock_picker.commit():
                return False
            return not self.choice_unsaved or self._persist(self.step, state["choice"])

        def _skip(self, _button=None):
            if (self.save_failed or model.is_completed(state["settings"])
                    or (self._flush_choice() and self._persist(completion="skip"))):
                self.get_application().quit()
                return
            # 只读介质、磁盘已满或损坏的 JSON 都不应把用户困在全屏引导中。
            self.save_failed = True
            self._skip_button.set_label("本次不保存")
            self._flash_hint("设置未保存。可先进入桌面，下次登录时会再次提示。")

        def _on_back(self, _button):
            if not self._flush_choice():
                return
            previous = model.previous_page(self.step, self.shortcut)
            self.shortcut = False
            self.refresh(previous)

        def _on_next(self, _button):
            step = self.step
            if step == model.STEP_DONE:
                self._skip()
                return
            if step == model.STEP_QUICKSTART:
                if self._persist(completion="finish"):
                    state["progress"] = model.progress_mark(state["progress"], step)
                    self.refresh(model.STEP_DONE)
                return
            if step == model.STEP_THEME and not self.dock_picker.commit():
                return
            if step in model.CHOICE_STEPS and not self._persist(step, state["choice"]):
                return
            if step in model.STEPS:
                state["progress"] = model.progress_mark(state["progress"], step)
            following = model.following_page(step, self.shortcut)
            self.shortcut = False
            self.refresh(following)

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
                self.window._next_button.grab_focus()
            else:
                self.window.present()

        def _load_css(self):
            """首次登录的独立样式。

            **不用 tokens**：OOBE 在 `ming-tokens-gen` 首次运行之前就要显示，
            而 tokens 依赖 settings.json —— 这里读 tokens 会形成先有鸡还是先有蛋。
            所以 OOBE 用固定的、高对比度的中性配色（也是"小白友好"的选择）。
            """
            try:
                provider = Gtk.CssProvider()
                css = (ART / "welcome.css").read_text(encoding="utf-8")
                if WALLPAPER.is_file():
                    css += (".welcome27 .landscape { background-image: "
                            "linear-gradient(rgba(234,249,238,.53), transparent 65%), "
                            "url('" + WALLPAPER.as_uri() + "'); }")
                loader = getattr(provider, "load_from_string", None)
                if loader is not None:
                    loader(css)
                else:
                    provider.load_from_data(css.encode("utf-8"))
                display = Gdk.Display.get_default()
                if display is not None:
                    Gtk.StyleContext.add_provider_for_display(
                        display, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
            except (AttributeError, TypeError, OSError) as exc:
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
        page, _shortcut = model.resume_page(settings, progress)
        # 保持旧 CLI 在空配置时返回 language 的约定。
        print(model.STEP_LANGUAGE if page == model.STEP_WELCOME else page)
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
