# 职责：`os.ming.Shell1` 六个方法的**全部决策逻辑**（纯函数，零 gi / 零 D-Bus /
#       零 GTK），以及 §0.4 三个标准属性的取值规则、§0.5 的调用方授权判定、
#       §1.5 的 dock 可见性状态机（用户意图 vs 实际可见性 + 全屏抑制）。
# 契约：docs/design/ming-desktop-dbus-api.md
#         §0.2 错误码命名空间与 message ≤40 字（第 37-56 行）
#         §0.3 幂等性 I-0 / I-1（第 58-66 行）
#         §0.4 Version/Ready/Owner（第 72-83 行）
#         §0.5 授权模型（第 85-99 行）
#         §1.1-§1.6 六个方法的前置条件/错误/幂等/副作用
# 状态：M3 第 6 步（策略层；D-Bus 适配在 shell_service.py，效果施加在 shell_controller.py）
# 负责人：ming-shell（桌面外壳）
#
# --- 为什么决策必须是"可注入的能力位"而不是硬编码 if False ---
#
# 本步骤的现实是：**OSD（M3 第 4/5 步）还不存在**；`ShowDesktop` 在 M3 第 3 步
# 之前也确实做不到 —— 当时 ming-wm 没有任何改写 `_NET_SHOWING_DESKTOP` 的入口
# （wm.c 只声明与读取 `showing_desktop`，全仓无一处写它）。**该缺口已在 wm 侧
# 修掉**（commit 4d1c4fb：合成器层跳过绘制 + ClientMessage 分支 + 把 atom 列进
# `_NET_SUPPORTED`），所以 shell 侧的能力位改成**运行时探测** `_NET_SUPPORTED`
# （见 wm_supports_showing_desktop），探测到就真的可用、探测不到才报 Unavailable。
# 任务书的纪律是"做不到的必须明确说 NotAvailable，不许假成功"，今晚已经出现
# 太多次"日志说成功、效果没达成"。
#
# 于是把"本构建到底能做什么"做成 ShellState 上的**能力位**（launcher_available /
# osd_available / wm_showing_desktop），决策函数按能力位分支：
#   · 能力位为 False → 返回 §0.2 里语义正确的错误名，并写一行"为什么"的日志
#   · 能力位为 True  → 才返回 ok
# 这样"假成功"不是靠自觉避免，而是**没有代码路径**：想返回 ok 就必须把能力位
# 打开，而两个能力位的取值在 app_gtk.py 里各只有一处，且都是**运行时真实探测**
# （启动器 UI 是否真的建成 / `_NET_SUPPORTED` 里有没有该 atom），不是硬编码
# true —— 变异测试（tests/mutation_check_launcher.py、mutation_check_status.py）
# 会把它改成恒 True 看用例是否变红。
#
# --- 错误名的选择：为什么是 NotSupported / Unavailable，而不是 "NotAvailable" ---
#
# 契约 §0.2（第 42-52 行）只有九个名字，**没有** `os.ming.Error.NotAvailable`。
# 选名字的依据是"对调用方来说哪种处理才对"：
#   · 启动器 / OSD 未实现 → `NotSupported`（"当前构建不支持该操作"，UI 表现是
#     "灰化入口 + 说明"）。用 `Unavailable` 会表达成"后端暂时没起来、稍后重试"，
#     客户端会无限重试一个**本构建永远不会有**的功能。
#   · `ShowDesktop` → `Unavailable`：契约 §1.4 的错误列里**点名**了这条
#     （"ming-wm 不可用 → 无法实现，直接返回"），且 §1.4 降级列明确禁止用
#     "最小化所有窗口"去模拟。**只在 WM 没在 `_NET_SUPPORTED` 里声明该能力时**
#     返回它 —— 声明了就是真能做（SHELL 发 ClientMessage，WM 写属性）。
from . import launcher_model
from . import shell_contract as contract

# 契约 §0.2：message 是"面向电脑小白的中文短句（≤ 40 字，无术语、无堆栈）"。
MAX_MESSAGE_CHARS = 40

# 契约 §1.3 第 150 行：Win 键的 500 ms 去抖窗口（毫秒）。
# 取值**只有一处**：launcher_model.TOGGLE_DEBOUNCE_MS。这里留一个别名是为了
# 让本文件与测试读起来像契约原文，实际值不在这里定义（避免两处数字分叉）。
LAUNCHER_TOGGLE_DEBOUNCE_MS = launcher_model.TOGGLE_DEBOUNCE_MS


