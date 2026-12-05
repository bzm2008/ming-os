#!/usr/bin/env python3
"""在**没有 dbus-daemon / 没有 PyGObject** 的机器（macOS）上能拿到的最强
D-Bus 证据：真线格式编解码 + 真分发器。

为什么需要这个脚本（而不是只写"未在真 bus 上验证"）：
  · 真 session bus 需要 dbus-daemon（Linux）或 dbus-launch，本机两者都没有
    （实测 `command -v dbus-daemon dbus-launch gdbus busctl` 全部缺失）。
  · 但 D-Bus 的**协议层**不需要 daemon：报文编解码与分发器是纯库代码。
    dbus-next 的 Marshaller / Unmarshaller / BaseMessageBus._process_message
    与真 bus 上跑的是同一段代码。
  · 所以这里能验证的比"静态断言 XML"强得多：真的把 Notify 的 8 个入参
    marshal 成字节、真的解码、真的分发到方法、真的构造 u 返回报文。

⚠ 这**仍然不是**真 session bus：没有 name ownership、没有客户端连接、
  没有 daemon 的 match rule 路由。那部分必须在 Linux 上验证（见交付说明）。

用法：
    python3 -m venv /tmp/dbuscheck && /tmp/dbuscheck/bin/pip install dbus-next
    /tmp/dbuscheck/bin/python desktop/shell/tests/dbus_wire_check.py
"""
import io
import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
_PKG_ROOT = os.path.dirname(_HERE)          # desktop/shell
if _PKG_ROOT not in sys.path:
    sys.path.insert(0, _PKG_ROOT)

try:
    from dbus_next import Message, MessageType, Variant
    from dbus_next.introspection import Node
    from dbus_next.message_bus import BaseMessageBus
    from dbus_next.service import ServiceInterface, method, signal
    from dbus_next.signature import SignatureTree
    from dbus_next._private.unmarshaller import Unmarshaller
except ImportError:
    sys.stderr.write(
        "缺 dbus-next。装法：\n"
        "  python3 -m venv /tmp/dbuscheck\n"
        "  /tmp/dbuscheck/bin/pip install dbus-next\n"
        "  /tmp/dbuscheck/bin/python %s\n" % os.path.abspath(__file__))
    sys.exit(2)

from ming_shell import notify_contract as contract      # noqa: E402
from ming_shell import notify_model as nm               # noqa: E402

failures = []


def check(label, condition, detail=""):
    mark = "✅" if condition else "❌"
    print("  %s %s%s" % (mark, label, ("  " + detail) if detail else ""))
    if not condition:
        failures.append(label)


def decode(raw):
    return Unmarshaller(io.BytesIO(raw)).unmarshall()


def roundtrip(label, message, expect_signature):
    raw = message._marshall()
    back = decode(raw)
    print("  %-24s 线字节=%3d  sig=%-14s type=%-12s body=%r" % (
        label, len(raw), back.signature, back.message_type.name, back.body))
    check("%s 签名往返一致" % label, back.signature == expect_signature,
          "期望 %r 实际 %r" % (expect_signature, back.signature))
    return back


# ---------------------------------------------------------------------------
# ① 真线格式往返：四个方法 + 两个信号
# ---------------------------------------------------------------------------
print("== ① 真 D-Bus 线格式往返（dbus-next 编解码器，无需 daemon）==")

notify_call = Message(
    destination=contract.BUS_NAME, path=contract.OBJECT_PATH,
    interface=contract.INTERFACE, member="Notify", serial=1,
    signature="susssasa{sv}i",
    body=["测试应用", 0, "", "标题", "正文", ["default", "打开"],
          {"urgency": Variant("y", 2), "category": Variant("s", "device")}, -1])
back = roundtrip("Notify 调用", notify_call, "susssasa{sv}i")
check("Notify 恰好 8 个入参", len(back.body) == 8, "实际 %d" % len(back.body))
check("Notify 的 a{sv} 保留 urgency", back.body[6]["urgency"].value == 2)
check("Notify 的 expire_timeout 保留 -1", back.body[7] == -1)

back = roundtrip("Notify 返回", Message.new_method_return(notify_call, "u", [7]),
                 "u")
