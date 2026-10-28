# 职责：把 ming-tokens-gen 的产物加载进 GTK —— 顶栏的颜色与尺寸**必须**来自
#       令牌，不许在 Python 里硬编码色值。
# 契约：docs/design/ming-desktop-config-schema.md（§5 设计令牌 ming-ui-tokens）
#       §5.1 产物路径；§5.9 规则 5/6/7/8（幂等、同源、失败不覆盖）
# 状态：M3 第 1 步（只做"加载 + 取色 + 尺寸"；运行时热更新留给后续）
# 负责人：ming-shell（桌面外壳）
#
# --- 为什么必须分两条路径（实测结论，不是推测）---
#
# GTK 4.16 起支持 CSS 自定义属性（`:root { --x: ... }` + `var(--x)`）。
# 4.14 及更早**不支持**：
#   `:root { }`      → "Unknown name of pseudo-class"（4.14 不认 :root）
#   `* { --x: red; }`→ "No property named \"--x\""（4.14 不支持自定义属性）
#   `@define-color a #F4F7F3;` → ✅ 通过（只收**颜色**值）
# 生成器因此产出两份：
#   tokens.css        契约形态（:root + --ming-*），需要 GTK >= 4.16
#   tokens-gtk414.css 兜底（@define-color --ming-color-*，字面值）
# 本模块按 Gtk.get_major_version()/get_minor_version() 选一份。
#
# **4.14 下怎么"引用"令牌而不硬编码色值**：
# tokens-gtk414.css 里颜色令牌叫 `--ming-color-topbar-bg`（带 -- 前缀）。
# 在本模块追加的样式表里用 **`@--ming-color-topbar-bg`** 引用它 —— 实测
# （gpuhome, GTK 4.14.5）`@` + 带 `--` 的 define-color 名可以正常解析，
# StyleContext.lookup_color("--ming-color-topbar-bg") 返回
# rgba(255,255,255,0.88) 与 CSS 里的值一致。所以**任何色值都不出现在本文件**。
#
# 非颜色令牌（尺寸/字号/圆角）在 4.14 的 CSS 层**无法**表达成变量，只能：
#   ① 从 tokens.json 读数值 → 以 Python 值的形式下发到控件属性（本模块 get_size）
#   ② 在 CSS 里用生成器写进注释的"当前生效值"作为字面值 —— **不做**，
#      那等于硬编码。本模块一律走 ①。
import json
import os
import shutil
import subprocess

# 生成器的产物名（与 desktop/lib/ming_tokens/cli.py 的常量一致）。
TOKENS_CSS = "tokens.css"
TOKENS_GTK414_CSS = "tokens-gtk414.css"
TOKENS_JSON = "tokens.json"

# 4.16 是 CSS 自定义属性的分界线（GTK 官方文档：Starting with 4.16 ...）。
CSS_VAR_MIN_MINOR = 16

# 兜底尺寸：**仅在令牌缺失时**使用（例如生成器没跑、tokens.json 读不到）。
# 这不是"设计值"，只是"没有令牌时不至于崩"的防御值；正常路径一定拿到令牌。
_FALLBACK = {
    "size-topbar": 32,
    "size-icon-sm": 16,
    "space-1": 4,
    "space-2": 8,
    "space-3": 12,
}


def cache_dir():
    """令牌产物的默认目录：$XDG_CACHE_HOME/ming（回退 ~/.cache/ming）。"""
    base = os.environ.get("XDG_CACHE_HOME")
    if not base:
        base = os.path.join(os.path.expanduser("~"), ".cache")
    return os.path.join(base, "ming")


def uses_css_variables(gtk_module):
    """当前 GTK 是否支持 `:root` + `var()`（即 >= 4.16）。"""
    major = gtk_module.get_major_version()
    minor = gtk_module.get_minor_version()
    if major != 4:
        return major > 4
    return minor >= CSS_VAR_MIN_MINOR


def pick_css_path(directory, gtk_module):
    """按 GTK 版本选样式表：>=4.16 → tokens.css；否则 tokens-gtk414.css。"""
    name = TOKENS_CSS if uses_css_variables(gtk_module) else TOKENS_GTK414_CSS
    return os.path.join(directory, name)


def settings_path():
    """`settings.json` 的默认路径（与 `ming_tokens.settings` 的解析顺序一致）。"""
    base = os.environ.get("XDG_CONFIG_HOME")
    if not base:
        base = os.path.join(os.path.expanduser("~"), ".config")
    return os.path.join(base, "ming", "settings.json")


