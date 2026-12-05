# 职责：`org.freedesktop.Notifications` 的**契约常量与内省 XML**（纯数据，零依赖）。
#       为什么单独一个文件：D-Bus 的签名/方法表/信号表是**契约**，不是实现；
#       把它放这里有两个硬好处：
#         ① macOS / CI 上没有 PyGObject 也能 import 并做静态断言（验收③）
#         ② XML 与实现用的常量**同源**：一旦有人改了签名，测试立刻红，
#            不会出现"XML 写着 susssasa{sv}i、代码按 7 个参数取"这种静默错位
# 契约：docs/design/ming-desktop-dbus-api.md §6（§6.1 方法表、§6.2 行为细则）
#       Desktop Notifications Specification 1.2
# 状态：M3 第 5 步（通知守护）
# 负责人：ming-shell（桌面外壳）
#
# --- 为什么签名写成"扁平字符串" ---
# Gio 要的是 `Gio.DBusNodeInfo.new_for_xml()` 解析出来的接口对象；但静态断言
# 只需要**签名字符串**。两者都从本文件的 METHODS/SIGNALS 表派生：
#   XML  ← 手写（必须是权威文本，gdbus 也要能读）
#   METHODS/SIGNALS ← 手写（人类可读的方法表）
#   validate_introspection() ← 把 XML 解析成 (方法名 → 签名) 再与表逐条比对
# 这样"两份手写"不会漂移：漂了就 FAIL。

# 总线名 / 对象路径 / 接口名（契约 §0.1、§6）
BUS_NAME = "org.freedesktop.Notifications"
OBJECT_PATH = "/org/freedesktop/Notifications"
INTERFACE = "org.freedesktop.Notifications"

# 契约 §6.1：必须返回（至少）这 7 项。**不得**返回 icon-multi（v1 不支持多图标）。
CAPABILITIES = (
    "body",
    "body-markup",
    "body-hyperlinks",
    "icon-static",
    "actions",
    "persistence",
    "sound",
)

# 契约 §6.1：GetServerInformation 的四元组 (name, vendor, version, spec_version)
SERVER_INFORMATION = ("ming-shell", "Ming OS", "26.5.0", "1.2")

# 方法表：name -> (入参签名, 出参签名)。签名语法与 D-Bus 内省一致。
#   Notify: susssasa{sv}i → u
#     s=app_name  u=replaces_id  s=app_icon  s=summary  s=body
#     as=actions  a{sv}=hints    i=expire_timeout   → u=id
METHODS = {
    "Notify": ("susssasa{sv}i", "u"),
    "CloseNotification": ("u", ""),
    "GetCapabilities": ("", "as"),
    "GetServerInformation": ("", "ssss"),
}

# 信号表：name -> 载荷签名
#   NotificationClosed(u id, u reason) / ActionInvoked(u id, s action_key)
SIGNALS = {
    "NotificationClosed": "uu",
    "ActionInvoked": "us",
}

# 契约 §6.2 / §6.4：NotificationClosed 的 reason 取值。
REASON_EXPIRED = 1        # 超时
REASON_DISMISSED = 2      # 用户关闭
REASON_CLOSED_BY_CALL = 3  # 调 CloseNotification
REASON_REPLACED = 4       # 被替换 / 被策略挤掉（见 notify_model 的说明）

REASON_NAMES = {
    REASON_EXPIRED: "expired",
    REASON_DISMISSED: "dismissed",
    REASON_CLOSED_BY_CALL: "closed-by-call",
    REASON_REPLACED: "replaced",
}

# 内省 XML（权威文本）。四个方法 + 两个信号，参数名与规范逐字一致。
INTROSPECTION_XML = """<!DOCTYPE node PUBLIC "-//freedesktop//DTD D-BUS Object Introspection 1.0//EN"
 "http://www.freedesktop.org/standards/dbus/1.0/introspect.dtd">
<node>
  <interface name="org.freedesktop.Notifications">
    <method name="Notify">
      <arg name="app_name" type="s" direction="in"/>
      <arg name="replaces_id" type="u" direction="in"/>
      <arg name="app_icon" type="s" direction="in"/>
      <arg name="summary" type="s" direction="in"/>
      <arg name="body" type="s" direction="in"/>
      <arg name="actions" type="as" direction="in"/>
      <arg name="hints" type="a{sv}" direction="in"/>
      <arg name="expire_timeout" type="i" direction="in"/>
      <arg name="id" type="u" direction="out"/>
    </method>
    <method name="CloseNotification">
      <arg name="id" type="u" direction="in"/>
    </method>
    <method name="GetCapabilities">
      <arg name="capabilities" type="as" direction="out"/>
    </method>
    <method name="GetServerInformation">
      <arg name="name" type="s" direction="out"/>
      <arg name="vendor" type="s" direction="out"/>
      <arg name="version" type="s" direction="out"/>
      <arg name="spec_version" type="s" direction="out"/>
    </method>
    <signal name="NotificationClosed">
      <arg name="id" type="u"/>
      <arg name="reason" type="u"/>
    </signal>
    <signal name="ActionInvoked">
      <arg name="id" type="u"/>
      <arg name="action_key" type="s"/>
    </signal>
  </interface>
</node>
"""


def parse_introspection(xml_text=INTROSPECTION_XML):
    """把内省 XML 解析成 {接口名: {"methods":…, "signals":…}}（只用标准库）。

    返回结构：
      {"org.freedesktop.Notifications": {
          "methods": {"Notify": {"in": [("app_name","s"), …], "out": [("id","u")]}, …},
          "signals": {"NotificationClosed": [("id","u"), ("reason","u")], …}}}

    **刻意不用 Gio.DBusNodeInfo**：那是真 bus/GTK 侧的实现细节，而本函数是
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
        interfaces[name] = {"methods": methods, "signals": signals}
    return interfaces


def signature_of(args):
    """把 [(name, type), …] 折成 D-Bus 签名串（如 [("id","u")] → "u"）。"""
    return "".join(type_name for _name, type_name in args)


def validate_introspection(xml_text=INTROSPECTION_XML):
    """静态自检：XML 是否与 METHODS/SIGNALS 表逐条一致。

    返回 (ok, problems)。problems 是面向开发者的中文短句列表（不是给 UI 的）。
    检查项：接口名、方法集合、每个方法的入/出参签名、信号集合与载荷签名。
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
        problems.append("多出方法 %s（契约 §6.1 只列 4 个）" % extra)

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
        problems.append("多出信号 %s（契约 §6.1 只列 2 个）" % extra)
    for name, sig in sorted(SIGNALS.items()):
        args = spec["signals"].get(name)
        if args is None:
            continue
        if signature_of(args) != sig:
            problems.append("信号 %s 载荷 %r ≠ 契约 %r"
                            % (name, signature_of(args), sig))

    return (not problems), problems


def method_signature(name):
    """取某方法的 (入参签名, 出参签名)；未知方法返回 None。"""
    return METHODS.get(name)


def capabilities():
    """GetCapabilities 的返回值（list，D-Bus 的 `as`）。"""
    return list(CAPABILITIES)


def server_information():
    """GetServerInformation 的返回值（四元组）。"""
    return SERVER_INFORMATION
