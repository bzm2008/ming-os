# 职责：status_collect.py（采集层）的单测 —— 用**假文件系统 / 假命令 / 假 Gio**
#       覆盖三条数据源的解析与降级路径。
#       本机（macOS）没有 /sys、pactl、wpctl、D-Bus，所以这些用例不是"模拟
#       真机"，而是把**解析规则与降级规则**钉死；真机行为仍需真 Linux 验证
#       （见交付说明的"未验证"清单）。
# 契约：docs/design/ming-desktop-dbus-api.md §0.1（三元组）、§0.5（token）
#       desktop/session/TOKEN-DESIGN.md §2（token 文件 0600 / O_EXCL / O_NOFOLLOW）
# 状态：M3 第 3 步
# 负责人：ming-shell（桌面外壳）
#
# 跑法：
#   python3 -m unittest discover -s desktop/shell/tests -p 'test_status_collect.py' -v
import os
import shutil
import stat
import sys
import tempfile
import unittest

_HERE = os.path.dirname(os.path.abspath(__file__))
_PKG_ROOT = os.path.dirname(_HERE)          # desktop/shell
if _PKG_ROOT not in sys.path:
    sys.path.insert(0, _PKG_ROOT)

from ming_shell import status_collect as c  # noqa: E402
from ming_shell import status_model as m    # noqa: E402


# ---------------------------------------------------------------------------
# 假文件系统：路径 → 内容；父目录自动补齐
# ---------------------------------------------------------------------------
class FakeFS:
    def __init__(self, files=None, dirs=None):
        self.files = dict(files or {})
        self.dirs = set(dirs or ())
        for path in list(self.files):
            self._add_parents(path)

    def _add_parents(self, path):
        current = os.path.dirname(path)
        while current and current != "/":
            self.dirs.add(current)
            current = os.path.dirname(current)

    def listdir(self, path):
        if path not in self.dirs:
            raise FileNotFoundError(path)
        prefix = path.rstrip("/") + "/"
        names = set()
        for known in list(self.files) + list(self.dirs):
            if known.startswith(prefix):
                names.add(known[len(prefix):].split("/")[0])
        return sorted(names)

    def read_text(self, path):
        if path not in self.files:
            raise FileNotFoundError(path)
        return self.files[path]

    def exists(self, path):
        return path in self.files or path in self.dirs


def net_fs(interfaces, wireless_text=None):
    """构造 /sys/class/net 的假 FS。interfaces: {name: (operstate, is_wireless)}"""
    files = {}
    dirs = {"/sys/class/net"}
    for name, (state, wireless) in interfaces.items():
        base = "/sys/class/net/%s" % name
        dirs.add(base)
        files[base + "/operstate"] = state + "\n"
        if wireless:
            dirs.add(base + "/phy80211")
    if wireless_text is not None:
        files["/proc/net/wireless"] = wireless_text
    return FakeFS(files, dirs)


WIRELESS_HEADER = (
    "Inter-| sta-|   Quality        |   Discarded packets               | Missed\n"
    " face | tus | link level noise |  nwid  crypt   frag  retry   misc | beacon\n"
)