def tokens_are_stale(directory=None, settings=None):
    """产物是否比 `settings.json` 旧 —— 即"改了主题/关怀模式但 CSS 没更新"。

    为什么需要这个判据：`ming-tokens-gen` 把 dark / care / accent **烘焙进**
    CSS 的 `:root`（见 `ming_tokens/gen.py` 的设计取舍 1），**不是**运行时切
    `.ming-theme-dark` 类（外壳从未用过那些类）。所以 settings 一变就必须重新
    生成 —— 否则用户改了「深色模式」永远看不到任何变化。

    缺陷原形：本函数存在之前，`generate_if_missing()` 见到 `tokens.css` 和
    `tokens-gtk414.css` 同时存在就直接 return True。于是**首次生成之后，主题
    切换永久失效**，而调用方看到的是 `(True, "tokens already present")` ——
    又一个"返回成功但什么都没做"。

    返回 True 表示**需要重新生成**。判据只看 mtime，不做 settings 内容比对：
      · 宁可多生成一次（生成是原子的、幂等的，代价 ~30ms），
      · 也不要漏掉一次真的切换（用户改了设置却没反应，且没有任何日志）。
    """
    directory = directory or cache_dir()
    settings = settings or settings_path()
    try:
        settings_mtime = os.path.getmtime(settings)
    except OSError:
        # 没有 settings.json ⇒ 一切走契约默认值，产物不会因它而陈旧。
        # 缺产物的情况由下面的循环单独判（return True）。
        settings_mtime = 0.0
    newest = 0.0
    for name in (TOKENS_CSS, TOKENS_GTK414_CSS, TOKENS_JSON):
        try:
            newest = max(newest, os.path.getmtime(os.path.join(directory, name)))
        except OSError:
            return True                      # 任一产物缺失 → 必须生成
    return settings_mtime > newest


def generate_if_missing(directory=None, generator=None):
    """产物不存在**或已过期**时调一次 ming-tokens-gen。返回 (ok, detail)。

    不覆盖**新于** settings 的产物（契约 §5.9 规则 6/7：失败不覆盖、幂等）；
    生成器自己也是原子写。找不到生成器只记 detail，由调用方决定是否降级。

    "已过期"见 `tokens_are_stale()` —— 这条是主题/关怀模式能否生效的前提。
    """
    directory = directory or cache_dir()
    css = os.path.join(directory, TOKENS_CSS)
    gtk414 = os.path.join(directory, TOKENS_GTK414_CSS)
    if os.path.exists(css) and os.path.exists(gtk414) and not tokens_are_stale(directory):
        return True, "tokens already present in %s" % directory
    if generator is None:
        generator = shutil.which("ming-tokens-gen")
        if generator is None:
            # 源码树里的入口脚本（未安装时也能跑）。
            here = os.path.dirname(os.path.dirname(os.path.dirname(
                os.path.abspath(__file__))))
            candidate = os.path.join(here, "lib", "ming-tokens-gen")
            if os.path.exists(candidate):
                generator = candidate
    if generator is None:
        return False, "ming-tokens-gen not found; cannot generate tokens"
    try:
        # 用 stdout=/stderr= 而不是 capture_output=：capture_output 是 **Python
        # 3.7** 才有的关键字参数，3.6 上会抛 TypeError，而下面的 except 只接
        # OSError/SubprocessError → TypeError 会一路冒到 do_startup 把外壳打死
        # （验证机 RHEL 8 是 Python 3.6.8）。两者语义完全相同，写法与
        # status_collect._run_command 保持一致。
        proc = subprocess.run([generator], stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, timeout=30)
    except (OSError, subprocess.SubprocessError) as exc:
        return False, "ming-tokens-gen failed: %s" % exc
    if proc.returncode != 0:
        return False, "ming-tokens-gen exit %d: %s" % (
            proc.returncode, (proc.stderr or b"").decode("utf-8", "replace")[-200:])
    return True, "generated tokens into %s" % directory


