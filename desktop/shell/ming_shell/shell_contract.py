# 职责：`os.ming.Shell1` 的**契约常量与内省 XML**（纯数据，零依赖、零 gi）。
#       照 notify_contract.py 的范式：XML 与常量表"两份手写"，再由
#       validate_introspection() 互校 —— 漂移即 FAIL，不会出现
#       "XML 写着 sv、代码按 1 个参数取"这种静默错位。
# 契约：docs/design/ming-desktop-dbus-api.md
#         §0.1 总线名/路径/接口（第 22 行）
#         §0.2 错误码命名空间（第 37-56 行）
#         §0.4 标准属性 Version/Ready/Owner（第 72-83 行）
#         §1.1-§1.6 六个方法（第 111-212 行）
#         §1.7 两个信号（第 214-227 行）
# 状态：M3 第 6 步（Shell1 的六个方法）
# 负责人：ming-shell（桌面外壳）
#
# --- 逐字核对结果（**PM 的描述与契约不符，以契约为准**）---
# 契约 §1.1-§1.6 的六个方法名（原文标题，行号见上）是：
#     ShowLauncher() → ()            ← 不是 "ShowLauncher 之外还另有 Ready 方法"
#     HideLauncher() → ()
#     ToggleLauncher() → ()
#     ShowDesktop() → ()
#     SetDockVisible(b visible) → ()
#     ShowOSD(s kind, v value) → ()
# 与 PM 描述的三处差异：
#   ① `Ready` **不是方法**，是 §0.4 的**只读属性**（`b`），与 Version(u)/Owner(s)
#      并列；`ming-desktop-ipc-summary.md` §3 第 103 行"等待 Shell1.Ready（上限
#      5s）"是**轮询属性**，不是"等待某个方法返回"。所以它不进 METHODS 表，
#      进 PROPERTIES 表。
#   ② 契约里**没有** `ShowDock` / `ToggleDock` / `ShowWindowSwitcher` /
#      `ShowNotificationCenter` / `Reload`。dock 只有一个"设置用户期望可见性"的
#      `SetDockVisible(b)`（§1.5）；窗口切换器与通知中心**不在冻结接口里**
#      （通知走 org.freedesktop.Notifications，见 §6）。
#   ③ 契约里**没有** `os.ming.Error.NotAvailable` 这个错误名。§0.2（第 42-52 行）
#      的九个名字是 NotSupported / NotAuthorized / InvalidArgument / NotFound /
#      Busy / Conflict / Failed / Cancelled / Unavailable。PM 说的"NotAvailable"
#      对应的是 `os.ming.Error.Unavailable`（"依赖的后端服务未就绪"）。
#      本文件只定义 §0.2 的九个名字，**一个都不多**（§0.2 第 55 行：不得返回
#      未列出的错误名）。
#   ④ §1.8 另有四个**内部**方法（`_NotifyWindowAttention` / `_FullscreenCountChanged`
#      / `_ShowHungDialog` / `_LockStateChanged`），前缀 `_`、"不在冻结范围"、
#      "可随时变更"。本步骤**不注册**它们（任务书只要求六个），但 §1.5 的全屏
#      抑制逻辑已经按 `_FullscreenCountChanged` 的语义写好了（见 shell_model.py
#      的 DockVisibility），将来接上时不需要改策略层。

# 总线名 / 对象路径 / 接口名（契约 §0.1 第 22 行）
BUS_NAME = "os.ming.Shell"
OBJECT_PATH = "/os/ming/Shell"
INTERFACE = "os.ming.Shell1"

# 契约 §0.4：接口实现版本（"当前 1"）。
INTERFACE_VERSION = 1

# 契约 §0.2：统一错误码命名空间。**只允许**这九个。
ERROR_NOT_SUPPORTED = "os.ming.Error.NotSupported"
ERROR_NOT_AUTHORIZED = "os.ming.Error.NotAuthorized"
ERROR_INVALID_ARGUMENT = "os.ming.Error.InvalidArgument"
ERROR_NOT_FOUND = "os.ming.Error.NotFound"
ERROR_BUSY = "os.ming.Error.Busy"
ERROR_CONFLICT = "os.ming.Error.Conflict"
ERROR_FAILED = "os.ming.Error.Failed"
ERROR_CANCELLED = "os.ming.Error.Cancelled"
ERROR_UNAVAILABLE = "os.ming.Error.Unavailable"