# ---------------------------------------------------------------------------
# ① 网络（/sys/class/net + /proc/net/wireless）
# ---------------------------------------------------------------------------
class ReadNetworkTest(unittest.TestCase):
    def test_wired_up(self):
        raw = c.read_network(net_fs({"enp3s0": ("up", False)}))
        self.assertEqual(raw["kind"], m.NETWORK_WIRED)
        self.assertEqual(raw["iface"], "enp3s0")

    def test_wireless_up_with_quality(self):
        text = WIRELESS_HEADER + "  wlan0: 0000   56.  -54.  -256        0      0      0      0      0\n"
        raw = c.read_network(net_fs({"wlan0": ("up", True)}, text))
        self.assertEqual(raw["kind"], m.NETWORK_WIRELESS)
        self.assertEqual(raw["strength"], 80)      # 56/70 → 80%

    def test_wireless_without_proc_file_has_unknown_strength(self):
        raw = c.read_network(net_fs({"wlan0": ("up", True)}))
        self.assertEqual(raw["kind"], m.NETWORK_WIRELESS)
        self.assertIsNone(raw["strength"])

    def test_wired_wins_when_both_up(self):
        fs = net_fs({"enp3s0": ("up", False), "wlan0": ("up", True)})
        self.assertEqual(c.read_network(fs)["kind"], m.NETWORK_WIRED)

    def test_nothing_up_is_disconnected(self):
        raw = c.read_network(net_fs({"enp3s0": ("down", False)}))
        self.assertEqual(raw["kind"], m.NETWORK_DISCONNECTED)

    def test_loopback_is_ignored(self):
        fs = net_fs({"lo": ("unknown", False), "enp3s0": ("down", False)})
        self.assertEqual(c.read_network(fs)["kind"], m.NETWORK_DISCONNECTED)

    def test_missing_sysfs_is_unknown_with_reason(self):
        raw = c.read_network(FakeFS({}, set()))
        self.assertEqual(raw["kind"], m.NETWORK_UNKNOWN)
        self.assertIn("读 /sys/class/net 失败", raw["reason"])

    def test_parse_wireless_quality_sample(self):
        text = WIRELESS_HEADER + (
            "  wlan0: 0000   70.  -40.  -256        0      0      0      0      0\n"
            "  wlan1: 0000   35.  -70.  -256        0      0      0      0      0\n")
        self.assertEqual(c.parse_wireless_quality(text),
                         {"wlan0": 100, "wlan1": 50})

    def test_parse_wireless_quality_garbage_is_skipped(self):
        text = WIRELESS_HEADER + "  wlan0: garbage\n"
        self.assertEqual(c.parse_wireless_quality(text), {})


# ---------------------------------------------------------------------------
# ② 音量（pactl → wpctl）
# ---------------------------------------------------------------------------
def runner_from(table):
    """table: {命令首两个词: (rc, stdout)}；未命中返回 (-1, "")。"""
    calls = []

    def runner(argv):
        calls.append(argv)
        key = " ".join(argv[:2])
        return table.get(key, (-1, ""))

    runner.calls = calls
    return runner


class ReadVolumeTest(unittest.TestCase):
    def test_pactl_path(self):
        runner = runner_from({
            "pactl get-sink-mute": (0, "Mute: no\n"),
            "pactl get-sink-volume": (
                0, "Volume: front-left: 32768 /  50% / -18.06 dB,"
                   "   front-right: 32768 /  50% / -18.06 dB\n"),
        })
        raw = c.read_volume(runner)
        self.assertEqual(raw, {"available": True, "level": 50, "muted": False})

    def test_pactl_muted(self):
        runner = runner_from({
            "pactl get-sink-mute": (0, "Mute: yes\n"),
            "pactl get-sink-volume": (0, "Volume: mono: 100% / 0 dB\n"),
        })
        self.assertEqual(c.read_volume(runner)["muted"], True)

    def test_wpctl_fallback(self):
        runner = runner_from({
            "wpctl get-volume": (0, "Volume: 0.42\n"),
        })
        raw = c.read_volume(runner)
        self.assertEqual(raw, {"available": True, "level": 42, "muted": False})

    def test_wpctl_muted(self):
        runner = runner_from({"wpctl get-volume": (0, "Volume: 1.00 [MUTED]\n")})
        self.assertEqual(c.read_volume(runner),
                         {"available": True, "level": 100, "muted": True})

    def test_both_missing_degrades(self):
        raw = c.read_volume(runner_from({}))
        self.assertFalse(raw["available"])
        self.assertIn("pactl", raw["reason"])
        self.assertIn("wpctl", raw["reason"])

    def test_parse_pactl_percent_variants(self):
        self.assertEqual(c.parse_pactl_percent("Volume: 100% / 0 dB"), 100)
        self.assertEqual(c.parse_pactl_percent("no percent here"), None)

    def test_parse_pactl_mute_variants(self):
        self.assertIs(c.parse_pactl_mute("Mute: yes"), True)
        self.assertIs(c.parse_pactl_mute("Mute: no"), False)
        self.assertIsNone(c.parse_pactl_mute("??"))

    def test_parse_wpctl_not_a_volume_line(self):
        self.assertEqual(c.parse_wpctl("error: no such sink"), (None, None))


# ---------------------------------------------------------------------------
# ③ 电池（/sys/class/power_supply）
# ---------------------------------------------------------------------------
def battery_fs(entries):
    """entries: {name: {filename: content}}"""
    files, dirs = {}, {"/sys/class/power_supply"}
    for name, content in entries.items():
        base = "/sys/class/power_supply/%s" % name
        dirs.add(base)
        for filename, text in content.items():
            files["%s/%s" % (base, filename)] = text
    return FakeFS(files, dirs)


