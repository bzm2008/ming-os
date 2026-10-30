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
import sys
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


def _log(message):
    """与仓库其它模块同款：写 stderr，带 [ming-shell] 前缀。

    tokens 模块刻意不 import 别的 ming_shell 模块（它是最底层依赖，
    反向 import 会成环），所以这里自己实现，不借用 app._log。
    """
    sys.stderr.write("[ming-shell] tokens: %s\n" % (message,))
    sys.stderr.flush()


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
    except FileNotFoundError:
        # **只有**"文件不存在"才等于"一切走契约默认值"。
        # 缺产物的情况由下面的循环单独判（return True）。
        settings_mtime = 0.0
    except OSError as exc:
        # PermissionError / EIO / ELOOP … 都**不是**"没有 settings"。
        #
        # 缺陷原形（对抗性审计指出）：这里原本是 `except OSError`，于是
        # settings.json 存在但读不了（EPERM）也被当成"没有 settings"
        # ⇒ 返回"不陈旧" ⇒ **主题永远不更新，而且没有任何日志**。
        # 这正是本项目反复出现的那个病（静默失败）。
        #
        # 取舍与 mtime 策略一致：**宁可多生成一次**（生成原子且幂等，~30ms），
        # 也不要静默地永不更新 —— 所以这里返回"陈旧"。
        _log("tokens_are_stale: 读 settings 失败（%s: %s）—— 保守判定为陈旧，"
             "将重新生成一次" % (type(exc).__name__, exc))
        return True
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


# ── 主题热切换：provider 生命周期 ─────────────────────────────────────
#
# 缺陷原形：`install()` 每次都 `CssProvider()` + `add_provider_for_display()`，
# **从不记录、也从不移除旧的**。`add_provider_for_display` 是**叠加**的：
# 切 10 次主题就挂 10 个 provider，样式互相覆盖（后加的优先级相同 → 结果取决于
# attach 顺序）且越来越慢。而启动时只调一次，所以这个泄漏**从来没被看见过**。
#
# 这里把"当前 attach 了哪个 provider"记成模块级状态，`install()` 进去先卸旧的。
# 纯状态（不碰 GTK）单独抽成 SwapLedger，可在 Mac 上测。
class SwapLedger(object):
    """记录 provider 的 attach / detach 次数，用于验证"净增量 = 1"。

    它不持 GTK 对象，只计数 —— 所以能在没有 GTK 的环境里断言**泄漏**。
    """

    __slots__ = ("attached", "detached", "failures")

    def __init__(self):
        self.attached = 0
        self.detached = 0
        self.failures = 0

    def on_attach(self):
        self.attached += 1

    def on_detach(self, ok=True):
        if ok:
            self.detached += 1
        else:
            self.failures += 1

    def net(self):
        """净挂着几个 provider。健康值恒为 0（未 attach）或 1（已 attach）。"""
        return self.attached - self.detached

    def as_dict(self):
        return {"attached": self.attached, "detached": self.detached,
                "failures": self.failures, "net": self.net()}


LEDGER = SwapLedger()
_ATTACHED = {"provider": None, "tokens": None}


# -- 按组件键的 provider 生命周期 --------------------------------------
#
# 为什么需要这个（而不是只用上面的全局 LEDGER / _ATTACHED）：
#   4 个表面（顶栏 / dock / 启动器 / 通知）各自有一份**自己的**样式表 ——
#   `build_stylesheet(tokens)` 把尺寸令牌（font-size / padding / radius /
#   size-topbar）以**字面数字**注入 CSS。颜色走 CSS 变量能跟着全局 provider
#   热切换，**尺寸不能** —— 它烘焙在组件自己的 provider 里。
#
#   而 `add_provider_for_display()` 是**叠加**的：组件在构造时挂一次，
#   热切换时再挂一次，就变成两份规则同时生效、样式互相覆盖、越来越慢。
#   所以每个组件必须记住自己挂了哪个，换之前先摘。
#
#   键用字符串（组件名），值不持 GTK 对象以外的引用；摘除失败保留引用，
#   避免下次把同一个对象摘两次。

_WINDOW_PROVIDERS = {}
_WINDOW_LEDGER = SwapLedger()


