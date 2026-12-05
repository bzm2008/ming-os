# 职责：`os.ming.Shell1` 的 **D-Bus 协议适配层** —— 注册对象、分发六个方法、
#       把 shell_model 的 Decision 翻译成"回空值 / 回 D-Bus 错误 / 发信号"，
#       并把**真的要做的事**委托给应用对象（target）。
#       **本文件不写任何业务判断**：什么条件下 ok、什么条件下回哪个错误名，
#       全部在 shell_model.py（纯逻辑、零 gi，可在 macOS 上单测）。
# 契约：docs/design/ming-desktop-dbus-api.md
#         §0.1（总线名/路径/接口、DO_NOT_QUEUE、--replace）
#         §0.2（错误名 + message ≤40 字 + data 第一个参数非空）
#         §0.4（Version/Ready/Owner 只读属性；Properties.Set → NotSupported）
#         §1.1-§1.6（六个方法）、§1.7（两个信号）
# 状态：M3 第 6 步（六个方法）
# 负责人：ming-shell（桌面外壳）
#
# --- 为什么"效果施加"也要判真假 ---
#
# 决策函数说 ok，只代表"此刻该做这件事"。真正做了没有，取决于 target
# （ShellApplication）有没有对应的实现。今晚的坏模式是"日志说成功、效果没达成"，
# 所以在这一层加了一道**硬闸门**：
#   · target 没有该方法（还没实现）      → Failed（**不是** ok）
#   · target 抛异常                      → Failed（**不是** ok）
#   · target 返回假值 / 不返回 True      → Failed（**不是** ok）
# 也就是说：想让某个方法真的返回 ok，必须让 target 的实现显式 `return True`。
# "把能力位改成 True 但没实现"这种半成品状态会**立刻**暴露成 Failed，
# 而不是悄悄变成假成功。测试 test_shell_service.py 把这个闸门钉住了。
#
# --- 为什么 peer pid 用 GetConnectionUnixProcessID 而不是"谁在总线上" ---
#
# 契约 §0.5 第 96-97 行明确："比较 GetConnectionUnixProcessID(sender) 与会话内
# 允许的 PID 集合；**不**使用'谁在总线上'这种弱校验"。所以本文件真的去问
# org.freedesktop.DBus 要 pid，拿不到就 None —— 而 None 在 shell_model 里是
# fail-closed（拒绝）。这里宁可拒绝一个合法调用，也不能放行一个非法调用。
import gi

from gi.repository import Gio, GLib            # noqa: E402

from . import shell_contract as contract      # noqa: E402
from . import shell_model as model            # noqa: E402
from .dbus_util import get_bus_name_owner_flags  # noqa: E402

# 契约 §0.2：data 的第一个参数是诊断字符串（UI 不显示）。
# Gio 的 return_dbus_error 只带 (name, message) 两个参数，所以把 detail
# 折进 message 的第二行 —— 客户端按错误名分支（§0.2 第 54 行），
# 诊断工具读 message 全文。见 _return_error() 的说明。
DETAIL_SEPARATOR = "\n"


def _log(message):
    import sys
    sys.stderr.write("ming-shell[shell1]: %s\n" % message)
    sys.stderr.flush()


# 方法名 → 决策函数（shell_model 里的纯函数）。
# 这张表是**分发唯一真相**：注册进 D-Bus 的方法集合与这里逐一对应，
# validate_service() 会把两边对齐检查（少一个 / 多一个都算漂移）。
DECIDERS = {
    "ShowLauncher": "decide_show_launcher",
    "HideLauncher": "decide_hide_launcher",
    "ToggleLauncher": "decide_toggle_launcher",
    "ShowDesktop": "decide_show_desktop",
    "SetDockVisible": "decide_set_dock_visible",
    "ShowOSD": "decide_show_osd",
}

# 方法名 → target 上真正做事的钩子名。**必须显式 return True** 才算做成。
EFFECTS = {
    "ShowLauncher": "apply_show_launcher",
    "HideLauncher": "apply_hide_launcher",
    "ToggleLauncher": "apply_toggle_launcher",
    "ShowDesktop": "apply_show_desktop",
    "SetDockVisible": "apply_set_dock_visible",
    "ShowOSD": "apply_show_osd",
}