class ReadBatteryTest(unittest.TestCase):
    def test_charging_battery(self):
        fs = battery_fs({"BAT0": {"type": "Battery\n", "capacity": "42\n",
                                  "status": "Charging\n"}})
        self.assertEqual(c.read_battery(fs),
                         {"present": True, "percent": 42, "state": "charging",
                          "reason": ""})

    def test_no_battery_directory_means_no_battery(self):
        """台式机：目录在但里面没有 type=Battery → present=False（电池槽位隐藏）。"""
        fs = battery_fs({"AC": {"type": "Mains\n"}})
        raw = c.read_battery(fs)
        self.assertFalse(raw["present"])
        self.assertIn("没有电池", raw["reason"])

    def test_missing_sysfs_degrades(self):
        raw = c.read_battery(FakeFS({}, set()))
        self.assertFalse(raw["present"])
        self.assertIn("读 /sys/class/power_supply 失败", raw["reason"])

    def test_capacity_garbage_keeps_presence(self):
        fs = battery_fs({"BAT0": {"type": "Battery\n", "capacity": "??\n",
                                  "status": "Discharging\n"}})
        raw = c.read_battery(fs)
        self.assertTrue(raw["present"])
        self.assertIsNone(raw["percent"])
        self.assertIn("capacity", raw["reason"])

    def test_parse_battery_status_variants(self):
        self.assertEqual(c.parse_battery_status("Charging\n"), "charging")
        self.assertEqual(c.parse_battery_status("Discharging\n"), "discharging")
        self.assertEqual(c.parse_battery_status("Full\n"), "full")
        self.assertEqual(c.parse_battery_status("weird\n"), "unknown")
        self.assertEqual(c.parse_battery_status(None), "unknown")


# ---------------------------------------------------------------------------
# ④ token（契约 §0.5 + TOKEN-DESIGN §2）
# ---------------------------------------------------------------------------
class TokenTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="ming-token-test-")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_issue_token_creates_0600_file(self):
        token, detail = c.issue_token(self.tmp, "0123456789abcdef")
        self.assertIsNotNone(token, detail)
        path = os.path.join(self.tmp, token)
        self.assertTrue(os.path.isfile(path))
        mode = stat.S_IMODE(os.stat(path).st_mode)
        self.assertEqual(mode, 0o600)
        # 目录也必须是 0700（TOKEN-DESIGN §2）
        self.assertEqual(stat.S_IMODE(os.stat(self.tmp).st_mode), 0o700)

    def test_issue_token_refuses_to_overwrite(self):
        """O_EXCL：已存在的 token 不能被复用（防预置/重放）。"""
        c.issue_token(self.tmp, "dup")
        token, detail = c.issue_token(self.tmp, "dup")
        self.assertIsNone(token)
        self.assertIn("创建 token 文件失败", detail)

    def test_new_token_is_uuid4_shaped(self):
        text = c.new_token_text()
        self.assertEqual(len(text), 36)
        self.assertEqual(text[14], "4")          # UUID v4


# ---------------------------------------------------------------------------
# ⑤ Session1 客户端（假 Gio / 假 connection）
# ---------------------------------------------------------------------------
class FakeReply:
    def __init__(self, values):
        self.values = values

    def unpack(self):
        return self.values


class FakeGLib:
    class Variant:
        def __init__(self, signature, value=()):
            self.signature = signature
            self.value = value

        def __repr__(self):
            return "Variant(%s, %r)" % (self.signature, self.value)


class FakeGio:
    class BusType:
        SESSION = 1
        SYSTEM = 2

    class DBusCallFlags:
        NONE = 0

    def __init__(self, connection):
        self.connection = connection
        self.bus_get_calls = 0

    def bus_get_sync(self, bus_type, cancellable):
        self.bus_get_calls += 1
        if isinstance(self.connection, Exception):
            raise self.connection
        return self.connection


class FakeConnection:
    def __init__(self, owned=True, methods_xml=None, introspect_error=None,
                 call_error=None):
        self.owned = owned
        self.methods_xml = methods_xml
        self.introspect_error = introspect_error
        self.call_error = call_error
        self.calls = []

    def call_sync(self, bus_name, path, interface, method, params, reply_type,
                  flags, timeout, cancellable):
        self.calls.append((bus_name, path, interface, method,
                           getattr(params, "value", None),
                           getattr(params, "signature", None)))
        if self.call_error is not None:
            raise self.call_error
        if method == "NameHasOwner":
            return FakeReply((self.owned,))
        if method in ("CanSuspend", "CanHibernate"):
            return FakeReply((getattr(self, "can_value", "yes"),))
        if method == "Introspect":
            if self.introspect_error is not None:
                raise self.introspect_error
            return FakeReply((self.methods_xml,))
        return FakeReply((None,))