check("Notify 返回是单个 u", back.body == [7], repr(back.body))

caps_reply = Message.new_method_return(
    Message(path=contract.OBJECT_PATH, member="GetCapabilities", serial=2),
    "as", [contract.capabilities()])
back = roundtrip("GetCapabilities 返回", caps_reply, "as")
check("能力表与契约一致", back.body[0] == contract.capabilities())

info_reply = Message.new_method_return(
    Message(path=contract.OBJECT_PATH, member="GetServerInformation", serial=3),
    "ssss", list(contract.server_information()))
back = roundtrip("GetServerInformation", info_reply, "ssss")
check("四元组与契约一致", tuple(back.body) == contract.server_information())

back = roundtrip("NotificationClosed 信号",
                 Message.new_signal(contract.OBJECT_PATH, contract.INTERFACE,
                                    "NotificationClosed", "uu", [7, 2]), "uu")
check("NotificationClosed 是 SIGNAL", back.message_type == MessageType.SIGNAL)
check("reason=2（用户关闭）", back.body == [7, 2])

back = roundtrip("ActionInvoked 信号",
                 Message.new_signal(contract.OBJECT_PATH, contract.INTERFACE,
                                    "ActionInvoked", "us", [7, "reply"]), "us")
check("ActionInvoked 载荷 (u,s)", back.body == [7, "reply"])

# ---------------------------------------------------------------------------
# ② 独立实现解析同一份内省 XML（与 Gio 无关）
# ---------------------------------------------------------------------------
print()
print("== ② 独立实现（dbus-next）解析内省 XML ==")
node = Node.parse(contract.INTROSPECTION_XML)
check("只声明一个接口", len(node.interfaces) == 1, str(len(node.interfaces)))
iface = node.interfaces[0]
check("接口名正确", iface.name == contract.INTERFACE, iface.name)
check("恰好 4 个方法", len(iface.methods) == 4, str(len(iface.methods)))
check("恰好 2 个信号", len(iface.signals) == 2, str(len(iface.signals)))


def sig_of(arg_type):
    return getattr(arg_type, "signature", None) or getattr(arg_type, "token", None)


# ⚠ 循环变量不能叫 method / signal：会遮蔽下面 @method() / @signal() 装饰器
for _m in iface.methods:
    ins = "".join(sig_of(a.type) for a in _m.in_args)
    outs = "".join(sig_of(a.type) for a in _m.out_args)
    SignatureTree(ins or "")                 # 签名必须合法
    SignatureTree(outs or "")
    expected = contract.METHODS[_m.name]
    print("  method  %-22s in=%-16s out=%-6s (in_args=%d)" % (
        _m.name, ins or '""', outs or '""', len(_m.in_args)))
    check("%s 入参签名与契约一致" % _m.name, ins == expected[0],
          "期望 %r 实际 %r" % (expected[0], ins))
    check("%s 出参签名与契约一致" % _m.name, outs == expected[1],
          "期望 %r 实际 %r" % (expected[1], outs))

for _s in iface.signals:
    payload = "".join(sig_of(a.type) for a in _s.args)
    print("  signal  %-22s %-6s (args=%d)" % (_s.name, payload, len(_s.args)))
    check("%s 载荷与契约一致" % _s.name, payload == contract.SIGNALS[_s.name],
          "期望 %r 实际 %r" % (contract.SIGNALS[_s.name], payload))

# ---------------------------------------------------------------------------
# ③ 真分发器：报文 → 方法 → 回复报文
# ---------------------------------------------------------------------------
print()
print("== ③ 真分发器（dbus-next BaseMessageBus._process_message）==")


class _Service(ServiceInterface):
    """把 notify_model 包成 dbus-next 服务（只为验证报文链路）。"""

    def __init__(self, model):
        super().__init__(contract.INTERFACE)
        self.model = model

    @method()
    def Notify(self, app_name: 's', replaces_id: 'u', app_icon: 's',
               summary: 's', body: 's', actions: 'as', hints: 'a{sv}',
               expire_timeout: 'i') -> 'u':
        return self.model.notify(app_name, replaces_id, app_icon, summary,
                                 body, actions, hints, expire_timeout,
                                 now=1000.0).id

    @method()
    def CloseNotification(self, ident: 'u'):
        self.model.close(ident, contract.REASON_CLOSED_BY_CALL)

    @method()
    def GetCapabilities(self) -> 'as':
        return contract.capabilities()

    @method()
    def GetServerInformation(self) -> 'ssss':
        return list(contract.server_information())

    @signal()
    def NotificationClosed(self, ident, reason) -> 'uu':
        return [ident, reason]


