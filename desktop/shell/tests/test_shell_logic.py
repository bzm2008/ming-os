# 职责：ming-shell 的纯逻辑单测 —— **不需要 GTK、不需要 X server、不需要 Linux**，
#       在 macOS 上直接 `python3 -m unittest` 即可跑。
#       覆盖：就绪 IPC 的帧编解码与 ping 应答（与 session-probe 对端协议逐字对齐）、
#       时钟格式化与"真的在走"、令牌取值与 CSS 引用（零硬编码色值）、
#       单实例锁语义、_NET_MOVERESIZE_WINDOW 位掩码。
# 契约：desktop/session/src/session-probe-live.c（探测端）
#       desktop/session/src/session-ipc.c（帧格式：4 字节小端长度 + payload）
#       desktop/session/src/session-probe.c（ming_probe_ipc_verdict / sock_path）
# 状态：M3 第 1 步
# 负责人：ming-shell（桌面外壳）
#
# 跑法：
#   python3 -m unittest discover -s desktop/shell/tests -t desktop/shell -v
import json
import os
import socket
import sys
import tempfile
import threading
import time
import unittest

_HERE = os.path.dirname(os.path.abspath(__file__))
_PKG_ROOT = os.path.dirname(_HERE)          # desktop/shell
if _PKG_ROOT not in sys.path:
    sys.path.insert(0, _PKG_ROOT)

from ming_shell import clock, ipc, tokens          # noqa: E402


# ---------------------------------------------------------------------------
# 对端协议的"参考实现" —— 逐字照抄 session-ipc.c 的行为，用来交叉验证
# ---------------------------------------------------------------------------
def session_send_frame(fd, payload):
    """session-ipc.c: ming_ipc_send_frame() —— 4 字节小端长度 + payload。"""
    data = payload.encode("utf-8")
    fd.sendall(len(data).to_bytes(4, "little") + data)


def session_recv_frame(sock):
    """session-ipc.c: ming_ipc_recv_frame() —— 读 4 字节小端长度再读 payload。

    对端拒绝 len == 0 或 len > 4MiB（返回 NULL）。
    """
    header = b""
    while len(header) < 4:
        chunk = sock.recv(4 - len(header))
        if not chunk:
            return None
        header += chunk
    length = int.from_bytes(header, "little")
    if length == 0 or length > 4 * 1024 * 1024:
        return None
    body = b""
    while len(body) < length:
        chunk = sock.recv(length - len(body))
        if not chunk:
            return None
        body += chunk
    return body.decode("utf-8")


def session_ipc_verdict(resp):
    """session-probe.c: ming_probe_ipc_verdict() —— strstr("\"result\":\"ok\")。"""
    if resp is None:
        return False
    return '"result":"ok"' in resp


class FrameProtocolTest(unittest.TestCase):
    """帧编解码必须与 session-ipc.c 逐字节兼容。"""

    def test_encode_is_little_endian_length_prefixed(self):
        frame = ipc.encode_frame('{"type":"ping"}')
        payload = b'{"type":"ping"}'
        self.assertEqual(len(frame), 4 + len(payload))
        self.assertEqual(frame[:4], len(payload).to_bytes(4, "little"))
        self.assertEqual(frame[4:], payload)
        # 15 字节 → 0f 00 00 00（小端），不是 00 00 00 0f。
        self.assertEqual(frame[:4], b"\x0f\x00\x00\x00")

    def test_decode_single_frame(self):
        frame = ipc.encode_frame("hello")
        frames, rest = ipc.decode_frames(frame)
        self.assertEqual(frames, ["hello"])
        self.assertEqual(rest, b"")

    def test_decode_partial_frame_keeps_remainder(self):
        frame = ipc.encode_frame('{"type":"ping"}')
        frames, rest = ipc.decode_frames(frame[:6])
        self.assertEqual(frames, [])
        self.assertEqual(rest, frame[:6])
        # 补齐后能解出
        frames, rest = ipc.decode_frames(rest + frame[6:])
        self.assertEqual(frames, ['{"type":"ping"}'])
        self.assertEqual(rest, b"")

    def test_decode_multiple_frames_in_one_buffer(self):
        buf = ipc.encode_frame("a") + ipc.encode_frame("bb")
        frames, rest = ipc.decode_frames(buf)
        self.assertEqual(frames, ["a", "bb"])
        self.assertEqual(rest, b"")

    def test_decode_rejects_zero_length_frame(self):
        # 对端（session）拒绝 len==0；我们也不能卡在等 0 字节上。
        frames, rest = ipc.decode_frames(b"\x00\x00\x00\x00")
        self.assertEqual(frames, [])
        self.assertEqual(rest, b"")

    def test_decode_rejects_oversize_frame(self):
        oversize = (4 * 1024 * 1024 + 1).to_bytes(4, "little")
        frames, rest = ipc.decode_frames(oversize + b"x")
        self.assertEqual(frames, [])
        self.assertEqual(rest, b"")