# ---------------------------------------------------------------------------
# 决策结果
# ---------------------------------------------------------------------------
class Decision:
    """一次方法调用的决策结果。

    字段与契约的对应：
      ok       —— True 表示方法真的做成了事（返回 `""`）；False 表示必须回错误
      error    —— 失败时的 D-Bus 错误名（**必须**是 §0.2 的九个之一）
      message  —— 面向用户的中文短句（≤40 字，§0.2）
      detail   —— 诊断字符串，走错误的第一个 data 参数（§0.2："必须是非空"）
      log      —— 写进会话日志的一行（排障用；不含用户可见文案）
      signal   —— 成功后要发的信号 (名字, bool 载荷) 或 None（§1.7）
      effect   —— 成功后是否需要**动目标对象**。默认 True；**只有**"ok 但
                  刻意不生效"的两种情况是 False：
                    · §1.5 全屏抑制（意图已记录，窗口不能动）
                    · §1.0 幂等 I-0（状态已符合请求，无需重复施加）
                  为什么需要这个字段：ok 的语义是"调用方可以当作成功"，
                  它**不等于**"现在去改窗口"。两者混在一起就会出现
                  "全屏里返回 ok，然后真的把 dock unmap 了"——正是契约 §1.5
                  硬规则①禁止的事（测试 test_..._fullscreen_records_intent
                  抓的就是这个）。

    为什么 log 与 message 分开：message 是给用户看的（不许出现术语），
    log 是给开发者看的（要能定位）。今晚的教训正是"日志与效果不一致"，
    所以两者都要写，且都由决策函数**同时**产出 —— 不可能只写日志不做事，
    也不可能只做事不写日志。
    """

    __slots__ = ("ok", "error", "message", "detail", "log", "signal", "effect")

    def __init__(self, ok, error=None, message="", detail="", log="",
                 signal=None, effect=True):
        self.ok = ok
        self.error = error
        self.message = message
        self.detail = detail
        self.log = log
        self.signal = signal
        self.effect = bool(effect) and bool(ok)

    def __repr__(self):
        return ("Decision(ok=%r, error=%r, message=%r, detail=%r, log=%r, "
                "signal=%r, effect=%r)" % (self.ok, self.error, self.message,
                                           self.detail, self.log, self.signal,
                                           self.effect))


def success(detail, log="", signal=None, effect=True):
    """方法真的做成了事（D-Bus 返回空值 `""`）。

    effect=False 表示"调用方可以当作成功，但不需要动目标对象"（见 Decision）。
    """
    return Decision(True, detail=detail, log=log, signal=signal, effect=effect)


def failure(error, message, detail, log=""):
    """方法必须回错误。detail 非空（§0.2 要求 data 参数必须是非空字符串）。"""
    return Decision(False, error=error, message=message, detail=detail, log=log)


def validate_decision(decision):
    """静态自检：一条 Decision 是否满足 §0.2 的硬约束。

    返回 problems 列表（空 = 合法）。检查项：
      · ok=True 时**不得**带 error；ok=False 时**必须**带 §0.2 的错误名
      · message ≤ 40 字（§0.2）
      · detail 非空（§0.2："所有 data 参数必须是非空的诊断字符串"）
      · 失败时 message 不得为空（用户必须看到一句话）
    这是"不许假成功 / 不许编造错误名"的机器可读版本，测试会逐条喂给它。
    """
    problems = []
    if decision.ok:
        if decision.error is not None:
            problems.append("成功的结果不该带错误名 %r" % (decision.error,))
    else:
        if decision.error is None:
            problems.append("失败的结果必须带错误名")
        elif not contract.is_contract_error(decision.error):
            problems.append("错误名 %r 不在契约 §0.2 的九个之内"
                            % (decision.error,))
        if not decision.message:
            problems.append("失败时必须给用户一句话（message 为空）")
    if len(decision.message) > MAX_MESSAGE_CHARS:
        problems.append("message 有 %d 字，超过契约 §0.2 的 %d 字上限"
                        % (len(decision.message), MAX_MESSAGE_CHARS))
    if not decision.detail:
        problems.append("detail（data 的第一个参数）不得为空（§0.2）")
    return problems


def desktop_effects(settings):
    """返回 (轻量模式, 减少动效)。关怀与动效偏好独立，不写回用户配置。"""
    settings = settings if isinstance(settings, dict) else {}
    appearance = settings.get("appearance")
    appearance = appearance if isinstance(appearance, dict) else {}
    care = settings.get("care")
    lightweight = appearance.get("lightweight") is True
    reduced = (lightweight or appearance.get("animations") is False
               or (isinstance(care, dict) and care.get("enabled") is True
                   and care.get("motion") != "normal"))
    return lightweight, reduced


def should_launch_oobe(settings):
    """`oobe.completed` 不为 True 时返回 True（键缺失也算未完成）。

    契约 `config-schema.md` §1.15：
      > `oobe.completed = false` 时，`ming-shell` 必须自动拉起 OOBE，
      > 且**禁止**用户关闭它（只能最小化）。

    **为什么用 `is True` 而不是 truthy**：`settings.json` 是纯文本，用户
    （或某次写坏的设置界面）可能把布尔写成字符串 `"false"`、数字 `1`、
    `"0"`。按 Python 的真值语义 `bool("false") is True` —— 一个写坏的
    `"false"` 会让**新装机器跳过引导**，而这台机器上可能连网络都还没配。
    所以只有**严格的 JSON `true`** 才算已完成；其余一律当作未完成。

    反过来讲：判定失误的两个方向代价不对等 ——
      · 误判成"未完成" → 老用户多看一次引导（可跳过，代价小）
      · 误判成"已完成" → 新用户永远见不到引导（代价大）
    所以这里刻意从严。
    """
    if not isinstance(settings, dict):
        return True
    oobe = settings.get("oobe")
    if not isinstance(oobe, dict):
        return True
    return oobe.get("completed") is not True