ERROR_NAMES = (
    ERROR_NOT_SUPPORTED,
    ERROR_NOT_AUTHORIZED,
    ERROR_INVALID_ARGUMENT,
    ERROR_NOT_FOUND,
    ERROR_BUSY,
    ERROR_CONFLICT,
    ERROR_FAILED,
    ERROR_CANCELLED,
    ERROR_UNAVAILABLE,
)

# 方法表：name -> (入参签名, 出参签名)。签名语法与 D-Bus 内省一致。
# 六个方法**全部**是 `→ ""`（无返回值，契约 §1.1-§1.6 的"签名"行逐字如此）。
#   SetDockVisible: b → ""     （§1.5，唯一带参数的一个以外的）
#   ShowOSD       : sv → ""    （§1.6 第 187 行："完整签名 "sv""）
METHODS = {
    "ShowLauncher": ("", ""),
    "HideLauncher": ("", ""),
    "ToggleLauncher": ("", ""),
    "ShowDesktop": ("", ""),
    "SetDockVisible": ("b", ""),
    "ShowOSD": ("sv", ""),
}

# 契约 §1.7 信号表：name -> 载荷签名。两个都是单个 bool。
SIGNALS = {
    "LauncherVisibleChanged": "b",
    "DockVisibilityChanged": "b",
}

# 契约 §0.4 标准属性：name -> (类型, 访问)。全部只读；
# "属性写入一律通过方法，不支持 Properties.Set（返回 NotSupported）"。
PROPERTIES = {
    "Version": ("u", "read"),
    "Ready": ("b", "read"),
    "Owner": ("s", "read"),
}

# 契约 §1.6（第 194-207 行）冻结的 `kind` → `value` 类型表。
# 这张表是**契约事实**，不是实现细节：ShowOSD 的类型校验完全由它驱动
# （未知 kind → InvalidArgument；类型不符 → InvalidArgument）。
OSD_KINDS = {
    "volume": "u",
    "volume-muted": "b",
    "brightness": "u",
    "workspace": "u",
    "keyboard-layout": "s",
    "airplane": "b",
    "night-light": "b",
    "caps-lock": "b",
    "num-lock": "b",
    "screenshot": "s",
    "care-mode": "b",
}

# 契约 §1.6：百分比类 kind 的取值范围（0–100）。workspace 是 0 基索引，
# 契约没给上界（工作区数由 _NET_NUMBER_OF_DESKTOPS 决定），所以只校验 >= 0。
OSD_PERCENT_KINDS = ("volume", "brightness")
OSD_PERCENT_MIN = 0
OSD_PERCENT_MAX = 100

# 内省 XML（权威文本）。六个方法 + 两个信号 + 三个标准属性。
# 参数名按契约 §1.5/§1.6 逐字：`visible` / `kind` / `value`。
INTROSPECTION_XML = """<!DOCTYPE node PUBLIC "-//freedesktop//DTD D-BUS Object Introspection 1.0//EN"
 "http://www.freedesktop.org/standards/dbus/1.0/introspect.dtd">
<node>
  <interface name="os.ming.Shell1">
    <method name="ShowLauncher"/>
    <method name="HideLauncher"/>
    <method name="ToggleLauncher"/>
    <method name="ShowDesktop"/>
    <method name="SetDockVisible">
      <arg name="visible" type="b" direction="in"/>
    </method>
    <method name="ShowOSD">
      <arg name="kind" type="s" direction="in"/>
      <arg name="value" type="v" direction="in"/>
    </method>
    <signal name="LauncherVisibleChanged">
      <arg name="visible" type="b"/>
    </signal>
    <signal name="DockVisibilityChanged">
      <arg name="visible" type="b"/>
    </signal>
    <property name="Version" type="u" access="read"/>
    <property name="Ready" type="b" access="read"/>
    <property name="Owner" type="s" access="read"/>
  </interface>
</node>
"""