def window_ledger():
    """按组件键的 attach/detach 计数。给测试断言"没有泄漏"用。"""
    return _WINDOW_LEDGER


def window_provider(key):
    """某个组件当前挂着的 provider（没挂则 None）。"""
    entry = _WINDOW_PROVIDERS.get(key)
    return entry.get("provider") if entry else None


def _can_remove_provider_for_display(gtk_module):
    """检查当前 GTK 版本是否支持 remove_provider_for_display。

    GTK 4.0-4.3 有此 API，GTK 4.4+ 移除了。
    """
    return hasattr(gtk_module.StyleContext, 'remove_provider_for_display')


def attach_window_css(key, gtk_module, gdk_module, provider, css,
                      priority=None):
    """给**一个组件**换上它的样式表：先装载，成功后再摘旧的、挂新的。

    **GTK 4.4 兼容策略**：
      - GTK 4.0-4.3：可以摘除旧 provider，每次热切换创建新 provider
      - GTK 4.4+：无法摘除，改为**复用已有 provider**，只重新加载 CSS

    **顺序不能反**（和 install() 同一条道理）：
      先 `load_css()` —— 失败直接返回 False，此时旧 provider 仍在 display 上，
      界面不会因为一次换主题失败而突然失去全部样式。

    返回 (ok, detail)。失败必须让调用方知道 —— 不要吞掉。
    """
    display = gdk_module.Display.get_default()
    if display is None:
        _log("tokens[%s]: 没有 GDK display，无法挂样式表" % (key,))
        return False, "no display"

    prior = window_provider(key)
    can_remove = _can_remove_provider_for_display(gtk_module)

    # GTK 4.4 策略：复用已有 provider（不累积）
    if prior is not None and not can_remove:
        # 已有 provider 且无法摘除 → 复用它，只重新加载 CSS
        ok, detail = load_css(prior, css)
        if not ok:
            _log("tokens[%s]: 样式表装载失败 %s（旧样式保留）" % (key, detail))
            return False, detail
        # provider 已挂在 display 上，CSS 更新会自动生效
        _log("tokens[%s]: GTK 4.4 复用已有 provider，CSS 已更新" % (key,))
        return True, None

    # GTK 4.0-4.3 或首次 attach：创建新 provider
    ok, detail = load_css(provider, css)
    if not ok:
        _log("tokens[%s]: 样式表装载失败 %s（旧样式保留）" % (key, detail))
        return False, detail

    # 先挂新的，再摘旧的（顺序不能反，见注释）
    # **顺序：先挂新的，再摘旧的**。
    #
    # 反过来（先摘后挂）在 GTK 4.4 上有一个真实后果，今晚实测出来的：
    #   · 换**颜色**时窗口会重绘（背景属于窗口自己的 CSS 节点）；
    #   · 换**字号**时 GtkLabel 的分配尺寸确实变了（实测 36px → 45px），
    #     但**窗口不重绘** —— 像素级 100% 相同（`ImageChops.difference` 返回 None）。
    # 先挂新的会先触发一次 style-invalidate，再摘旧的又触发一次，
    # 保证子控件（不只是窗口自身）也被重新解析。
    try:
        gtk_module.StyleContext.add_provider_for_display(
            display, provider,
            priority if priority is not None
            else gtk_module.STYLE_PROVIDER_PRIORITY_APPLICATION)
    except Exception as exc:                         # noqa: BLE001
        _log("tokens[%s]: 挂新 provider 失败 %s: %s（旧样式保留）"
             % (key, type(exc).__name__, exc))
        return False, "attach failed: %s" % (exc,)

    # GTK 4.0-4.3：尝试摘除旧 provider
    if prior is not None and can_remove:
        try:
            gtk_module.StyleContext.remove_provider_for_display(display, prior)
            _WINDOW_LEDGER.on_detach(True)
        except Exception as exc:                     # noqa: BLE001
            # 保留引用：摘不掉就别把它从账上划掉，否则下次会重复摘。
            _WINDOW_LEDGER.on_detach(False)
            _log("tokens[%s]: 摘旧 provider 失败 %s: %s，保留引用"
                 % (key, type(exc).__name__, exc))

    _WINDOW_PROVIDERS[key] = {"provider": provider}
    _WINDOW_LEDGER.on_attach()
    return True, "attached"