# ---------------------------------------------------------------------------
# 外壳状态（能力位 + 当前情境）
# ---------------------------------------------------------------------------
class ShellState:
    """决策函数读的**唯一**输入。全部是纯数据，没有 gi 对象、没有窗口句柄。

    两类字段要分清：

    ① **能力位**（本构建能不能做这件事）—— 由 app_gtk.py 在构造时决定，
       本步骤的现实取值见各字段注释。这是"不许假成功"的开关。
    ② **情境**（此刻能不能做这件事）—— 锁屏 / 关机确认 / 全屏计数 / OOBE，
       由运行时事件更新（本步骤只有 SetDockVisible 会读全屏计数）。
    """

    def __init__(self,
                 # -- ① 能力位（本构建的实际能力）--------------------------
                 launcher_available=False,   # 启动器：M3 第 4 步，**尚未实现**
                 osd_available=False,        # OSD：M3 第 4/5 步，**尚未实现**
                 # ming-wm 能否切换 _NET_SHOWING_DESKTOP。M3 第 3 步起由
                 # wm_supports_showing_desktop() 对 `_NET_SUPPORTED` 做**运行时
                 # 探测**（不是硬编码）；探测源与理由见该函数的注释。
                 # 默认 False = "没探测到就是没有"，忘传参数不会变成假成功。
                 wm_showing_desktop=False,
                 dock_present=False,         # dock 是否真的建起来了（第 2 步已实现）
                 # -- ② 情境 --------------------------------------------
                 ready=False,                # §0.4 Ready 属性
                 locked=False,               # 锁屏中（§1.1 → Busy）
                 shutdown_dialog=False,      # 关机确认中（§1.1 → Busy）
                 oobe_complete=True,         # OOBE 已完成（§1.1 → 未完成时 Busy）
                 launcher_visible=False,     # 启动器当前是否可见（§1.2 幂等用）
                 launcher_toggle_ms=None,    # 上次 toggle **生效**的时刻（§1.3 去抖）
                 now_ms=None,                # 当前时刻（§1.3 去抖比较用；None = 未知）
                 dock_visible=True,          # dock **实际**可见性
                 dock_intent=True,           # dock 用户期望可见性（§1.5）
                 fullscreen_count=0,         # 全屏引用计数（§1.5 硬规则）
                 # -- ③ 调用方身份（§0.5）------------------------------
                 dock_allowed_pids=None,     # allowed-peers 里的 pid 集合；None = 文件不可用
                 session_uid=None,           # 会话 uid
                 self_pid=None):             # 本进程 pid
        self.launcher_available = bool(launcher_available)
        self.osd_available = bool(osd_available)
        self.wm_showing_desktop = bool(wm_showing_desktop)
        self.dock_present = bool(dock_present)
        self.ready = bool(ready)
        self.locked = bool(locked)
        self.shutdown_dialog = bool(shutdown_dialog)
        self.oobe_complete = bool(oobe_complete)
        self.launcher_visible = bool(launcher_visible)
        # §1.3 第 150 行：Win 键的 500 ms 去抖。两个字段都是**注入的时钟事实**，
        # 决策函数自己不读时钟（纯函数，否则测不了去抖）。
        self.launcher_toggle_ms = launcher_toggle_ms
        self.now_ms = now_ms
        self.dock_visible = bool(dock_visible)
        self.dock_intent = bool(dock_intent)
        self.fullscreen_count = max(0, int(fullscreen_count or 0))
        self.dock_allowed_pids = dock_allowed_pids
        self.session_uid = session_uid
        self.self_pid = self_pid

    def copy(self, **changes):
        """派生一份改了几个字段的状态（决策函数**不修改**入参，便于断言）。"""
        clone = ShellState()
        clone.__dict__.update(self.__dict__)
        for key, value in changes.items():
            if not hasattr(clone, key):
                raise AttributeError("ShellState 没有字段 %r" % (key,))
            setattr(clone, key, value)
        return clone


# ---------------------------------------------------------------------------
# §1.1 / §1.2 / §1.3 启动器三兄弟
# ---------------------------------------------------------------------------
# 三者的错误集合一样（§1.3 "错误 同 1.1"），前置条件一样（Ready + 无锁屏）。
# 本构建里启动器不存在，所以三条都先撞能力位 —— 这是**故意**的顺序：
# 把能力位判定放在最前面，任何情境下都不可能返回 ok（"假成功"无路径）。

def _launcher_blockers(state, method):
    """§1.1 前置条件：Ready==true；无锁屏；非关机确认；OOBE 已完成。

    返回 (error, message, detail) 或 None（无阻塞）。顺序按 §1.1 的错误列：
    Busy 优先（"当前状态不允许"），因为它是可恢复的（用户退出全屏/完成 OOBE
    再调就行），而 Unavailable/NotSupported 不是。
    """
    if not state.ready:
        return (contract.ERROR_BUSY,
                "桌面还没准备好，请稍等一下",
                "%s: Ready == false（§0.4 前置条件）" % method)
    if state.locked:
        return (contract.ERROR_BUSY,
                "锁屏时不能打开应用列表",
                "%s: 锁屏中（§1.1 Busy）" % method)
    if state.shutdown_dialog:
        return (contract.ERROR_BUSY,
                "正在确认关机，请稍等一下",
                "%s: 关机确认中（§1.1 Busy）" % method)
    if not state.oobe_complete:
        return (contract.ERROR_BUSY,
                "请先完成初始设置",
                "%s: OOBE 未完成（§1.1 Busy）" % method)
    return None