def session_client(connection, timeout_ms=100):
    return c.SessionClient(gio=(FakeGio(connection), FakeGLib),
                           timeout_ms=timeout_ms)


XML = """<node>
  <interface name="os.ming.Session1">
    <method name="Lock"/><method name="Logout"/><method name="Reboot"/>
    <method name="Shutdown"/><method name="Suspend"/><method name="Hibernate"/>
  </interface>
</node>"""


class SessionClientTest(unittest.TestCase):
    def test_probe_unreachable_when_no_owner(self):
        raw = session_client(FakeConnection(owned=False)).probe()
        self.assertFalse(raw["reachable"])
        self.assertIn("os.ming.Session", raw["reason"])

    def test_probe_without_gi_is_unreachable(self):
        client = c.SessionClient(gio=(None, None))
        raw = client.probe()
        self.assertFalse(raw["reachable"])
        self.assertIn("D-Bus", raw["reason"])

    def test_probe_bus_failure_is_unreachable(self):
        raw = session_client(FakeConnection()).probe()
        client = c.SessionClient(
            gio=(FakeGio(RuntimeError("no bus")), FakeGLib))
        raw = client.probe()
        self.assertFalse(raw["reachable"])
        self.assertIn("连接会话总线失败", raw["reason"])

    def test_probe_reads_methods_from_introspection(self):
        raw = session_client(FakeConnection(methods_xml=XML)).probe()
        self.assertTrue(raw["reachable"])
        self.assertIn("Hibernate", raw["methods"])
        self.assertIn("Suspend", raw["methods"])

    def test_probe_introspection_failure_falls_back_to_contract(self):
        raw = session_client(
            FakeConnection(introspect_error=RuntimeError("no introspect"))).probe()
        self.assertTrue(raw["reachable"])
        self.assertEqual(sorted(raw["methods"]),
                         sorted(m.CONTRACT_SESSION_METHODS))
        self.assertNotIn("Hibernate", raw["methods"])

    def test_call_without_token_sends_empty_signature(self):
        connection = FakeConnection()
        ok, detail = session_client(connection).call("Suspend")
        self.assertTrue(ok, detail)
        self.assertEqual(connection.calls[-1][3], "Suspend")
        self.assertEqual(connection.calls[-1][5], "()")

    def test_call_with_token_sends_string_argument(self):
        connection = FakeConnection()
        ok, _ = session_client(connection).call("Shutdown", token="abc")
        self.assertTrue(ok)
        self.assertEqual(connection.calls[-1][5], "(s)")
        self.assertEqual(connection.calls[-1][4], ("abc",))

    def test_call_failure_is_reported_not_raised(self):
        connection = FakeConnection(call_error=RuntimeError("boom"))
        ok, detail = session_client(connection).call("Reboot", token="t")
        self.assertFalse(ok)
        self.assertIn("Reboot 调用失败", detail)

    def test_call_empty_method_is_rejected(self):
        ok, detail = session_client(FakeConnection()).call("")
        self.assertFalse(ok)
        self.assertIn("空方法名", detail)


# ---------------------------------------------------------------------------
# ⑤b login1 能力查询（契约 §7.2）
# ---------------------------------------------------------------------------
class Login1ClientTest(unittest.TestCase):
    def client(self, connection):
        return c.Login1Client(gio=(FakeGio(connection), FakeGLib))

    def test_can_returns_value(self):
        connection = FakeConnection()
        connection.can_value = "no"
        self.assertEqual(self.client(connection).can("CanSuspend"), "no")

    def test_can_without_gi_is_none(self):
        self.assertIsNone(c.Login1Client(gio=(None, None)).can("CanSuspend"))

    def test_capabilities_collects_both(self):
        caps = self.client(FakeConnection()).capabilities()
        self.assertIn("can_suspend", caps)
        self.assertIn("can_hibernate", caps)

    def test_capabilities_failure_is_none_not_exception(self):
        client = c.Login1Client(gio=(FakeGio(RuntimeError("no bus")), FakeGLib))
        caps = client.capabilities()
        self.assertIsNone(caps["can_suspend"])
        self.assertIn("logind", caps["reason"])