def parse_introspection(xml_text=INTROSPECTION_XML):
    """把内省 XML 解析成 {接口名: {"methods"/"signals"/"properties"}}（只用标准库）。

    **刻意不用 Gio.DBusNodeInfo**：那是真 bus/GTK 侧的实现细节；本函数是
    "契约文本 → 可断言结构"的纯转换，macOS 上必须能跑。
    """
    import xml.etree.ElementTree as ET

    root = ET.fromstring(xml_text)
    interfaces = {}
    for node in root.iter("interface"):
        name = node.get("name")
        if not name:
            continue
        methods = {}
        signals = {}
        properties = {}
        for method in node.findall("method"):
            inbound, outbound = [], []
            for arg in method.findall("arg"):
                entry = (arg.get("name") or "", arg.get("type") or "")
                if arg.get("direction", "in") == "out":
                    outbound.append(entry)
                else:
                    inbound.append(entry)
            methods[method.get("name")] = {"in": inbound, "out": outbound}
        for signal in node.findall("signal"):
            signals[signal.get("name")] = [
                (arg.get("name") or "", arg.get("type") or "")
                for arg in signal.findall("arg")
            ]
        for prop in node.findall("property"):
            properties[prop.get("name")] = (prop.get("type") or "",
                                            prop.get("access") or "")
        interfaces[name] = {"methods": methods, "signals": signals,
                            "properties": properties}
    return interfaces


def signature_of(args):
    """把 [(name, type), …] 折成 D-Bus 签名串（如 [("visible","b")] → "b"）。"""
    return "".join(type_name for _name, type_name in args)


def validate_introspection(xml_text=INTROSPECTION_XML):
    """静态自检：XML 是否与 METHODS/SIGNALS/PROPERTIES 表逐条一致。

    返回 (ok, problems)。problems 是面向开发者的中文短句（不是给 UI 的）。
    检查项：接口名、方法集合、每个方法的入/出参签名、信号集合与载荷签名、
    属性集合与 (类型, 访问)。
    """
    problems = []
    try:
        parsed = parse_introspection(xml_text)
    except Exception as exc:                       # noqa: BLE001 - XML 坏就整体失败
        return False, ["内省 XML 无法解析：%s" % exc]

    if INTERFACE not in parsed:
        return False, ["内省 XML 缺少接口 %s（实际有：%s）"
                       % (INTERFACE, ", ".join(sorted(parsed)) or "无")]
    spec = parsed[INTERFACE]

    actual_methods = set(spec["methods"])
    expected_methods = set(METHODS)
    for missing in sorted(expected_methods - actual_methods):
        problems.append("缺少方法 %s" % missing)
    for extra in sorted(actual_methods - expected_methods):
        problems.append("多出方法 %s（契约 §1.1-§1.6 只有 6 个）" % extra)

    for name, (in_sig, out_sig) in sorted(METHODS.items()):
        entry = spec["methods"].get(name)
        if entry is None:
            continue
        got_in = signature_of(entry["in"])
        got_out = signature_of(entry["out"])
        if got_in != in_sig:
            problems.append("%s 入参签名 %r ≠ 契约 %r" % (name, got_in, in_sig))
        if got_out != out_sig:
            problems.append("%s 出参签名 %r ≠ 契约 %r" % (name, got_out, out_sig))

    actual_signals = set(spec["signals"])
    expected_signals = set(SIGNALS)
    for missing in sorted(expected_signals - actual_signals):
        problems.append("缺少信号 %s" % missing)
    for extra in sorted(actual_signals - expected_signals):
        problems.append("多出信号 %s（契约 §1.7 只有 2 个）" % extra)
    for name, sig in sorted(SIGNALS.items()):
        args = spec["signals"].get(name)
        if args is None:
            continue
        if signature_of(args) != sig:
            problems.append("信号 %s 载荷 %r ≠ 契约 %r"
                            % (name, signature_of(args), sig))

    actual_props = set(spec["properties"])
    expected_props = set(PROPERTIES)
    for missing in sorted(expected_props - actual_props):
        problems.append("缺少属性 %s（契约 §0.4）" % missing)
    for extra in sorted(actual_props - expected_props):
        problems.append("多出属性 %s（契约 §0.4 只有 3 个）" % extra)
    for name, (type_name, access) in sorted(PROPERTIES.items()):
        got = spec["properties"].get(name)
        if got is None:
            continue
        if got[0] != type_name:
            problems.append("属性 %s 类型 %r ≠ 契约 %r"
                            % (name, got[0], type_name))
        if got[1] != access:
            problems.append("属性 %s 访问 %r ≠ 契约 %r"
                            % (name, got[1], access))

    return (not problems), problems


def method_signature(name):
    """取某方法的 (入参签名, 出参签名)；未知方法返回 None。"""
    return METHODS.get(name)


def is_contract_error(name):
    """是否是契约 §0.2 列出的错误名（用于断言"没返回编造的错误名"）。"""
    return name in ERROR_NAMES


def osd_value_type(kind):
    """契约 §1.6 冻结表：kind → 期望的 D-Bus 类型签名；未知 kind 返回 None。"""
    return OSD_KINDS.get(kind)