def decide_show_launcher(state):
    """§1.1 `ShowLauncher() → ()`。

    能力位 launcher_available 现在由 **运行时真实探测** 决定
    （app_gtk._attach_launcher 里"UI 是否真的建成了"），不是硬编码。
    能力位为 False → `NotSupported`（本构建确实做不到，**不许**假装成功）；
    能力位为 True → 走契约 §1.1 的前置条件与幂等。

    幂等 I-0（§1.1 第 117 行）：已显示时不做任何事 —— 不重置搜索词、不重播
    动画、不改变选中项，**也不发信号**（§1.7 "仅在状态实际变化时"）。
    """
    if not state.launcher_available:
        return failure(
            contract.ERROR_NOT_SUPPORTED,
            "这个版本还不能打开应用列表",
            "ShowLauncher: 启动器 UI 未建成（launcher_available=False）；"
            "见 app_gtk._attach_launcher 的运行时探测结果",
            log="ShowLauncher -> NotSupported（启动器 UI 未建成）")
    blocker = _launcher_blockers(state, "ShowLauncher")
    if blocker is not None:
        error, message, detail = blocker
        return failure(error, message, detail,
                       log="ShowLauncher -> %s（%s）" % (error, detail))
    if state.launcher_visible:
        # §1.1 幂等 I-0：已显示时不做任何事，也**不发**信号（§1.7 只在变化时发）。
        # effect=False：状态已符合请求，不需要再动窗口。
        return success("ShowLauncher: 已显示，无操作（I-0）",
                       log="ShowLauncher -> ok（已显示，I-0 无操作）",
                       effect=False)
    return success("ShowLauncher: 显示启动器",
                   log="ShowLauncher -> ok（发出 LauncherVisibleChanged(true)）",
                   signal=("LauncherVisibleChanged", True))


def decide_hide_launcher(state):
    """§1.2 `HideLauncher() → ()`。

    §1.2 的幂等 I-0 是"未显示时无操作"——注意它**不是**错误，而是**成功的
    无操作**（effect=False，不发信号）。前提是启动器**真的存在**：能力位为
    False 时仍然必须回 NotSupported，否则调用方会以为关掉了。
    """
    if not state.launcher_available:
        return failure(
            contract.ERROR_NOT_SUPPORTED,
            "这个版本还不能打开应用列表",
            "HideLauncher: 启动器 UI 未建成（launcher_available=False）",
            log="HideLauncher -> NotSupported（启动器 UI 未建成）")
    if not state.launcher_visible:
        # effect=False：本来就没显示，不必再动窗口（§1.2 幂等 I-0）。
        return success("HideLauncher: 未显示，无操作（I-0）",
                       log="HideLauncher -> ok（未显示，I-0 无操作）",
                       effect=False)
    return success("HideLauncher: 隐藏启动器并恢复焦点",
                   log="HideLauncher -> ok（发出 LauncherVisibleChanged(false)）",
                   signal=("LauncherVisibleChanged", False))


def decide_toggle_launcher(state):
    """§1.3 `ToggleLauncher() → ()` —— **Win 键的唯一绑定目标**。

    契约 §1.3 第 150 行硬要求："必须处理按键自动重复：500 ms 内的重复调用
    只生效一次（去抖），否则长按 Win 会疯狂闪烁。"

    去抖判定放在这里（决策层），因为它是"这次调用该不该生效"的判断；真正的
    状态机与时钟在 launcher_model.LauncherVisibility / launcher.py。
    两个时刻都来自 ShellState（注入），决策函数不读时钟。

    被去抖吃掉时：返回 **ok + effect=False + 不发信号**。理由：对调用方
    （ming-wm 的 Win 键转发）来说这不是错误 —— 它只是"这次按键是自动重复"，
    回错误会让 wm 记录一串失败日志；而状态确实没变，所以不发信号。
    """
    if not state.launcher_available:
        return failure(
            contract.ERROR_NOT_SUPPORTED,
            "这个版本还不能打开应用列表",
            "ToggleLauncher: 启动器 UI 未建成（launcher_available=False）",
            log="ToggleLauncher -> NotSupported（启动器 UI 未建成）")
    blocker = _launcher_blockers(state, "ToggleLauncher")
    if blocker is not None:
        error, message, detail = blocker
        return failure(error, message, detail,
                       log="ToggleLauncher -> %s（%s）" % (error, detail))

    if _toggle_is_debounced(state):
        return success("ToggleLauncher: 按键重复，忽略（500 ms 去抖）",
                       log="ToggleLauncher -> ok（去抖：%d ms 内的重复调用）"
                           % LAUNCHER_TOGGLE_DEBOUNCE_MS,
                       effect=False)
    if state.launcher_visible:
        return success("ToggleLauncher: 隐藏启动器",
                       log="ToggleLauncher -> ok（可见→隐藏）",
                       signal=("LauncherVisibleChanged", False))
    return success("ToggleLauncher: 显示启动器",
                   log="ToggleLauncher -> ok（不可见→显示）",
                   signal=("LauncherVisibleChanged", True))