class PingResponseTest(unittest.TestCase):
    """回包必须让 session 的 strstr 判定通过。"""

    def test_ok_response_has_no_spaces(self):
        # json.dumps 默认会插空格（{"result": "ok"}），那样 strstr 找不到。
        self.assertEqual(ipc.OK_RESPONSE, '{"result":"ok"}')
        self.assertNotIn(" ", ipc.OK_RESPONSE)

    def test_session_verdict_accepts_our_response(self):
        self.assertTrue(session_ipc_verdict(ipc.OK_RESPONSE))

    def test_session_verdict_rejects_spaced_json(self):
        # 反例：证明"为什么必须 separators"，不是空谈。
        spaced = json.dumps({"result": "ok"})
        self.assertFalse(session_ipc_verdict(spaced))

    def test_response_for_ping(self):
        self.assertEqual(ipc.response_for('{"type":"ping"}'), ipc.OK_RESPONSE)

    def test_response_for_unknown_is_none(self):
        # 不认识的请求不应答（与 session 的 IPC 语义一致：等对端超时）。
        self.assertIsNone(ipc.response_for('{"type":"logout"}'))
        self.assertIsNone(ipc.response_for('{"type":"get_status"}'))

    def test_response_for_malformed_is_none(self):
        self.assertIsNone(ipc.response_for("not json"))
        self.assertIsNone(ipc.response_for("[1,2,3]"))


class SocketPathTest(unittest.TestCase):
    """路径必须与 session-probe.c:ming_probe_sock_path() 一致。"""

    def test_path_matches_session_layout(self):
        self.assertEqual(ipc.socket_path("/run/user/1000", "shell"),
                         "/run/user/1000/ming/shell.sock")

    def test_missing_inputs_return_none(self):
        self.assertIsNone(ipc.socket_path("", "shell"))
        self.assertIsNone(ipc.socket_path("/run/user/1000", ""))

    def test_default_component_names_cover_session_table(self):
        # session-launch.c：COMP_SHELL 与 COMP_NOTIFICATIONS 的 binary 都是
        # ming-shell，两者都走 IPC 判据 → 两个 socket 都要建。
        self.assertIn("shell", ipc.DEFAULT_COMPONENT_NAMES)
        self.assertIn("notifications", ipc.DEFAULT_COMPONENT_NAMES)