class Tokens:
    """令牌的只读视图：CSS 已加载进 GTK，非颜色值从 tokens.json 取。"""

    def __init__(self, directory, css_path, data, uses_vars):
        self.directory = directory
        self.css_path = css_path
        self.data = data or {}
        self.uses_vars = uses_vars

    # -- 取尺寸/字号等非颜色令牌 ---------------------------------------
    def get_size(self, name, fallback=None):
        """取以 px 结尾的尺寸令牌，返回 int。name 不带 --ming- 前缀。"""
        raw = self.data.get("--ming-" + name)
        if raw is None:
            if fallback is not None:
                return fallback
            return _FALLBACK.get(name, 0)
        text = str(raw).strip()
        if text.endswith("px"):
            text = text[:-2]
        try:
            return int(float(text))
        except ValueError:
            return _FALLBACK.get(name, 0) if fallback is None else fallback

    def get_raw(self, name, fallback=None):
        """取原始字符串值（如 "rgba(...)" / "180ms"）。"""
        return self.data.get("--ming-" + name, fallback)

    # -- 构造供 CSS 引用的表达式 ---------------------------------------
    def color(self, name):
        """返回**指向令牌**的 CSS 表达式，绝不返回字面色值。

        >=4.16：`var(--ming-<name>)`（契约形态）
        < 4.16：`@--ming-<name>`（引用 tokens-gtk414.css 里的 define-color）
        """
        if self.uses_vars:
            return "var(--ming-%s)" % name
        return "@--ming-%s" % name


def _load_json(path):
    try:
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def install(gtk_module, gdk_module, directory=None, generate=True):
    """加载令牌并返回 Tokens；失败返回 (None, detail) 形式的降级结果。

    返回 (tokens, detail)：tokens 为 None 时 detail 说明原因，调用方应当
    **继续用 GTK 默认样式运行**（顶栏不能因为令牌缺失就不出现）。
    """
    directory = directory or cache_dir()
    if generate:
        generate_if_missing(directory)
    uses_vars = uses_css_variables(gtk_module)
    css_path = pick_css_path(directory, gtk_module)
    if not os.path.exists(css_path):
        return None, "tokens stylesheet missing: %s" % css_path

    provider = gtk_module.CssProvider()
    try:
        provider.load_from_path(css_path)
    except Exception as exc:                       # noqa: BLE001 - GTK 抛 GLib.Error
        return None, "cannot load %s: %s" % (css_path, exc)
    display = gdk_module.Display.get_default()
    if display is None:
        return None, "no GDK display; cannot attach tokens provider"
    gtk_module.StyleContext.add_provider_for_display(
        display, provider, gtk_module.STYLE_PROVIDER_PRIORITY_APPLICATION)

    data = _load_json(os.path.join(directory, TOKENS_JSON)) or {}
    return Tokens(directory, css_path, data, uses_vars), "loaded %s" % css_path


def load_css(provider, css):
    """把 CSS 字符串装进 `Gtk.CssProvider`，**跨 GTK 版本**。

    为什么需要这个函数：`Gtk.CssProvider.load_from_data()` 的 Python 绑定
    参数个数**随 GTK 版本变**：
      · GTK 4.4（验证机）：`load_from_data(self, data)` —— 只接受 1 个参数；
      · GTK 4.12+：`load_from_data(self, data, length)` —— 2 个参数；
      · GTK 4.16+：推荐 `load_from_string(self, string)`。

    产品代码原先**硬写 2 参数形式**，在 GTK 4.4 上直接 TypeError ——
    dock / launcher / panel 三个表面的样式表**一个都没装上**（静默，
    因为调用点外面有 try/except，界面退化成 GTK 默认样式）。
    目标平台 Debian trixie 是 4.18（2 参数可用），但"能用"不代表"该硬写"。

    返回 (ok, detail)。**失败必须让调用方知道** —— 不要吞掉。
    """
    # 空 CSS：四种 load 形式**全都会成功**（装了个空样式表），于是本函数返回 True，
    # 调用方以为样式装上了 —— 但 provider 里什么都没有，界面静默退化成 GTK 默认样式。
    # 这是本项目反复出现的"返回成功但什么都没做"（今晚第 N 次）。
    # 典型触发：`build_stylesheet(None)` 返回 ""（tokens 没加载到时）。
    if not css or not str(css).strip():
        return False, "CSS 为空（provider 什么都没装）"
    try:
        provider.load_from_string(str(css))
        return True, "load_from_string"
    except (AttributeError, TypeError):
        pass
    except Exception as exc:                    # noqa: BLE001 - GLib.Error
        return False, "load_from_string 失败：%s" % (exc,)
    try:
        provider.load_from_data(str(css), -1)
        return True, "load_from_data(data, -1)"
    except TypeError:
        pass
    except Exception as exc:                    # noqa: BLE001 - GLib.Error
        return False, "load_from_data(data, -1) 失败：%s" % (exc,)
    try:
        provider.load_from_data(str(css))
        return True, "load_from_data(data)"
    except (TypeError, Exception):              # noqa: BLE001
        pass
    # GTK 4.4 的绑定签名是 `load_from_data(self, data:list)` —— 它要的是
    # **字节值列表**（`Must be number, not str`），不是 str 也不是 bytes。
    try:
        provider.load_from_data(list(css.encode("utf-8")))
        return True, "load_from_data(list[byte])"
    except Exception as exc:                    # noqa: BLE001
        return False, "所有 load 形式都失败：%s" % (exc,)