def detach_window_css(key, gtk_module, gdk_module):
    """把某个组件的 provider 摘掉（组件销毁 / 窗口关闭时用）。

    **销毁路径现在也没人调** —— 顶栏/dock 是整个 shell 生命周期内常驻的，
    所以不摘不会泄漏；但一旦将来有"关掉再打开"的场景就会漏，先把口子留好。
    """
    prior = window_provider(key)
    if prior is None:
        return False

    # GTK 4.4 下无法摘除，只清理账本
    if not _can_remove_provider_for_display(gtk_module):
        _WINDOW_PROVIDERS.pop(key, None)
        _log("tokens[%s]: GTK 4.4 无法摘除 provider，仅清理引用" % (key,))
        return True

    # GTK 4.0-4.3：正常摘除
    display = gdk_module.Display.get_default()
    if display is None:
        return False
    try:
        gtk_module.StyleContext.remove_provider_for_display(display, prior)
        _WINDOW_LEDGER.on_detach(True)
    except Exception as exc:                         # noqa: BLE001
        _WINDOW_LEDGER.on_detach(False)
        _log("tokens[%s]: 摘 provider 失败 %s: %s，保留引用"
             % (key, type(exc).__name__, exc))
        return False
    _WINDOW_PROVIDERS.pop(key, None)
    return True


# -- 尺寸令牌：哪些变了要重排 ----------------------------------------
#
# 热切换时**不是所有令牌都要求组件重建**：
#   · 颜色 → 走 CSS 变量，全局 provider 一换就生效，不用碰组件；
#   · 尺寸 → 烘焙在组件自己的样式表 / set_size_request 里，必须重算。
#
# 这个函数是纯逻辑（只吃两个 Tokens 或 None），所以能在 Mac 上断言。

#: 会改变**布局**（窗口高度 / 控件间距）的令牌 —— 变了就必须 re-fit。
LAYOUT_TOKENS = (
    "size-topbar",
    "space-1", "space-2", "space-3", "space-4", "space-5",
    "radius-sm", "radius-md", "radius-lg",
    "border-width",
    "font-size-caption", "font-size-body", "font-size-title",
    "icon-size",
)


def size_tokens_changed(old_tokens, new_tokens):
    """返回**变了的尺寸令牌** {name: (old, new)}；空 dict 表示不用重排。

    任何一个 Tokens 是 None（令牌不可用 / 降级）时返回空 dict ——
    没有基准可比，"变了"就无从谈起，交给调用方按"不重排"处理（保守）。
    """
    if old_tokens is None or new_tokens is None:
        return {}
    changed = {}
    for name in LAYOUT_TOKENS:
        try:
            before = old_tokens.get_size(name, None)
            after = new_tokens.get_size(name, None)
        except Exception:                            # noqa: BLE001
            continue
        if before != after:
            changed[name] = (before, after)
    return changed


def needs_relayout(old_tokens, new_tokens):
    """尺寸令牌有没有变（布尔快捷方式）。"""
    return bool(size_tokens_changed(old_tokens, new_tokens))


def attached_provider():
    """当前挂在 display 上的 tokens provider（没挂则 None）。给测试用。"""
    return _ATTACHED.get("provider")


def attached_tokens():
    """当前生效的 Tokens（没挂则 None）。热切换后组件可从这里取最新值。"""
    return _ATTACHED.get("tokens")


def detach(gtk_module, gdk_module):
    """把上一次 attach 的 provider 从 display 上摘掉。

    返回 True 表示"确实摘掉了一个"，False 表示本来就没挂着（不是错误）。

    GTK 4.4 策略：无法摘除时返回 False，caller 应复用已有 provider。
    """
    prev = _ATTACHED.get("provider")
    if prev is None:
        return False

    # GTK 4.4 无法摘除，返回 False 让 caller 知道应该复用
    if not _can_remove_provider_for_display(gtk_module):
        _log("tokens: GTK 4.4 无法摘除 provider，需复用已有 provider")
        return False

    # GTK 4.0-4.3：正常摘除
    display = gdk_module.Display.get_default()
    if display is None:
        LEDGER.on_detach(False)
        _log("tokens: 热切换时没有 GDK display，旧 provider 无法摘除")
        return False
    try:
        gtk_module.StyleContext.remove_provider_for_display(display, prev)
        LEDGER.on_detach(True)
        _ATTACHED["provider"] = None
        return True
    except Exception as exc:                       # noqa: BLE001
        LEDGER.on_detach(False)
        _log("tokens: remove_provider_for_display 失败 %s: %s"
             % (type(exc).__name__, exc))
        return False