def _toggle_is_debounced(state):
    """§1.3 去抖判定 —— **委托**给 launcher_model.is_toggle_debounced()。

    为什么不在本文件里重写一份：去抖规则只有一条（"距上次生效 <500 ms"），
    两处实现必然分叉，而分叉的表现是"Win 键偶尔失灵/偶尔双触发"。
    launcher_model 是纯逻辑、零 gi，决策层 import 它不会破坏"纯函数"性质。
    """
    return launcher_model.is_toggle_debounced(
        state.launcher_toggle_ms, state.now_ms)


# ---------------------------------------------------------------------------
# §1.4 ShowDesktop —— 能力探测（纯逻辑）
# ---------------------------------------------------------------------------
# `_NET_SUPPORTED` 里声明该提示 = WM 实现了它。这是 EWMH 规定的能力声明，
# 也是**唯一**可信的探测源：
#   · root 上 `_NET_SHOWING_DESKTOP` **属性存在**只说明"WM 写过一次"（多数 WM
#     启动即写 0），把"能力"与"状态"混为一谈；
#   · 还存在"写属性但不处理 ClientMessage"的 WM —— 探测属性存在性会让 SHELL
#     报可用，用户点了却毫无反应（正是任务书禁止的假成功）。
# ming-wm 自 commit 4d1c4fb 起在 ewmh.c:116 把 `_NET_SHOWING_DESKTOP` 列进了
# `_NET_SUPPORTED`，并实现了 ClientMessage 分支（wm.c:2867-2883），所以
# shell 侧**只改探测源**就自动变可用，不需要再动 wm。
SHOWING_DESKTOP_ATOM = "_NET_SHOWING_DESKTOP"
SUPPORTED_ATOMS_PROPERTY = "_NET_SUPPORTED"


def wm_supports_showing_desktop(atom_names):
    """`_NET_SUPPORTED` 的原子名列表里有没有 `_NET_SHOWING_DESKTOP`。

    纯函数（零 gi / 零 X）：调用方负责把 root 属性读成名字列表
    （x11.read_supported_atoms），本函数只做判定，因此在 macOS 上可单测。
    列表为 None / 空 / 含脏元素都安全 —— 只认精确匹配的字符串。
    """
    if not atom_names:
        return False
    for name in atom_names:
        if isinstance(name, bytes):
            try:
                name = name.decode("utf-8", "replace")
            except Exception:                # noqa: BLE001 - 脏数据按"没有"处理
                continue
        if not isinstance(name, str):
            continue
        if name.strip() == SHOWING_DESKTOP_ATOM:
            return True
    return False


# ---------------------------------------------------------------------------
# §1.4 ShowDesktop
# ---------------------------------------------------------------------------
def decide_show_desktop(state):
    """§1.4 `ShowDesktop() → ()` —— **切换** `_NET_SHOWING_DESKTOP`（0↔1）。

    判定顺序 = 契约 §1.4 表格顺序（前置条件 → 错误）：

      ① 前置条件"当前工作区无全屏窗口"不满足 → `Busy`
         （契约 §1.4 第 161 行错误列点名 Busy，理由指向 EWMH §2.9 第 234 行：
          "全屏窗口存在时调用 ShowDesktop() —— **拒绝**并返回 os.ming.Error.Busy"）。
         **前置条件先于能力判定**：全屏是"此刻不能做"，与 WM 有没有实现无关；
         反过来的话，能力位为 False 时用户永远看不到"请先退出全屏"这条真正
         可行动的原因。
      ② 能力位 False（`_NET_SUPPORTED` 里没有 `_NET_SHOWING_DESKTOP`）→
         `Unavailable`（§1.4："ming-wm 不可用 → 无法实现，直接返回"）。
      ③ 否则 ok，效果由 app_gtk.apply_show_desktop() 发 ClientMessage。

    为什么 SHELL 不自己写 root 属性：契约 §1.4 副作用列规定"`ming-wm` 写
    `_NET_SHOWING_DESKTOP`"（§1 第 109 行"该接口不直接操作 X11 属性"；
    ipc-summary 边界表"ming-wm 独占写所有 root 上的 _NET_*"）。SHELL 只发
    客户端消息**请求** WM 切换。§1.4 降级列还禁止用"最小化所有窗口"模拟
    （会丢失还原信息）—— 不做。
    """
    if state.fullscreen_count > 0:
        # §1.4 前置条件 + EWMH §2.9:234：有全屏窗口 → 拒绝，Busy。
        return failure(
            contract.ERROR_BUSY,
            "请先退出全屏应用",
            "ShowDesktop: 存在全屏窗口（fullscreen_count=%d，§1.4 Busy）"
            % state.fullscreen_count,
            log="ShowDesktop -> Busy（全屏计数 %d）" % state.fullscreen_count)
    if not state.wm_showing_desktop:
        return failure(
            contract.ERROR_UNAVAILABLE,
            "桌面暂时不支持这个操作",
            "ShowDesktop: 窗口管理器没有声明 %s 能力"
            "（%s 里没有 %s）；契约 §1.4 规定该属性由 ming-wm 独占写"
            % (SHOWING_DESKTOP_ATOM, SUPPORTED_ATOMS_PROPERTY,
               SHOWING_DESKTOP_ATOM),
            log="ShowDesktop -> Unavailable（%s 未声明 %s）"
                % (SUPPORTED_ATOMS_PROPERTY, SHOWING_DESKTOP_ATOM))
    return success("ShowDesktop: 切换显示桌面（由 ming-wm 写属性）",
                   log="ShowDesktop -> ok（已请求 ming-wm 切换）")