def build_stylesheet(tokens):
    """用令牌**引用**拼出顶栏样式表（零字面色值）。

    4.14 下非颜色令牌无法写进 CSS（会退化成硬编码），所以这里只写颜色与
    由 tokens.json 算出的尺寸；尺寸以 f-string 注入 Python 侧读到的令牌值，
    仍然是"来自令牌"，不是设计值。
    """
    topbar_h = tokens.get_size("size-topbar")
    pad = tokens.get_size("space-3")
    radius = tokens.get_size("radius-sm")
    border_w = tokens.get_size("border-width")
    font_caption = tokens.get_size("font-size-caption")

    return """
/* ming-shell 顶栏（M3 第 1 步）。**所有颜色都是令牌引用**：
 * >=GTK4.16 走 var(--ming-*)，4.14 走 @--ming-color-*（define-color）。
 * 尺寸来自 tokens.json（见 ming_shell/tokens.py:get_size）。 */
window.ming-topbar {
  background-color: %(topbar_bg)s;
  color: %(text)s;
  border-bottom: %(border_w)dpx solid %(border)s;
  min-height: %(topbar_h)dpx;
}
window.ming-topbar > * {
  min-height: %(topbar_h)dpx;
}
/* 契约 `:375` topbar.transparent=false —— 背景改成**不透明**的 surface 色。
 *
 * 为什么改背景色而不是 set_opacity：set_opacity 会把文字和图标一起淡化
 * （那是"整体半透明"，不是"背景不透明"）。契约要的是背景实色、前景照旧。
 *
 * 为什么要单独的 class 而不是改 window.ming-topbar：transparent 默认是
 * true（半透明），大多数用户就走默认那条；只有显式关掉时才加这个 class，
 * 不必为少数情况重装整张样式表。 */
window.ming-topbar.ming-topbar-opaque {
  background-color: %(surface)s;
}
.ming-topbar-left, .ming-topbar-right {
  padding-left: %(pad)dpx;
  padding-right: %(pad)dpx;
}
.ming-topbar-clock {
  color: %(text)s;
  font-size: %(font_caption)dpx;
  font-weight: bold;
}
.ming-topbar-clock-ampm {
  color: %(muted)s;
  font-size: %(font_caption)dpx;
}
.ming-topbar-button {
  background: none;
  border: none;
  box-shadow: none;
  color: %(text)s;
  padding: %(pad_sm)dpx;
  border-radius: %(radius)dpx;
  min-height: %(icon_sm)dpx;
  min-width: %(icon_sm)dpx;
}
.ming-topbar-button:hover {
  background-color: %(subtle)s;
}
.ming-topbar-button:active {
  background-color: %(sunken)s;
}
/* --- 状态区（M3 第 3 步）---------------------------------------------
 * 颜色**只**通过 `ming-token-<令牌名>` 类引用令牌：低电量变红 = 换一个类名，
 * 色值仍然只存在于令牌里（零字面色值）。类名由 panel._apply_view() 按
 * status_model 产出的 color_token 拼出。 */
.ming-status-button,
.ming-status-power {
  background: none;
  border: none;
  box-shadow: none;
  color: %(text)s;
  padding: 0 %(pad_sm)dpx;
  border-radius: %(radius)dpx;
  min-height: %(icon_sm)dpx;
}
.ming-status-button:hover,
.ming-status-power:hover {
  background-color: %(subtle)s;
}
.ming-status-text {
  font-size: %(font_caption)dpx;
}
.ming-token-color-text { color: %(text)s; }
.ming-token-color-text-muted { color: %(muted)s; }
.ming-token-color-warning { color: %(warning)s; }
.ming-token-color-danger { color: %(danger)s; }
.ming-token-color-success { color: %(success)s; }
/* --- 关机菜单（Popover，M3 第 3 步）---------------------------------- */
.ming-power-menu {
  padding: %(pad_sm)dpx;
  background-color: %(surface)s;
}
.ming-power-reason {
  color: %(muted)s;
  font-size: %(font_caption)dpx;
  padding: 0 %(pad_sm)dpx %(pad_sm)dpx %(pad_sm)dpx;
}
.ming-power-item,
.ming-power-cancel,
.ming-power-ok {
  background: none;
  border: none;
  box-shadow: none;
  color: %(text)s;
  font-size: %(font_caption)dpx;
  padding: %(pad_sm)dpx %(pad)dpx;
  border-radius: %(radius)dpx;
  min-height: %(icon_sm)dpx;
}
.ming-power-item:hover,
.ming-power-cancel:hover,
.ming-power-ok:hover {
  background-color: %(subtle)s;
}
/* 破坏性动作（关机/重启/注销）用 danger 令牌，不是字面红色。 */
.ming-power-destructive {
  color: %(danger)s;
}
.ming-power-item:disabled {
  color: %(disabled)s;
}
.ming-power-confirm {
  padding: %(pad_sm)dpx;
}
window.ming-topbar-status {
  color: %(muted)s;
  font-size: %(font_caption)dpx;
  padding-right: %(pad)dpx;
}
/* 通知气泡（M3 第 5 步）。背景**必须不透明**（契约 §5.2：
 * color-notification-bg 的注释是"文字不得叠壁纸"）。 */
window.ming-notification {
  background-color: %(notification_bg)s;
  color: %(text)s;
  border: %(border_w)dpx solid %(border)s;
  border-radius: %(radius_lg)dpx;
  box-shadow: %(shadow_lg)s;
}
window.ming-notification.ming-notification-critical {
  border-color: %(danger)s;
  border-left-width: %(critical_bar)dpx;
}
.ming-notification-summary {
  color: %(text)s;
  font-size: %(font_body)dpx;
  font-weight: bold;
}
.ming-notification-text {
  color: %(muted)s;
  font-size: %(font_caption)dpx;
}
.ming-notification-close,
.ming-notification-action {
  background: none;
  border: none;
  box-shadow: none;
  color: %(text)s;
  padding: %(pad_sm)dpx;
  border-radius: %(radius)dpx;
  min-height: %(icon_sm)dpx;
  min-width: %(icon_sm)dpx;
}
.ming-notification-close:hover,
.ming-notification-action:hover {
  background-color: %(subtle)s;
}
.ming-notification-action {
  font-size: %(font_caption)dpx;
}
/* OSD 浮层（M7）。背景必须**不透明**：它盖在窗口/壁纸上，
 * 半透明会让数字看不清（与 color-notification-bg 的口径一致）。 */
window.ming-osd {
  background-color: %(notification_bg)s;
  color: %(text)s;
  border: %(border_w)dpx solid %(border)s;
  border-radius: %(radius_lg)dpx;
  box-shadow: %(shadow_lg)s;
  padding: %(pad)dpx;
}
.ming-osd-body {
  padding: %(pad_sm)dpx;
}
.ming-osd-icon {
  color: %(text)s;
}
.ming-osd-title {
  color: %(muted)s;
  font-size: %(font_caption)dpx;
}
.ming-osd-value {
  color: %(text)s;
  font-size: %(font_body)dpx;
  font-weight: bold;
}
""" % {
        "topbar_bg": tokens.color("color-topbar-bg"),
        "text": tokens.color("color-text"),
        "muted": tokens.color("color-text-muted"),
        "disabled": tokens.color("color-text-disabled"),
        "warning": tokens.color("color-warning"),
        "success": tokens.color("color-success"),
        "surface": tokens.color("color-surface"),
        "border": tokens.color("color-border"),
        "subtle": tokens.color("color-surface-subtle"),
        "sunken": tokens.color("color-surface-sunken"),
        "topbar_h": topbar_h,
        "pad": pad,
        "pad_sm": tokens.get_size("space-1"),
        "radius": radius,
        "border_w": max(1, border_w),
        "font_caption": font_caption,
        "icon_sm": tokens.get_size("size-icon-sm"),
        "notification_bg": tokens.color("color-notification-bg"),
        "danger": tokens.color("color-danger"),
        "radius_lg": tokens.get_size("radius-lg"),
        "shadow_lg": tokens.get_raw("shadow-lg", "none"),
        "font_body": tokens.get_size("font-size-body"),
        # critical 的左侧强调条：2×常规边框（与关怀模式的加粗口径一致）
        "critical_bar": max(1, border_w) * 2,
    }