# ---------------------------------------------------------------------------
# ⑥ 聚合器：采集失败降级 + 动作分发
# ---------------------------------------------------------------------------
class SpySession:
    def __init__(self, reachable=True):
        self.reachable = reachable
        self.calls = []

    def probe(self):
        return {"reachable": self.reachable,
                "methods": list(m.CONTRACT_SESSION_METHODS),
                "reason": "" if self.reachable else "会话服务未运行"}

    def call(self, method, token=None):
        self.calls.append((method, token))
        return True, "ok"


class SpyLogin1:
    def __init__(self, can_suspend="yes", can_hibernate="no"):
        self.caps = {"can_suspend": can_suspend,
                     "can_hibernate": can_hibernate, "reason": ""}
        self.calls = 0

    def capabilities(self):
        self.calls += 1
        return dict(self.caps)


class CollectorTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="ming-collect-test-")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def collector(self, fs=None, runner=None, session=None, login1=None):
        return c.StatusCollector(fs=fs or FakeFS({}, set()),
                                 runner=runner or runner_from({}),
                                 session=session or SpySession(),
                                 token_directory=self.tmp,
                                 login1=login1 or SpyLogin1())

    def test_snapshot_with_every_source_failing_does_not_raise(self):
        """三条源全挂（macOS 现状）→ 快照仍然是"未知"，不抛。"""
        snap = self.collector().snapshot()
        self.assertEqual(snap.network.icon, "net-unknown")
        self.assertEqual(snap.volume.icon, "vol-unknown")
        self.assertFalse(snap.battery.visible)
        self.assertFalse(snap.menu[0].enabled)     # 会话尚未探测 → 不可达

    def test_snapshot_after_session_probe_enables_menu(self):
        collector = self.collector()
        collector.probe_session()
        snap = collector.snapshot()
        self.assertTrue(m.menu_item(snap.menu, "lock").enabled)

    def test_probe_power_gates_suspend_in_snapshot(self):
        login1 = SpyLogin1(can_suspend="no")
        collector = self.collector(login1=login1)
        collector.probe_session()
        collector.probe_power()
        snap = collector.snapshot()
        self.assertEqual(login1.calls, 1)
        self.assertFalse(m.menu_item(snap.menu, "suspend").enabled)

    def test_probe_power_failure_does_not_gate(self):
        class Broken:
            def capabilities(self):
                raise RuntimeError("boom")

        collector = self.collector(login1=Broken())
        collector.probe_session()
        collector.probe_power()
        snap = collector.snapshot()
        self.assertTrue(m.menu_item(snap.menu, "suspend").enabled)

    def test_dispatch_suspend_has_no_token(self):
        spy = SpySession()
        collector = self.collector(session=spy)
        ok, _ = collector.dispatch("suspend")
        self.assertTrue(ok)
        self.assertEqual(spy.calls, [("Suspend", None)])

    def test_dispatch_shutdown_issues_token(self):
        spy = SpySession()
        collector = self.collector(session=spy)
        ok, _ = collector.dispatch("shutdown")
        self.assertTrue(ok)
        method, token = spy.calls[0]
        self.assertEqual(method, "Shutdown")
        self.assertIsNotNone(token)
        self.assertTrue(os.path.isfile(os.path.join(self.tmp, token)))

    def test_dispatch_unknown_key_fails(self):
        collector = self.collector()
        ok, detail = collector.dispatch("selfdestruct")
        self.assertFalse(ok)
        self.assertIn("未知的菜单动作", detail)

    def test_dispatch_refuses_when_token_cannot_be_issued(self):
        """签不出 token 就**不执行**（不能"没凭证也照样关机"）。"""
        spy = SpySession()
        collector = c.StatusCollector(fs=FakeFS({}, set()),
                                      runner=runner_from({}), session=spy,
                                      token_directory="/proc/nonexistent/x")
        ok, detail = collector.dispatch("reboot")
        self.assertFalse(ok)
        self.assertIn("确认凭证", detail)
        self.assertEqual(spy.calls, [])

    def test_method_for_all_menu_actions(self):
        collector = self.collector()
        self.assertEqual(collector.method_for("shutdown"), "Shutdown")
        self.assertEqual(collector.method_for("lock"), "Lock")
        self.assertEqual(collector.method_for("hibernate"), "Hibernate")
        self.assertIsNone(collector.method_for("nope"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