# ---------------------------------------------------------------------------
# §0.5 调用方授权（SetDockVisible 专用）
# ---------------------------------------------------------------------------
def parse_allowed_peers(text):
    """解析 allowed-peers 文件内容 → set[int]。

    格式与 desktop/session/src/session-peers.h 的 ming_peer_set_serialize()
    完全一致：每行一个十进制 pid + '\\n'，空行忽略，禁止其它字符。
    **解析不出来 = 空集合**（fail-closed）—— 与 session-peers.h 的
    "解析不出来 = 谁都不允许"同口径：绝不能因为解析失败退化成放行。

    返回 (pids, problems)。problems 非空表示文件畸形（调用方应记日志并
    按空集合处理，即拒绝一切）。
    """
    pids = set()
    problems = []
    if text is None:
        return pids, ["allowed-peers 内容为 None"]
    for lineno, raw in enumerate(str(text).splitlines(), start=1):
        line = raw.strip()
        if not line:
            continue
        if not line.isdigit():
            problems.append("第 %d 行不是十进制 pid：%r" % (lineno, line))
            continue
        value = int(line)
        # session-peers.h: MING_PEER_PID_MAX = 4*1024*1024；<=0 非法。
        if value <= 0 or value > 4194304:
            problems.append("第 %d 行 pid 越界：%d" % (lineno, value))
            continue
        pids.add(value)
    if problems:
        return set(), problems
    return pids, problems


def authorize_dock_visibility(state, peer_pid, peer_uid):
    """契约 §0.5：`SetDockVisible` 只允许 ming-settings 或用户快捷键调用。

    判定与 session-peers.h 的 ming_peer_authorize() **同一套双条件**：
      ① peer_uid == session_uid（root 例外：运维/取证）
      ② peer_pid 在 allowed-peers 集合里
    额外放行本进程 pid（自检路径）：ming-session 会把组件 pid 写进集合，但
    ming-shell 自己的自检调用不会经过 session 的 spawn 记录。

    返回 (ok, error, message, detail)。ok=False 时 error 是 §0.2 的错误名。
    fail-closed：allowed_pids 为 None（文件读不到）或 peer_pid 非法 → 拒绝。
    """
    if peer_pid is None or int(peer_pid) <= 0:
        return (False, contract.ERROR_NOT_AUTHORIZED,
                "无法确认调用方身份",
                "SetDockVisible: peer_pid 非法（%r），fail-closed" % (peer_pid,))
    peer_pid = int(peer_pid)
    if state.self_pid is not None and peer_pid == int(state.self_pid):
        return (True, None, "", "SetDockVisible: 本进程自检调用，放行")
    if peer_uid is None or state.session_uid is None:
        return (False, contract.ERROR_NOT_AUTHORIZED,
                "无法确认调用方身份",
                "SetDockVisible: 缺 peer_uid 或 session_uid，fail-closed")
    peer_uid = int(peer_uid)
    if peer_uid != 0 and peer_uid != int(state.session_uid):
        return (False, contract.ERROR_NOT_AUTHORIZED,
                "不允许这个程序修改 Dock",
                "SetDockVisible: peer_uid=%d ≠ session_uid=%d（§0.5）"
                % (peer_uid, int(state.session_uid)))
    if state.dock_allowed_pids is None:
        return (False, contract.ERROR_NOT_AUTHORIZED,
                "不允许这个程序修改 Dock",
                "SetDockVisible: allowed-peers 不可用（文件缺失/畸形），"
                "fail-closed（§0.5 + session-peers.h）")
    if peer_pid not in state.dock_allowed_pids:
        return (False, contract.ERROR_NOT_AUTHORIZED,
                "不允许这个程序修改 Dock",
                "SetDockVisible: pid %d 不在 allowed-peers（%d 个）里（§0.5）"
                % (peer_pid, len(state.dock_allowed_pids)))
    return (True, None, "", "SetDockVisible: pid %d 已授权（§0.5）" % peer_pid)