class ReadinessServerTest(unittest.TestCase):
    """真实起 socket，用 session 的参考实现去 ping。"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="ming-shell-test-")
        self.server = ipc.ReadinessServer(self.tmp)

    def tearDown(self):
        self.server.close()
        # 清掉临时目录（socket 已由 close() unlink）
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_bind_creates_sockets_with_0600(self):
        errors = self.server.bind()
        self.assertEqual(errors, [])
        for name in ipc.DEFAULT_COMPONENT_NAMES:
            path = ipc.socket_path(self.tmp, name)
            self.assertTrue(os.path.exists(path), path)
            mode = os.stat(path).st_mode & 0o777
            self.assertEqual(mode, 0o600, "%s mode=%o" % (path, mode))

    def test_runtime_dir_is_0700(self):
        self.server.bind()
        mode = os.stat(os.path.join(self.tmp, "ming")).st_mode & 0o777
        self.assertEqual(mode, 0o700)

    def test_ping_roundtrip_satisfies_session_probe(self):
        """端到端：按 session-probe-live.c 的流程发 ping，回包要判 ready。"""
        self.assertEqual(self.server.bind(), [])
        path = ipc.socket_path(self.tmp, "shell")
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(2.0)
        try:
            sock.connect(path)
            session_send_frame(sock, '{"type":"ping"}')
            # 服务端不是线程：在测试里手动驱动（等价于 GLib 主循环回调）。
            listen_fd = self.server.listen_fds()[0]
            accepted = self.server.accept_from(listen_fd)
            self.assertEqual(len(accepted), 1)
            self.assertTrue(self.server.service(accepted[0]))
            resp = session_recv_frame(sock)
        finally:
            sock.close()
        self.assertIsNotNone(resp)
        self.assertTrue(session_ipc_verdict(resp),
                        "session 会判 not ready，实际回包=%r" % (resp,))

    def test_close_unlinks_sockets(self):
        self.server.bind()
        paths = [ipc.socket_path(self.tmp, n)
                 for n in ipc.DEFAULT_COMPONENT_NAMES]
        self.server.close()
        for path in paths:
            self.assertFalse(os.path.exists(path), "残留 socket: %s" % path)

    def test_rebind_replaces_stale_socket(self):
        """上一次崩溃留下的 socket 节点必须能被清掉并重新 bind。"""
        self.server.bind()
        # 模拟崩溃：不 close，直接丢掉引用（节点留在文件系统上）。
        for _fd, (_name, sock) in list(self.server.listeners.items()):
            sock.close()
        self.server.listeners.clear()
        self.assertTrue(os.path.exists(ipc.socket_path(self.tmp, "shell")))

        second = ipc.ReadinessServer(self.tmp)
        try:
            self.assertEqual(second.bind(), [])
        finally:
            second.close()

    def test_missing_runtime_dir_degrades(self):
        server = ipc.ReadinessServer(None)
        errors = server.bind()
        self.assertTrue(errors)
        self.assertIn("XDG_RUNTIME_DIR", errors[0])
        self.assertEqual(server.listen_fds(), [])


class ClockTest(unittest.TestCase):
    """时钟必须真的在走，且格式跟随 locale。"""

    def test_tick_text_changes_with_seconds(self):
        base = 1700000000.0
        first, changed1 = clock.tick_text(None, base)
        second, changed2 = clock.tick_text(first, base + 1.0)
        self.assertTrue(changed1)          # 首次必变（之前是 None）
        self.assertTrue(changed2)          # 隔一秒必变
        self.assertNotEqual(first, second)

    def test_tick_text_stable_within_same_second(self):
        base = 1700000000.0
        first, _ = clock.tick_text(None, base)
        second, changed = clock.tick_text(first, base + 0.1)
        self.assertFalse(changed)
        self.assertEqual(first, second)

    def test_format_uses_locale_time_representation(self):
        # %X 是 locale 时间表示；与手工 %H:%M:%S 对比，证明走的是 strftime。
        base = 1700000000.0
        self.assertEqual(clock.format_now(base),
                         time.strftime("%X", time.localtime(base)))

    def test_format_falls_back_when_locale_missing(self):
        base = 1700000000.0
        text = clock.format_now(base, use_locale=False)
        self.assertEqual(text, time.strftime("%H:%M:%S", time.localtime(base)))

    def test_tick_interval_is_one_second(self):
        self.assertEqual(clock.TICK_MS, 1000)

    def test_seconds_until_next_tick_in_range(self):
        value = clock.seconds_until_next_tick(1700000000.25)
        self.assertGreaterEqual(value, 1)
        self.assertLessEqual(value, 1000)


class TokensTest(unittest.TestCase):
    """令牌取值与 CSS 引用 —— 重点证明**零硬编码色值**。"""

    def _fake_tokens(self, uses_vars):
        data = {
            "--ming-size-topbar": "32px",
            "--ming-font-size-caption": "11px",
            "--ming-space-3": "12px",
            "--ming-space-1": "4px",
            "--ming-radius-sm": "4px",
            "--ming-border-width": "1px",
            "--ming-size-icon-sm": "16px",
            "--ming-color-topbar-bg": "rgba(255, 255, 255, 0.88)",
            "--ming-color-text": "#1B2320",
        }
        return tokens.Tokens("/tmp", "/tmp/tokens.css", data, uses_vars)

    def test_size_tokens_parse_px(self):
        tok = self._fake_tokens(False)
        self.assertEqual(tok.get_size("size-topbar"), 32)
        self.assertEqual(tok.get_size("font-size-caption"), 11)
        self.assertEqual(tok.get_size("space-3"), 12)

    def test_size_token_missing_uses_fallback(self):
        tok = self._fake_tokens(False)
        self.assertEqual(tok.get_size("no-such-token", 7), 7)

    def test_color_reference_is_var_on_416(self):
        tok = self._fake_tokens(True)
        self.assertEqual(tok.color("color-topbar-bg"),
                         "var(--ming-color-topbar-bg)")

    def test_color_reference_is_define_color_on_414(self):
        # GTK 4.14 用 @--ming-color-*（实测可解析）。
        tok = self._fake_tokens(False)
        self.assertEqual(tok.color("color-topbar-bg"),
                         "@--ming-color-topbar-bg")

    def test_stylesheet_has_zero_literal_hex_colors(self):
        """核心断言：样式表里不许出现任何字面 #RRGGBB 色值。"""
        import re
        for uses_vars in (True, False):
            css = tokens.build_stylesheet(self._fake_tokens(uses_vars))
            literals = re.findall(r"#[0-9a-fA-F]{6}", css)
            self.assertEqual(literals, [],
                             "uses_vars=%s 出现硬编码色值: %s"
                             % (uses_vars, literals))

    def test_stylesheet_has_zero_literal_rgb_colors(self):
        import re
        css = tokens.build_stylesheet(self._fake_tokens(False))
        self.assertEqual(re.findall(r"rgba?\(", css), [])

    def test_stylesheet_uses_token_sizes(self):
        css = tokens.build_stylesheet(self._fake_tokens(False))
        self.assertIn("min-height: 32px", css)      # size-topbar
        self.assertIn("font-size: 11px", css)       # font-size-caption

    def test_pick_css_path_by_gtk_version(self):
        class FakeGtk415:
            @staticmethod
            def get_major_version():
                return 4

            @staticmethod
            def get_minor_version():
                return 15

        class FakeGtk416:
            @staticmethod
            def get_major_version():
                return 4

            @staticmethod
            def get_minor_version():
                return 16

        self.assertTrue(tokens.pick_css_path("/d", FakeGtk415())
                        .endswith("tokens-gtk414.css"))
        self.assertTrue(tokens.pick_css_path("/d", FakeGtk416())
                        .endswith("tokens.css"))
        self.assertFalse(tokens.uses_css_variables(FakeGtk415()))
        self.assertTrue(tokens.uses_css_variables(FakeGtk416()))

    def test_real_generated_gtk414_css_declares_used_tokens(self):
        """若生成器产物在，核对顶栏用到的令牌都真的在 tokens-gtk414.css 里。"""
        path = os.path.join(tokens.cache_dir(), tokens.TOKENS_GTK414_CSS)
        if not os.path.exists(path):
            self.skipTest("tokens-gtk414.css 未生成（先跑 ming-tokens-gen）")
        with open(path, "r", encoding="utf-8") as handle:
            css = handle.read()
        for name in ("--ming-color-topbar-bg", "--ming-color-text",
                     "--ming-color-text-muted", "--ming-color-border",
                     "--ming-color-surface-subtle", "--ming-color-surface-sunken"):
            self.assertIn("@define-color %s " % name, css,
                          "tokens-gtk414.css 缺少 %s" % name)