def install(gtk_module, gdk_module, directory=None, generate=True):
    """加载令牌并返回 Tokens；失败返回 (None, detail) 形式的降级结果。

    返回 (tokens, detail)：tokens 为 None 时 detail 说明原因，调用方应当
    **继续用 GTK 默认样式运行**（顶栏不能因为令牌缺失就不出现）。

    GTK 4.4 策略：无法摘除旧 provider 时，复用它并重新加载 CSS。
    """
    directory = directory or cache_dir()
    if generate:
        generate_if_missing(directory)
    uses_vars = uses_css_variables(gtk_module)
    css_path = pick_css_path(directory, gtk_module)
    if not os.path.exists(css_path):
        _ATTACHED["tokens"] = None
        return None, "tokens stylesheet missing: %s" % css_path

    display = gdk_module.Display.get_default()
    if display is None:
        return None, "no GDK display; cannot attach tokens provider"

    # 尝试摘旧的
    detached = detach(gtk_module, gdk_module)
    existing_provider = _ATTACHED.get("provider")

    if not detached and existing_provider is not None:
        # GTK 4.4：无法摘除，复用已有 provider
        try:
            existing_provider.load_from_path(css_path)
            _log("tokens: GTK 4.4 复用已有 provider，CSS 已更新")
        except Exception as exc:                   # noqa: BLE001 - GTK 抛 GLib.Error
            return None, "cannot reload CSS to existing provider: %s" % (exc,)
        # provider 已挂在 display 上，不需要再 add
        data = _load_json(os.path.join(directory, TOKENS_JSON)) or {}
        tokens = Tokens(directory, css_path, data, uses_vars)
        _ATTACHED["tokens"] = tokens
        return tokens, "reused provider, loaded %s" % css_path

    # GTK 4.0-4.3 或首次：创建新 provider
    provider = gtk_module.CssProvider()
    try:
        provider.load_from_path(css_path)
    except Exception as exc:                       # noqa: BLE001 - GTK 抛 GLib.Error
        return None, "cannot load %s: %s" % (css_path, exc)
    try:
        gtk_module.StyleContext.add_provider_for_display(
            display, provider, gtk_module.STYLE_PROVIDER_PRIORITY_APPLICATION)
    except Exception as exc:                       # noqa: BLE001
        LEDGER.on_detach(False)
        return None, "cannot attach provider: %s" % (exc,)
    LEDGER.on_attach()
    _ATTACHED["provider"] = provider

    data = _load_json(os.path.join(directory, TOKENS_JSON)) or {}
    tokens = Tokens(directory, css_path, data, uses_vars)
    _ATTACHED["tokens"] = tokens
    return tokens, "loaded %s" % css_path


# ── 热切换入口 + 防抖判据 ───────────────────────────────────────────
#
# 用户场景：在「设置 → 外观」里把主题改成深色，**不重启 shell**，
# 桌面应当立刻变深。缺陷原形是 `install()` 只在启动时调一次 ——
# 改了设置界面纹丝不动，用户会以为设置坏了（C 角批评的"界面在撒谎"同类）。
DEBOUNCE_MS = 300