# ---------------------------------------------------------------------------
# §1.5 SetDockVisible
# ---------------------------------------------------------------------------
class DockVisibility:
    """§1.5 的 dock 可见性状态机：**用户意图** vs **实际可见性**，两者不是一回事。

    契约的三条硬规则（§1.5 第 177-181 行）：
      ① 全屏引用计数 > 0 时，`SetDockVisible(true)` 必须**被记录但不生效**
         （保存用户意图，等计数归零后按意图恢复）；
      ② `DockVisibilityChanged` 只在**实际**可见性变化时发出（意图变化但
         实际没变 → **不**发）；
      ③ 隐藏的顺序：先清 strut → 等 ming-wm 重算 workarea → 再 unmap 窗口
         （反过来会留下 64 px 空白，契约点名"真实 bug"）。
    第③条的"等"由 shell_controller.py 保证（它调 dock.hide() 的顺序），
    本类只负责"要不要 hide/show"这一层判断。
    """

    def __init__(self, visible=True, intent=True):
        self.visible = bool(visible)
        self.intent = bool(intent)

    def apply(self, want_visible, fullscreen_count):
        """记录意图并决定是否真的改变可见性。

        返回 (applied, actual_changed, new_visible)：
          applied        —— 是否**真的**动了窗口（全屏抑制时为 False）
          actual_changed —— 实际可见性是否变化（= 是否该发信号，规则②）
        """
        self.intent = bool(want_visible)
        if fullscreen_count > 0:
            # 规则①：记录意图，不生效，不发信号。
            return False, False, self.visible
        changed = (self.visible != bool(want_visible))
        self.visible = bool(want_visible)
        return True, changed, self.visible

    def on_fullscreen_count_changed(self, old_count, new_count):
        """全屏计数变化：归零时按意图恢复。

        返回 (applied, actual_changed, new_visible)。计数从 >0 变 0 且
        意图与实际不同 → 恢复；其余情况什么都不做（§1.5 规则①）。
        """
        if not (old_count > 0 and new_count == 0):
            return False, False, self.visible
        if self.visible == self.intent:
            return False, False, self.visible
        self.visible = self.intent
        return True, True, self.visible


def decide_set_dock_visible(state, visibility, visible, peer_pid, peer_uid):
    """§1.5 `SetDockVisible(b visible) → ()`。

    判定顺序（每一条都对应用户/契约能感知的后果）：
      ① 参数类型 → InvalidArgument（`b` 之外的值；Gio 会挡，但纯逻辑层不假设）
      ② 授权     → NotAuthorized（§0.5：只允许 settings/快捷键）
      ③ dock 不存在 → Failed（§1.5 降级列写"无（纯 SHELL 侧操作）"，
         所以这不是 Unavailable 而是本进程内部失败）
      ④ 全屏中 → **记录意图、不生效、不发信号**，但**返回 ok**（§1.5 规则①：
         用户的动作被接受了，只是暂时不生效 —— 这里必须 ok，否则 UI 会报错）
      ⑤ 否则 → 实际 map/unmap，仅在**实际**变化时发 DockVisibilityChanged（规则②）

    ⚠ 第④条最容易写成假成功（"返回 ok 但什么都没记"）。所以这里必须
    真的把意图写进 visibility.intent，测试会断言 intent 变了、visible 没变、
    signal 为 None。
    """
    if not isinstance(visible, bool):
        return failure(
            contract.ERROR_INVALID_ARGUMENT,
            "参数不对",
            "SetDockVisible: visible 必须是布尔（收到 %r）" % (visible,),
            log="SetDockVisible -> InvalidArgument（visible 类型 %s）"
                % type(visible).__name__)

    authorized, error, message, detail = authorize_dock_visibility(
        state, peer_pid, peer_uid)
    if not authorized:
        return failure(error, message, detail,
                       log="SetDockVisible -> %s（%s）" % (error, detail))

    if not state.dock_present:
        return failure(
            contract.ERROR_FAILED,
            "Dock 没有启动，请稍后重试",
            "SetDockVisible: dock 未创建（app_gtk._attach_dock 失败？）",
            log="SetDockVisible -> Failed（dock 不存在）")

    applied, actual_changed, new_visible = visibility.apply(
        visible, state.fullscreen_count)
    if not applied:
        # effect=False：意图已记进 visibility.intent，但**窗口不能动**
        # （契约 §1.5 硬规则①）。ok=True 表示"用户的动作被接受了"。
        return success(
            "SetDockVisible: 全屏中，已记录意图（visible=%s），不生效（§1.5）"
            % visible,
            log="SetDockVisible -> ok（全屏抑制：意图=%s，实际仍=%s，不发信号）"
                % (visible, visibility.visible),
            effect=False)
    if not actual_changed:
        # effect=False：状态已符合请求，重复施加没有意义（幂等 I-0）。
        return success(
            "SetDockVisible: 实际可见性已是 %s，无操作（I-0）" % new_visible,
            log="SetDockVisible -> ok（实际未变=%s，I-0 不发信号）" % new_visible,
            effect=False)
    return success(
        "SetDockVisible: dock 可见性 -> %s" % new_visible,
        log="SetDockVisible -> ok（实际变化 -> %s，发出 DockVisibilityChanged）"
            % new_visible,
        signal=("DockVisibilityChanged", new_visible))


# ---------------------------------------------------------------------------
# §1.6 ShowOSD
# ---------------------------------------------------------------------------
def _dbus_type_of(value):
    """python 值 → D-Bus 类型签名（只覆盖 §1.6 表里出现的四种）。

    ⚠ bool 必须在 int 之前判断：python 里 `isinstance(True, int)` 为 True，
    顺序写反会让 `volume` 传 `true` 被当成合法的 u（契约 §1.6 要求 InvalidArgument）。
    """
    if isinstance(value, bool):
        return "b"
    if isinstance(value, int):
        return "u" if 0 <= value <= 0xFFFFFFFF else None
    if isinstance(value, str):
        return "s"
    return None