class InstanceLockTest(unittest.TestCase):
    """flock 单实例语义（这是无 session bus 时唯一的去重手段）。"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="ming-shell-lock-")

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_first_acquire_succeeds(self):
        from ming_shell.app import InstanceLock
        lock = InstanceLock(self.tmp)
        try:
            acquired, detail = lock.acquire()
            self.assertTrue(acquired, detail)
            self.assertTrue(os.path.exists(lock.path))
        finally:
            lock.release()

    def test_second_acquire_fails_while_held(self):
        from ming_shell.app import InstanceLock
        first = InstanceLock(self.tmp)
        second = InstanceLock(self.tmp)
        try:
            acquired1, _ = first.acquire()
            self.assertTrue(acquired1)
            acquired2, detail = second.acquire()
            self.assertFalse(acquired2, "第二个实例竟然拿到了锁")
            self.assertIn("another instance", detail)
        finally:
            first.release()
            second.release()

    def test_lock_released_allows_next_instance(self):
        from ming_shell.app import InstanceLock
        first = InstanceLock(self.tmp)
        acquired1, _ = first.acquire()
        self.assertTrue(acquired1)
        first.release()
        second = InstanceLock(self.tmp)
        try:
            acquired2, detail = second.acquire()
            self.assertTrue(acquired2, detail)
        finally:
            second.release()

    def test_missing_runtime_dir_degrades_to_no_lock(self):
        from ming_shell.app import InstanceLock
        lock = InstanceLock(None)
        acquired, detail = lock.acquire()
        self.assertTrue(acquired)       # 不能因为没 XDG_RUNTIME_DIR 就起不来
        self.assertIn("skipped", detail)


class MoveresizeFlagsTest(unittest.TestCase):
    """_NET_MOVERESIZE_WINDOW 的 data.l[0] 位布局。"""

    def test_default_flags_set_x_and_y(self):
        from ming_shell.x11 import moveresize_flags
        flags = moveresize_flags(gravity=1, source=1, set_x=True, set_y=True)
        self.assertEqual(flags & 0xFF, 1)              # gravity
        self.assertEqual((flags >> 8) & 0x0F, 1)       # source indication
        self.assertTrue(flags & (1 << 12))             # X 有效
        self.assertTrue(flags & (1 << 13))             # Y 有效
        self.assertFalse(flags & (1 << 14))            # W 不交给 WM
        self.assertFalse(flags & (1 << 15))            # H 不交给 WM

    def test_all_fields(self):
        from ming_shell.x11 import moveresize_flags
        flags = moveresize_flags(set_x=True, set_y=True, set_w=True, set_h=True)
        for bit in (12, 13, 14, 15):
            self.assertTrue(flags & (1 << bit), "bit %d 应为 1" % bit)


class CliTest(unittest.TestCase):
    """--version / --help 不依赖 GTK（无显示环境也能用）。"""

    def test_version_returns_zero(self):
        from ming_shell.app import main, version_text
        self.assertEqual(main(["--version"]), 0)
        self.assertIn("ming-shell", version_text())

    def test_help_returns_zero(self):
        from ming_shell.app import main
        self.assertEqual(main(["--help"]), 0)

    def test_parse_argv_splits_known_and_rest(self):
        from ming_shell.app import _parse_argv
        opts = _parse_argv(["--no-ipc", "--gapplication-service"])
        self.assertTrue(opts["no_ipc"])
        self.assertEqual(opts["rest"], ["--gapplication-service"])


if __name__ == "__main__":
    unittest.main(verbosity=2)


class GtkWiringTest(unittest.TestCase):
    """用 stub 模拟 gi.repository，验证 TopBar 的**调用序列**（不需要真 GTK）。

    这不是替代 GUI 验收，而是把"几何/令牌接线"的回归钉死在 CI 里：
    一旦有人把 set_size_request 的屏宽改成写死值、或把样式表改成字面色值，
    这里就会红。真窗口行为仍需 X server 验证（见 tests/acceptance.sh）。
    """

    def _install_fakes(self):
        import types
        calls = []

        class Rec:
            def __init__(self, *a, **k):
                calls.append(("init", type(self).__name__))

            def __getattr__(self, name):
                def f(*a, **k):
                    calls.append((name, a))
                    return Rec()
                return f

        class CssProvider:
            def load_from_data(self, data, n):
                calls.append(("load_from_data", len(data)))

        class StyleContext:
            @staticmethod
            def add_provider_for_display(display, provider, prio):
                calls.append(("add_provider", prio))

        class Monitor:
            def is_primary(self):
                return True

            def get_geometry(self):
                class G:
                    width = 1280
                    height = 800
                return G()

        class MonitorList:
            def get_n_items(self):
                return 1

            def get_item(self, index):
                return Monitor()

        class Display:
            @staticmethod
            def get_default():
                return Display()

            def get_monitors(self):
                return MonitorList()

            def get_primary_monitor(self):
                # GTK4 移除了 Gdk.Monitor.is_primary()（实测 4.4.1 不存在），
                # 生产代码改用 Gdk.Display.get_primary_monitor()。
                # 假 Display 必须同步提供，否则「假的比真的宽松」——
                # 测试会放过一个真机上必崩的调用。
                monitors = self.get_monitors()
                for i in range(monitors.get_n_items()):
                    m = monitors.get_item(i)
                    if getattr(m, "is_primary", lambda: False)():
                        return m
                return monitors.get_item(0) if monitors.get_n_items() else None

        class Window(Rec):
            def connect(self, *a):
                calls.append(("connect", a[0]))

        class Label(Rec):
            def __init__(self, *a, **k):
                calls.append(("Label", k.get("label")))
                self._text = k.get("label")

            def set_text(self, text):
                calls.append(("set_text", text))
                self._text = text

        class Image(Rec):
            @staticmethod
            def new_from_icon_name(name):
                calls.append(("icon", name))
                return Rec()

        class Application(Rec):
            def run(self, args):
                calls.append(("run", tuple(args)))
                return 0

        fake_gi = types.ModuleType("gi")
        fake_gi.require_version = lambda *a: calls.append(("require_version", a))
        repo = types.ModuleType("gi.repository")
        repo.Gtk = types.SimpleNamespace(
            Application=Application, ApplicationWindow=Window, Window=Window,
            CssProvider=CssProvider, StyleContext=StyleContext, Box=Rec,
            Button=Rec, Label=Label, Image=Image,
            # M3 第 3 步：状态区用到的两个控件（假 gi 必须覆盖 panel.py 的用法）
            MenuButton=Rec, Popover=Rec,
            Orientation=types.SimpleNamespace(HORIZONTAL=0, VERTICAL=1),
            Align=types.SimpleNamespace(FILL=0, CENTER=1),
            STYLE_PROVIDER_PRIORITY_APPLICATION=600,
            get_major_version=lambda: 4, get_minor_version=lambda: 14,
            get_micro_version=lambda: 5)
        repo.Gdk = types.SimpleNamespace(Display=Display)
        def _timeout_add(ms, cb):
            calls.append(("timeout_add", (ms,)))
            return 1

        repo.GLib = types.SimpleNamespace(
            timeout_add=_timeout_add,
            io_add_watch=lambda *a: 1,
            source_remove=lambda s: None, PRIORITY_DEFAULT=0,
            IOCondition=types.SimpleNamespace(IN=1, HUP=2),
            SOURCE_CONTINUE=True, SOURCE_REMOVE=False)
        repo.Gio = types.SimpleNamespace(
            # 只给 FLAGS_NONE：与 GLib 2.68 的真实情况一致（见 test_shell1_service）。
            ApplicationFlags=types.SimpleNamespace(FLAGS_NONE=0))
        fake_gi.repository = repo

        saved = {}
        for name in ("gi", "gi.repository", "ming_shell.panel"):
            saved[name] = sys.modules.pop(name, None)
        sys.modules["gi"] = fake_gi
        sys.modules["gi.repository"] = repo
        return calls, saved

    def _restore(self, saved):
        for name, module in saved.items():
            if module is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = module

    def test_topbar_requests_screen_width_and_token_height(self):
        calls, saved = self._install_fakes()
        try:
            from ming_shell.panel import TopBar
            tok = tokens.Tokens("/tmp", "/tmp/t.css",
                                {"--ming-size-topbar": "32px"}, False)
            TopBar(None, tokens=tok)
            size_calls = [c for c in calls if c[0] == "set_size_request"]
            self.assertTrue(size_calls, "没有调用 set_size_request")
            self.assertEqual(size_calls[0][1], (1280, 32))
        finally:
            self._restore(saved)

    def test_topbar_height_follows_token(self):
        calls, saved = self._install_fakes()
        try:
            from ming_shell.panel import TopBar
            tok = tokens.Tokens("/tmp", "/tmp/t.css",
                                {"--ming-size-topbar": "40px"}, False)
            bar = TopBar(None, tokens=tok)
            self.assertEqual(bar.topbar_height(), 40)
            size_calls = [c for c in calls if c[0] == "set_size_request"]
            self.assertEqual(size_calls[0][1], (1280, 40))
        finally:
            self._restore(saved)

    def test_topbar_sets_undecorated_and_registers_close_guard(self):
        calls, saved = self._install_fakes()
        try:
            from ming_shell.panel import TopBar
            tok = tokens.Tokens("/tmp", "/tmp/t.css",
                                {"--ming-size-topbar": "32px"}, False)
            TopBar(None, tokens=tok)
            self.assertIn(("set_decorated", (False,)), calls)
            # 常驻表面必须拦住 close-request（否则一次误触就退出整个外壳）
            self.assertIn(("connect", "close-request"), calls)
        finally:
            self._restore(saved)

    def test_clock_starts_and_ticks(self):
        calls, saved = self._install_fakes()
        try:
            from ming_shell.panel import TopBar
            tok = tokens.Tokens("/tmp", "/tmp/t.css",
                                {"--ming-size-topbar": "32px"}, False)
            bar = TopBar(None, tokens=tok)
            bar.start_clock()
            self.assertIsNotNone(bar.clock_text())
            self.assertIsNotNone(bar._clock_timer)
            timeout_calls = [c for c in calls if c[0] == "timeout_add"]
            self.assertTrue(timeout_calls)
            self.assertEqual(timeout_calls[0][1][0], 1000)   # 1Hz
        finally:
            self._restore(saved)