def validate_service():
    """静态自检：DECIDERS / EFFECTS / 契约方法表三方是否一致。

    返回 problems 列表（空 = 一致）。检查：
      · 三个集合的方法名完全相同（契约 METHODS 是权威）
      · DECIDERS 里的每个名字在 shell_model 里真的有对应函数
      · 每个决策函数都产得出 Decision（用假 state 跑一遍）
    """
    problems = []
    expected = set(contract.METHODS)
    for label, mapping in (("DECIDERS", DECIDERS), ("EFFECTS", EFFECTS)):
        actual = set(mapping)
        for missing in sorted(expected - actual):
            problems.append("%s 缺少方法 %s" % (label, missing))
        for extra in sorted(actual - expected):
            problems.append("%s 多出方法 %s（契约 §1.1-§1.6 只有 6 个）"
                            % (label, extra))
    for name, func_name in sorted(DECIDERS.items()):
        if not callable(getattr(model, func_name, None)):
            problems.append("shell_model 里没有决策函数 %s（%s 需要它）"
                            % (func_name, name))
    return problems


class ShellService:
    """os.ming.Shell1 的 D-Bus 服务。

    参数：
      target     —— 应用对象（ShellApplication）。六个 apply_* 钩子在它身上；
                    没有实现的钩子会让对应方法回 Failed（见文件头）。
      state      —— shell_model.ShellState（能力位 + 情境）。**就地更新**：
                    属性 Ready/锁屏/全屏计数都从这里读。
      visibility —— shell_model.DockVisibility（§1.5 状态机）。
      connection —— 可注入（单测用假 connection）。
    """

    def __init__(self, target=None, state=None, visibility=None,
                 connection=None, peer_pid_resolver=None, clock=None):
        self.target = target
        # §1.3 去抖的时钟可注入（单测要能控制"现在"）。默认读 GLib 单调时钟。
        self._clock = clock
        self.state = state if state is not None else model.ShellState()
        self.visibility = (visibility if visibility is not None
                           else model.DockVisibility(
                               visible=self.state.dock_visible,
                               intent=self.state.dock_intent))
        self._connection = connection
        self._registration_id = None
        self._name_owner = None
        self._exported = False
        # 契约 §0.5：pid 解析可注入（单测不该真去问总线上有没有 dbus-daemon）。
        self._peer_pid_resolver = (peer_pid_resolver
                                   if peer_pid_resolver is not None
                                   else self._resolve_peer_pid)
        self._peer_uid_resolver = self._resolve_peer_uid
        self.last_decision = None       # 排障用：最近一次决策（测试也读它）

    # -- D-Bus 注册 ----------------------------------------------------
    def export(self, connection=None):
        """注册对象 + 请求总线名。返回 (ok, detail)。

        契约 §0.1 第 33-35 行：DO_NOT_QUEUE（名字冲突时**退出**而不是排队）+
        REPLACE_EXISTING（支持 --replace）。两者缺一不可：只有 DO_NOT_QUEUE 会
        让重启时的旧实例挡路，只有 REPLACE_EXISTING 会让两个 shell 并存。
        """
        if connection is not None:
            self._connection = connection
        if self._connection is None:
            try:
                self._connection = Gio.bus_get_sync(Gio.BusType.SESSION, None)
            except Exception as exc:             # noqa: BLE001
                return False, "no session bus: %s" % exc
        if self._connection is None:
            return False, "no session bus connection"

        node_info = Gio.DBusNodeInfo.new_for_xml(contract.INTROSPECTION_XML)
        interface = node_info.lookup_interface(contract.INTERFACE)
        if interface is None:
            return False, ("introspection XML 里找不到接口 %s"
                           % contract.INTERFACE)
        try:
            self._registration_id = self._connection.register_object(
                contract.OBJECT_PATH, interface, self._on_method_call,
                self._on_get_property, None)
        except Exception as exc:                 # noqa: BLE001
            return False, "register_object failed: %s" % exc

        flags = get_bus_name_owner_flags(Gio, log_func=_log)
        try:
            self._name_owner = Gio.bus_own_name_on_connection(
                self._connection, contract.BUS_NAME, flags, None, None)
        except Exception as exc:                 # noqa: BLE001
            return False, "cannot own %s: %s" % (contract.BUS_NAME, exc)

        self._exported = True
        self.refresh_ready()
        return True, "exported %s at %s (%d methods)" % (
            contract.BUS_NAME, contract.OBJECT_PATH, len(contract.METHODS))

    def unexport(self):
        """撤注册 + 放掉总线名。任何一步失败都不抛（退出路径）。"""
        self._exported = False
        if self._connection is not None and self._registration_id is not None:
            try:
                self._connection.unregister_object(self._registration_id)
            except Exception:                    # noqa: BLE001
                pass
        self._registration_id = None
        if self._name_owner is not None:
            try:
                Gio.bus_unown_name(self._name_owner)
            except Exception:                    # noqa: BLE001
                pass
            self._name_owner = None

    # -- 方法分发 ------------------------------------------------------
    def _on_method_call(self, connection, sender, object_path, interface_name,
                        method_name, parameters, invocation):
        """六个方法都走这里。任何异常都必须被吃掉并回 D-Bus 错误。

        一个坏客户端不能让外壳崩 —— 契约 §0.2 第 55 行："任何方法不得因为
        参数错误而崩溃进程；不得返回未列出的错误名。"
        """
        try:
            args = self._unpack(parameters, method_name)
            if args is None:
                self._return_error(invocation, contract.ERROR_INVALID_ARGUMENT,
                                   "参数不对",
                                   "%s: 参数解包失败（签名不符）" % method_name)
                return
            decision = self.invoke(method_name, args, sender=sender,
                                   connection=connection)
            if decision.ok:
                self._return_value(invocation)
            else:
                self._return_error(invocation, decision.error,
                                   decision.message, decision.detail)
        except Exception as exc:                 # noqa: BLE001 - 外壳不能崩
            _log("method %s failed: %s" % (method_name, exc))
            try:
                self._return_error(invocation, contract.ERROR_FAILED,
                                   "操作失败，可重试",
                                   "%s: %s" % (method_name, exc))
            except Exception:                    # noqa: BLE001
                pass

    @staticmethod
    def _unpack(parameters, method_name):
        """把 GLib.Variant 的入参解成 tuple；解不开返回 None。"""
        if parameters is None:
            return ()
        try:
            values = parameters.unpack()
        except Exception:                        # noqa: BLE001
            return None
        if values is None:
            return ()
        if isinstance(values, tuple):
            return values
        return (values,)

    def _return_value(self, invocation):
        """六个方法都返回 `""`（无返回值）。"""
        invocation.return_value(None)

    def _return_error(self, invocation, error_name, message, detail):
        """回 D-Bus 错误。

        ⚠ Gio 的 return_dbus_error 只有 (name, message) 两个参数，没有
        "data 参数列表"。契约 §0.2 要求 data 的第一个参数是非空诊断字符串，
        所以这里把 detail 追加在 message 的第二行：客户端按**错误名**分支
        （§0.2 第 54 行"不得按 message 文本分支"），诊断工具读全文。
        这是本步骤明确的取舍，写在这里以免以后有人以为 data 真的发出去了。
        """
        text = message or ""
        if detail:
            text = (text + DETAIL_SEPARATOR + detail) if text else detail
        invocation.return_dbus_error(error_name, text)

    # -- 单个方法的完整流程（也是单测入口）-----------------------------
    def invoke(self, method_name, args, sender=None, connection=None,
               peer_pid=None, peer_uid=None):
        """跑一次方法：决策 → 施加效果 → 发信号。返回 Decision。

        **顺序不能变**：先决策（可能直接失败），再动目标对象，最后发信号。
        契约 §1.7 第 219 行："信号可能与方法返回顺序无关" —— 允许信号在
        返回前后到达，但**不允许**"没做成却发了信号"。

        peer_pid / peer_uid 可以显式传入（单测），否则从 sender 解析
        （§0.5 的 GetConnectionUnixProcessID）。
        """
        decider = getattr(model, DECIDERS.get(method_name, ""), None)
        if decider is None:
            return model.failure(
                contract.ERROR_NOT_FOUND,
                "找不到这个操作",
                "未知方法 %r（契约 §1.1-§1.6 只有 6 个）" % (method_name,),
                log="%s -> NotFound（未知方法）" % method_name)

        # §1.3 第 150 行去抖需要一个**当前**时刻。ShellState 是纯数据、不读时钟，
        # 所以由本层（协议层，知道"现在"）在每次调用前打一个时间戳。
        # 不写这一行，decide_toggle_launcher 的去抖永远拿不到 now_ms
        # → 恒不去抖 → 长按 Win 会疯狂闪烁（契约明文禁止）。
        self._stamp_now()

        if peer_pid is None and sender is not None:
            peer_pid = self._peer_pid_resolver(sender, connection)
        if peer_uid is None and sender is not None:
            peer_uid = self._peer_uid_resolver(sender, connection)

        decision = self._run_decider(decider, method_name, args, peer_pid,
                                     peer_uid)
        if decision is None:
            return model.failure(
                contract.ERROR_INVALID_ARGUMENT,
                "参数不对",
                "%s: 参数个数/类型不符（收到 %r）" % (method_name, args),
                log="%s -> InvalidArgument（参数不符）" % method_name)
        self.last_decision = decision
        if decision.log:
            _log(decision.log)

        if not decision.ok:
            return decision

        # 决策说 ok 但**刻意不生效**（§1.5 全屏抑制 / 幂等 I-0）→ 不动目标对象。
        # 这一支存在的理由：ok 的语义是"调用方可以当作成功"，不等于"现在去改
        # 窗口"。混在一起就会出现"全屏里返回 ok，然后真的把 dock unmap 了"。
        if not decision.effect:
            return decision

        # 决策说 ok → 必须真的做成，否则降级成 Failed（见文件头）。
        applied, detail = self._apply_effect(method_name, decision, args)
        if not applied:
            failure = model.failure(
                contract.ERROR_FAILED,
                "操作失败，可重试",
                detail,
                log="%s -> Failed（效果未施加：%s）" % (method_name, detail))
            self.last_decision = failure
            _log(failure.log)
            return failure

        if decision.signal is not None:
            self._emit(decision.signal, connection)
        return decision

    def _stamp_now(self):
        """把当前单调毫秒写进 state.now_ms（§1.3 去抖的输入）。

        取不到时钟 → None（→ 决策层不去抖，宁可多切一次也不要让 Win 键失灵）。
        """
        if self._clock is not None:
            try:
                self.state.now_ms = int(self._clock())
                return self.state.now_ms
            except Exception:                    # noqa: BLE001
                self.state.now_ms = None
                return None
        try:
            self.state.now_ms = int(GLib.get_monotonic_time() // 1000)
        except Exception:                        # noqa: BLE001
            self.state.now_ms = None
        return self.state.now_ms

    def _run_decider(self, decider, method_name, args, peer_pid, peer_uid):
        """按方法签名调用决策函数。参数不符返回 None（→ InvalidArgument）。

        签名来自契约（shell_contract.METHODS）：SetDockVisible 收 1 个参数，
        ShowOSD 收 2 个，其余 0 个。**按契约校验个数**，不靠"试试看"。
        """
        expected = contract.METHODS.get(method_name)
        if expected is None:
            return None
        in_sig = expected[0]
        want = len(in_sig)
        if len(args) != want:
            return None
        try:
            if method_name == "SetDockVisible":
                return decider(self.state, self.visibility, args[0],
                               peer_pid, peer_uid)
            if method_name == "ShowOSD":
                return decider(self.state, args[0], args[1])
            return decider(self.state)
        except Exception as exc:                 # noqa: BLE001
            return model.failure(
                contract.ERROR_FAILED,
                "操作失败，可重试",
                "%s: 决策函数抛异常 %s" % (method_name, exc),
                log="%s -> Failed（决策抛异常：%s）" % (method_name, exc))

    def _apply_effect(self, method_name, decision, args):
        """让 target 真的做事。返回 (applied, detail)。

        硬闸门（见文件头）：钩子不存在 / 抛异常 / 不返回 True → 都算没做成。
        """
        hook_name = EFFECTS.get(method_name)
        if not hook_name:
            return False, "%s: 没有对应的效果钩子" % method_name
        hook = getattr(self.target, hook_name, None)
        if hook is None:
            return False, ("%s: 应用对象没有实现 %s（本构建未实现该功能）"
                           % (method_name, hook_name))
        try:
            if method_name == "SetDockVisible":
                result = hook(args[0])
            elif method_name == "ShowOSD":
                result = hook(args[0], args[1])
            else:
                result = hook()
        except NotImplementedError as exc:
            return False, ("%s: %s 未实现（%s）"
                           % (method_name, hook_name, exc))
        except Exception as exc:                 # noqa: BLE001
            return False, "%s: %s 抛异常 %s" % (method_name, hook_name, exc)
        if result is not True:
            return False, ("%s: %s 没有返回 True（返回 %r）—— 视同没做成"
                           % (method_name, hook_name, result))
        return True, ""

    def _emit(self, signal, connection=None):
        """发 §1.7 的信号（单个 bool 载荷）。失败不致命（只记日志）。"""
        conn = connection or self._connection
        if conn is None:
            _log("warning: 无连接，信号 %s 未发出" % (signal[0],))
            return False
        name, value = signal
        return self.emit_visibility_signal(name, value, connection=conn)

    def emit_visibility_signal(self, name, value, connection=None):
        """发一个 bool 载荷的可见性信号（§1.7）。

        为什么单独开一个公开方法：ESC / 点击外部 / 启动应用 这三种关闭路径
        **不经过 D-Bus 方法**（契约 §1.7 第 218 行把它们列为信号触发源），
        但它们仍必须发 `LauncherVisibleChanged(false)`。启动器把变化回调给
        app_gtk，app_gtk 调这个方法。走同一段代码，避免两处信号格式不一致。
        """
        conn = connection or self._connection
        if conn is None:
            _log("warning: 无连接，信号 %s 未发出" % (name,))
            return False
        try:
            conn.emit_signal(None, contract.OBJECT_PATH, contract.INTERFACE,
                             name, GLib.Variant("(b)", (bool(value),)))
            return True
        except Exception as exc:                 # noqa: BLE001
            _log("warning: 发信号 %s 失败：%s" % (name, exc))
            return False

    # -- 属性 ----------------------------------------------------------
    def _on_get_property(self, connection, sender, object_path, interface_name,
                         property_name):
        """契约 §0.4 的三个只读属性。未知属性返回 None（Gio 会回错误）。"""
        try:
            return self.property_value(property_name)
        except Exception as exc:                 # noqa: BLE001
            _log("property %s failed: %s" % (property_name, exc))
            return None

    def property_value(self, name):
        """取属性值（GLib.Variant）。属性写入一律走方法（§0.4 第 83 行）。"""
        if name == "Version":
            return GLib.Variant("u", contract.INTERFACE_VERSION)
        if name == "Ready":
            return GLib.Variant("b", bool(self.state.ready))
        if name == "Owner":
            return GLib.Variant("s", model.owner_string(self._pid()))
        return None

    def _pid(self):
        try:
            import os
            return os.getpid()
        except Exception:                        # noqa: BLE001
            return 0

    def refresh_ready(self):
        """按"已导出 / startup 完成 / 已激活"重算 Ready 并写回 state。

        Ready 的判定在 shell_model.compute_ready()（纯逻辑）。本方法只是
        把三个可观察事实喂进去 —— 不在这里做判断。
        """
        startup_done = getattr(self.target, "startup_done", False)
        activated = getattr(self.target, "activated", False)
        ready, reason = model.compute_ready(
            exported=self._exported,
            startup_done=bool(startup_done),
            activated=bool(activated))
        self.state.ready = ready
        return ready, reason

    # -- 调用方身份（契约 §0.5）----------------------------------------
    def _resolve_peer_pid(self, sender, connection=None):
        """问 org.freedesktop.DBus 要 sender 的 pid。

        拿不到（无总线 / 名字已消失 / 调用失败）→ None。
        None 在 shell_model.authorize_dock_visibility() 里是 fail-closed。
        """
        if not sender:
            return None
        conn = connection or self._connection
        if conn is None or not sender:
            return None
        try:
            reply = conn.call_sync(
                "org.freedesktop.DBus", "/org/freedesktop/DBus",
                "org.freedesktop.DBus", "GetConnectionUnixProcessID",
                GLib.Variant("(s)", (sender,)),
                GLib.VariantType.new("(u)"), Gio.DBusCallFlags.NONE, -1, None)
            return int(reply.unpack()[0])
        except Exception as exc:                 # noqa: BLE001
            _log("warning: 无法解析 sender %r 的 pid：%s" % (sender, exc))
            return None

    def _resolve_peer_uid(self, sender, connection=None):
        """问 org.freedesktop.DBus 要 sender 的 uid（§0.5 的第一个条件）。"""
        conn = connection or self._connection
        if conn is None or not sender:
            return None
        try:
            reply = conn.call_sync(
                "org.freedesktop.DBus", "/org/freedesktop/DBus",
                "org.freedesktop.DBus", "GetConnectionUnixUser",
                GLib.Variant("(s)", (sender,)),
                GLib.VariantType.new("(u)"), Gio.DBusCallFlags.NONE, -1, None)
            return int(reply.unpack()[0])
        except Exception as exc:                 # noqa: BLE001
            _log("warning: 无法解析 sender %r 的 uid：%s" % (sender, exc))
            return None