class _NoSocketBus(BaseMessageBus):
    """真 BaseMessageBus，只有 socket 传输被短路（本机没有 daemon 可连）。"""

    def __init__(self):
        self.outbox = []
        super().__init__(bus_address="unix:path=/nonexistent",
                         bus_type=None, ProxyObject=None)

    def _setup_socket(self):
        pass

    def send(self, msg):
        self.outbox.append(msg)
        return None


bus = _NoSocketBus()
model = nm.NotificationModel(rate_limit=10 ** 6, dedup_window_s=0)
bus.export(contract.OBJECT_PATH, _Service(model))


def dispatch(member, signature, body):
    call = Message(destination=contract.BUS_NAME, path=contract.OBJECT_PATH,
                   interface=contract.INTERFACE, member=member,
                   signature=signature, body=body, serial=len(bus.outbox) + 1)
    wire = decode(call._marshall())          # 真编码 → 真解码
    bus._process_message(wire)               # 真分发
    return decode(bus.outbox[-1]._marshall())


reply = dispatch("GetCapabilities", "", [])
print("  GetCapabilities        %-13s %r" % (reply.message_type.name,
                                            reply.body))
check("GetCapabilities 走真分发器", reply.message_type == MessageType.METHOD_RETURN)
check("返回 7 项能力", reply.body[0] == contract.capabilities())

reply = dispatch("GetServerInformation", "", [])
check("GetServerInformation 走真分发器",
      reply.message_type == MessageType.METHOD_RETURN)
check("返回四元组", tuple(reply.body) == contract.server_information(),
      repr(reply.body))

reply = dispatch("Notify", "susssasa{sv}i",
                 ["测试应用", 0, "", "标题", "正文", ["default", "打开"],
                  {"urgency": Variant("y", 2)}, -1])
ident = reply.body[0]
print("  Notify                 %-13s id=%d" % (reply.message_type.name, ident))
check("Notify 返回 uint32 id", isinstance(ident, int) and ident > 0, repr(ident))
check("通知进入模型", model.get(ident) is not None)

reply = dispatch("Notify", "susssasa{sv}i",
                 ["测试应用", ident, "", "标题", "改过的正文", [], {}, -1])
print("  Notify(replaces)       %-13s id=%d" % (reply.message_type.name,
                                               reply.body[0]))
check("replaces_id 返回同一个 id", reply.body[0] == ident)
check("replaces_id 未新增历史", len(model.history) == 1,
      "实际 %d 条" % len(model.history))
check("replaces_id 原地更新正文", model.get(ident).body == "改过的正文")

reply = dispatch("CloseNotification", "u", [ident])
print("  CloseNotification      %-13s body=%r" % (reply.message_type.name,
                                                 reply.body))
check("CloseNotification 无返回值",
      reply.message_type == MessageType.METHOD_RETURN and not reply.body)

reply = dispatch("CloseNotification", "u", [999999])
check("关闭不存在的 id 静默成功",
      reply.message_type == MessageType.METHOD_RETURN, reply.message_type.name)

reply = dispatch("NoSuchMethod", "", [])
check("未知方法回 UnknownMethod 错误",
      reply.message_type == MessageType.ERROR
      and reply.error_name == "org.freedesktop.DBus.Error.UnknownMethod",
      str(reply.error_name))

reply = dispatch("Notify", "s", ["参数个数不对"])
check("签名不匹配回错误而不是崩溃",
      reply.message_type == MessageType.ERROR, reply.message_type.name)

# ---------------------------------------------------------------------------
print()
if failures:
    print("❌ %d 项失败：" % len(failures))
    for item in failures:
        print("   - " + item)
    sys.exit(1)
print("✅ 全部通过（真线格式编解码 + 真分发器 + 独立解析器；"
      "但**未**在真 session bus 上验证 name ownership / 客户端连接）")