def check_osd_argument(kind, value):
    """契约 §1.6 的参数校验。返回 (ok, error, message, detail)。

    三种 InvalidArgument（契约 §1.6 第 209-210 行，**不得**静默忽略）：
      ① 未知 kind
      ② value 类型与 kind 表不符
      ③ 取值越界（volume/brightness 0–100；screenshot 必须是绝对路径；
         workspace 必须 >= 0）
    """
    if not isinstance(kind, str):
        return (False, contract.ERROR_INVALID_ARGUMENT,
                "参数不对",
                "ShowOSD: kind 必须是字符串（收到 %r）" % (kind,))
    expected = contract.osd_value_type(kind)
    if expected is None:
        return (False, contract.ERROR_INVALID_ARGUMENT,
                "参数不对",
                "ShowOSD: 未知 kind %r（§1.6 冻结表共 %d 种）"
                % (kind, len(contract.OSD_KINDS)))
    actual = _dbus_type_of(value)
    if actual != expected:
        return (False, contract.ERROR_INVALID_ARGUMENT,
                "参数不对",
                "ShowOSD: kind=%r 需要类型 %r，收到 %r（%r）"
                % (kind, expected, actual, value))
    if kind in contract.OSD_PERCENT_KINDS:
        if not (contract.OSD_PERCENT_MIN <= int(value)
                <= contract.OSD_PERCENT_MAX):
            return (False, contract.ERROR_INVALID_ARGUMENT,
                    "参数不对",
                    "ShowOSD: kind=%r 取值 %d 超出 %d–%d（§1.6）"
                    % (kind, int(value), contract.OSD_PERCENT_MIN,
                       contract.OSD_PERCENT_MAX))
    # 注：`workspace` 是 0 基索引，契约没给上界（工作区数由 WM 决定）。
    # 负数已被 _dbus_type_of() 挡掉（负 int 不映射成 `u`）—— 这是 D-Bus 的
    # 硬事实（`u` 是无符号 32 位），所以这里不再重复判负。
    if kind == "screenshot":
        text = str(value)
        if not text.startswith("/"):
            return (False, contract.ERROR_INVALID_ARGUMENT,
                    "参数不对",
                    "ShowOSD: screenshot 需要绝对路径（收到 %r）" % text)
    return (True, None, "", "ShowOSD: kind=%r value=%r 合法（§1.6）"
            % (kind, value))


def decide_show_osd(state, kind, value):
    """§1.6 `ShowOSD(s kind, v value) → ()`。

    分两段，两段都是真的：
      · **参数校验**：未知 kind / 类型不符 / 越界 → `InvalidArgument`。
        契约 §1.6 第 209 行："未知 kind → InvalidArgument（不得静默忽略：
        这是调用方 bug，需要暴露）"。
      · **绘制**：`osd_available` 为真才画。这个能力位由 `_attach_osd()`
        的运行时探测决定（OSD 真的建成了才 True）。

    历史：M3-M6 期间这里恒返回 `NotSupported`，因为 osd.py 是骨架注释。
    **当时的注释特意写了"绝不返回 ok"** —— 那是对的诚实，但它只是把谎言
    换成了"明确报错"，用户按音量键依然没有任何反馈。
    M7 把两端都补上后（WM grab XF86 + osd.py 真画），这一段才终于能返回 ok。
    """
    ok, error, message, detail = check_osd_argument(kind, value)
    if not ok:
        return failure(error, message, detail,
                       log="ShowOSD -> InvalidArgument（%s）" % detail)
    if not state.osd_available:
        return failure(
            contract.ERROR_NOT_SUPPORTED,
            "这个版本还不能显示屏幕提示",
            "ShowOSD: OSD 层未接线（_attach_osd 失败）；"
            "ShellState.osd_available=False",
            log="ShowOSD -> NotSupported（kind=%r 合法，但 OSD 未接线）"
                % kind)
    return success("ShowOSD: 显示 %r" % kind,
                   log="ShowOSD -> ok（kind=%r value=%r）" % (kind, value))


# ---------------------------------------------------------------------------
# §0.4 标准属性
# ---------------------------------------------------------------------------
def owner_string(pid, name="ming-shell"):
    """§0.4 `Owner` 属性："进程名 + PID，如 ming-shell/1234"。"""
    return "%s/%d" % (name, int(pid))


def compute_ready(*, exported, startup_done, activated):
    """§0.4 `Ready` 属性：服务是否"已完成初始化，可以接受调用"。

    判定用三个**可观察**的事实，全部为真才算就绪：
      · exported      —— 已在 session bus 上注册对象并持有总线名
      · startup_done  —— Gtk.Application.do_startup 跑完（令牌已装、dock/通知已挂）
      · activated     —— 顶栏已经 present（用户看得见的桌面壳已就位）
    返回 (ready, reason)。reason 是给日志的一句话（**不是**给用户看的）。

    ⚠ 刻意**不**把就绪 socket（ipc.py）算进来：那是 ming-session 判 shell
    存活/就绪的**另一条**通道（session-probe-live.c 的 IPC 判据），与"Shell1
    能不能接受调用"是两件事。混在一起会让"总线名拿到了但 socket 没建起来"
    这种情形永远不 Ready —— 而那种情形下 Shell1 其实完全可用。
    """
    missing = []
    if not exported:
        missing.append("未导出到总线")
    if not startup_done:
        missing.append("do_startup 未完成")
    if not activated:
        missing.append("顶栏未 present")
    if missing:
        return False, "Ready=false：" + "、".join(missing)
    return True, "Ready=true（已导出 + startup 完成 + 已激活）"