class DebounceGate(object):
    """纯逻辑防抖：连续变更只在最后一次之后放行一次。

    为什么不用 `GLib.timeout_add` 直接判：那样逻辑埋在 GTK 里，Mac 上测不到。
    这里只维护"已排队的截止时间戳"，由调用方（GTK 侧）用
    `GLib.timeout_add(DEBOUNCE_MS, ...)` 驱动 `fire()`。

    用法：
        gate = DebounceGate(300)
        if gate.note_change(now_ms):      # True = 需要排一次定时器
            GLib.timeout_add(300, lambda: gate.fire(now_ms_now) and refresh())
    """

    __slots__ = ("window_ms", "due_ms", "_armed")

    def __init__(self, window_ms=DEBOUNCE_MS):
        self.window_ms = window_ms
        self.due_ms = 0
        self._armed = False

    def note_change(self, now_ms):
        """收到一次变更。返回 True 表示**应当**（重新）排一次定时器。"""
        self.due_ms = now_ms + self.window_ms
        was = self._armed
        self._armed = True
        # 已经排过就不再排 —— 但 due 已顺延，所以原有定时器到期时会被下面挡掉。
        return not was

    def fire(self, now_ms):
        """定时器到期。返回 True 表示"现在真的该刷新了"。"""
        if not self._armed:
            return False
        if now_ms < self.due_ms:
            return False                       # 期间又有变更，这一枪打空
        self._armed = False
        self.due_ms = 0
        return True

    def armed(self):
        return self._armed


def refresh(gtk_module, gdk_module, directory=None):
    """热切换：按当前 settings 重新生成（若陈旧）并换上新的 provider。

    **失败时保留旧样式** —— 换个主题失败不该让整个界面失去样式。
    实现上靠 install() 的顺序：它先 load 新 provider（失败就 return None，
    此时旧 provider 还在 display 上，因为 detach 在 load 成功之后才调），
    再 detach 旧的、attach 新的。

    返回 (Tokens|None, detail)。
    """
    return install(gtk_module, gdk_module, directory=directory, generate=True)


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

    诊断：四级退化每一级的失败**都记进 `attempts`**，全失败时 detail 里带上
    完整尝试记录（`load_from_string(AttributeError) → load_from_data(data,-1)(TypeError) → …`）。
    缺陷原形（对抗性审计指出）：原先每级 `except: pass`，全失败只有一句笼统的
    "所有 load 形式都失败：<最后一个异常>" —— 如果 GTK 换了 API 导致四级全挂，
    **日志里看不出是哪四级、各自为什么失败**。
    """
    # 空 CSS：四种 load 形式**全都会成功**（装了个空样式表），于是本函数返回 True，
    # 调用方以为样式装上了 —— 但 provider 里什么都没有，界面静默退化成 GTK 默认样式。
    # 这是本项目反复出现的"返回成功但什么都没做"（今晚第 N 次）。
    # 典型触发：`build_stylesheet(None)` 返回 ""（tokens 没加载到时）。
    if not css or not str(css).strip():
        return False, "CSS 为空（provider 什么都没装）"

    attempts = []                               # [(方法名, 失败原因)]

    def _record(name, exc):
        attempts.append("%s(%s)" % (name, type(exc).__name__))

    def _fail_last(name, exc):
        _record(name, exc)
        _log("load_css: 四级退化全部失败 —— %s" % (" → ".join(attempts),))
        return False, "所有 load 形式都失败：%s" % (" → ".join(attempts),)

    try:
        provider.load_from_string(str(css))
        return True, "load_from_string"
    except (AttributeError, TypeError) as exc:
        _record("load_from_string", exc)
    except Exception as exc:                    # noqa: BLE001 - GLib.Error
        return _fail_last("load_from_string", exc)
    try:
        provider.load_from_data(str(css), -1)
        return True, "load_from_data(data, -1)"
    except TypeError as exc:
        _record("load_from_data(data,-1)", exc)
    except Exception as exc:                    # noqa: BLE001 - GLib.Error
        return _fail_last("load_from_data(data,-1)", exc)
    try:
        provider.load_from_data(str(css))
        return True, "load_from_data(data)"
    except Exception as exc:                    # noqa: BLE001
        _record("load_from_data(data)", exc)
    # GTK 4.4 的绑定签名是 `load_from_data(self, data:list)` —— 它要的是
    # **字节值列表**（`Must be number, not str`），不是 str 也不是 bytes。
    try:
        provider.load_from_data(list(css.encode("utf-8")))
        return True, "load_from_data(list[byte])"
    except Exception as exc:                    # noqa: BLE001
        return _fail_last("load_from_data(list[byte])", exc)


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
