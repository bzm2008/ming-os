#!/usr/bin/env python3
"""主题热切换的纯逻辑测试 —— 不依赖真 GTK。

为什么用假模块：这些逻辑（防抖、provider 生命周期、失败保留旧样式）在
Mac 上没有 GTK4，但**错的代价很高**：
  · 防抖判错 → 改一次设置刷新 N 次（每次 ~30ms 生成 + 全量重绘）
  · provider 不摘 → 切 10 次主题挂 10 个 provider，样式互相覆盖
  · 失败不保留旧样式 → 换个主题失败导致整个界面没样式

所以它们必须是**能在 Mac 上断言**的纯逻辑。
"""

import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from ming_shell import tokens as tok  # noqa: E402


# ── 假 GTK：只提供 tokens.py 用到的三个入口 ────────────────────────
class FakeProvider(object):
    def __init__(self):
        self.loaded = None

    def load_from_path(self, path):
        self.loaded = path


class FakeStyleContext(object):
    def __init__(self):
        self.added = []
        self.removed = []

    def add_provider_for_display(self, display, provider, priority):
        self.added.append(provider)

    def remove_provider_for_display(self, display, provider):
        if provider not in self.added:
            raise ValueError("provider 未 attach，不能 remove")
        self.added.remove(provider)
        self.removed.append(provider)


class FakeGtk(object):
    def __init__(self):
        self.CssProvider = FakeProvider
        self.StyleContext = FakeStyleContext()
        self.STYLE_PROVIDER_PRIORITY_APPLICATION = 600
        self._major = 4
        self._minor = 4

    def get_major_version(self):
        return self._major

    def get_minor_version(self):
        return self._minor


class FakeDisplay(object):
    pass


class _FakeDisplayNs(object):
    """`install()` 调的是 `gdk_module.Display.get_default()` ——
    所以 `Display` 必须是一个**带静态方法的对象**，不是方法。"""

    def __init__(self):
        self._display = FakeDisplay()

    def get_default(self):
        return self._display


class FakeGdk(object):
    def __init__(self):
        self.Display = _FakeDisplayNs()


def fake_gtk():
    """每次返回一套独立的假 GTK + Gdk（互不干扰）。"""
    gtk = FakeGtk()
    return gtk, FakeGdk()


# ── DebounceGate ────────────────────────────────────────────────────
class DebounceGateTests(unittest.TestCase):
    def test_first_change_arms(self):
        g = tok.DebounceGate(300)
        self.assertTrue(g.note_change(1000))
        self.assertTrue(g.armed())

    def test_second_change_does_not_rearm(self):
        """连续变更只排**一次**定时器 —— 否则改一次设置会排 N 个。"""
        g = tok.DebounceGate(300)
        g.note_change(1000)
        self.assertFalse(g.note_change(1050))
        self.assertFalse(g.note_change(1100))

    def test_fire_too_early_returns_false(self):
        g = tok.DebounceGate(300)
        g.note_change(1000)          # due = 1300
        self.assertFalse(g.fire(1200))
        self.assertTrue(g.armed(), "打空之后仍应待命")

    def test_fire_after_due_returns_true(self):
        g = tok.DebounceGate(300)
        g.note_change(1000)
        self.assertTrue(g.fire(1300))
        self.assertFalse(g.armed(), "放行之后必须解除待命")

    def test_later_change_extends_due(self):
        """1000 变更 → due 1300；1050 又变 → due 1350；1300 这一枪必须打空。"""
        g = tok.DebounceGate(300)
        g.note_change(1000)
        g.note_change(1050)
        self.assertFalse(g.fire(1300))
        self.assertTrue(g.fire(1350))

    def test_fire_when_not_armed_is_noop(self):
        g = tok.DebounceGate(300)
        self.assertFalse(g.fire(9999))
        self.assertFalse(g.armed())

    def test_fire_twice_only_first_wins(self):
        g = tok.DebounceGate(300)
        g.note_change(1000)
        self.assertTrue(g.fire(1400))
        self.assertFalse(g.fire(1500))


# ── SwapLedger ──────────────────────────────────────────────────────
class SwapLedgerTests(unittest.TestCase):
    def test_net_after_attach(self):
        led = tok.SwapLedger()
        led.on_attach()
        self.assertEqual(led.net(), 1)

    def test_net_after_attach_detach(self):
        led = tok.SwapLedger()
        led.on_attach()
        led.on_detach(True)
        self.assertEqual(led.net(), 0)

    def test_five_swaps_net_is_one(self):
        """★ 核心不变量：连续切 5 次，净挂着的 provider 必须是 1，不是 5。"""
        led = tok.SwapLedger()
        for _ in range(5):
            led.on_attach()
            led.on_detach(True)
        led.on_attach()               # 最后一次 attach 还在挂着
        self.assertEqual(led.net(), 1)

    def test_failed_detach_counts_as_failure(self):
        led = tok.SwapLedger()
        led.on_attach()
        led.on_detach(False)
        self.assertEqual(led.failures, 1)
        self.assertEqual(led.net(), 1, "摘失败 ⇒ 仍净挂 1（没摘掉）")

    def test_as_dict_shape(self):
        led = tok.SwapLedger()
        led.on_attach()
        d = led.as_dict()
        self.assertEqual(set(d), {"attached", "detached", "failures", "net"})


# ── detach / install / refresh 生命周期 ─────────────────────────────
class ProviderLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp, True))
        # 造一份最小产物树
        for name in (tok.TOKENS_CSS, tok.TOKENS_GTK414_CSS, tok.TOKENS_JSON):
            with open(os.path.join(self.tmp, name), "w") as fp:
                fp.write("{}" if name.endswith(".json") else "window{}")
        tok.LEDGER.attached = 0
        tok.LEDGER.detached = 0
        tok.LEDGER.failures = 0
        tok._ATTACHED["provider"] = None
        tok._ATTACHED["tokens"] = None

    def _install(self, gtk, gdk):
        return tok.install(gtk, gdk, directory=self.tmp, generate=False)

    def test_detach_with_nothing_attached_returns_false(self):
        gtk, gdk = fake_gtk()
        self.assertFalse(tok.detach(gtk, gdk))
        self.assertEqual(tok.LEDGER.failures, 0, "没挂着不算失败")

    def test_install_records_provider(self):
        gtk, gdk = fake_gtk()
        t, detail = self._install(gtk, gdk)
        self.assertIsNotNone(t, detail)
        self.assertIsNotNone(tok.attached_provider())
        self.assertIs(tok.attached_tokens(), t)
        self.assertEqual(tok.LEDGER.net(), 1)

    def test_two_installs_net_is_one(self):
        """★ 核心：调两次 install（模拟热切换一次），净增量必须是 1。"""
        gtk, gdk = fake_gtk()
        self._install(gtk, gdk)
        self._install(gtk, gdk)
        self.assertEqual(tok.LEDGER.net(), 1,
                         "旧的没摘 ⇒ provider 会越切越厚")

    def test_five_refreshes_net_is_one(self):
        """★ 核心：连续热切换 5 次，display 上只该挂 1 个 provider。"""
        gtk, gdk = fake_gtk()
        for _ in range(5):
            tok.refresh(gtk, gdk, directory=self.tmp)
        self.assertEqual(len(gtk.StyleContext.added), 1,
                         "display 上挂了 %d 个 provider" % len(gtk.StyleContext.added))
        self.assertEqual(tok.LEDGER.net(), 1)

    def test_refresh_removes_previous(self):
        gtk, gdk = fake_gtk()
        tok.refresh(gtk, gdk, directory=self.tmp)
        first = tok.attached_provider()
        tok.refresh(gtk, gdk, directory=self.tmp)
        self.assertIn(first, gtk.StyleContext.removed, "旧 provider 必须被摘掉")
        self.assertIsNot(tok.attached_provider(), first)

    def test_failure_keeps_old_provider(self):
        """★ 失败保留旧样式：产物缺失时 refresh 返回 None，但旧 provider 还在。"""
        gtk, gdk = fake_gtk()
        t, _ = self._install(gtk, gdk)
        self.assertIsNotNone(t)
        old = tok.attached_provider()

        # 把产物删掉，模拟"生成失败 / CSS 没了"
        for name in (tok.TOKENS_CSS, tok.TOKENS_GTK414_CSS):
            try:
                os.unlink(os.path.join(self.tmp, name))
            except OSError:
                pass
        t2, detail = tok.refresh(gtk, gdk, directory=self.tmp)
        self.assertIsNone(t2, "产物缺失时 refresh 必须返回 None")
        self.assertIn("missing", detail.lower())
        self.assertIn(old, gtk.StyleContext.added,
                      "换主题失败不该让界面失去样式")
        self.assertEqual(tok.LEDGER.net(), 1)

    def test_install_twice_with_fake_remove_error_keeps_reference(self):
        """remove 失败时不能把引用清空 —— 否则下次 attach 会重复挂。"""
        gtk, gdk = fake_gtk()

        def boom(_display, _provider):
            raise RuntimeError("假的 remove 失败")

        gtk.StyleContext.remove_provider_for_display = boom
        self._install(gtk, gdk)
        prev = tok.attached_provider()
        self.assertFalse(tok.detach(gtk, gdk))
        self.assertIs(tok.attached_provider(), prev,
                      "摘失败时必须保留引用")
        self.assertEqual(tok.LEDGER.failures, 1)


# ── settings_path 与 DebounceGate 的联动（防"监视错路径"）──────────
class SettingsPathTests(unittest.TestCase):
    def test_respects_xdg_config_home(self):
        old = os.environ.get("XDG_CONFIG_HOME")
        os.environ["XDG_CONFIG_HOME"] = "/tmp/xdg-probe"
        try:
            self.assertEqual(tok.settings_path(), "/tmp/xdg-probe/ming/settings.json")
        finally:
            if old is None:
                os.environ.pop("XDG_CONFIG_HOME", None)
            else:
                os.environ["XDG_CONFIG_HOME"] = old

    def test_watch_dir_matches_settings_dir(self):
        """app_gtk 监视的是 settings_path 的 **dirname** —— 两者必须一致。"""
        d = os.path.dirname(tok.settings_path())
        self.assertTrue(d.endswith(os.path.join("ming", "")[:0] + "ming") or d.endswith("ming"))


if __name__ == "__main__":
    unittest.main()
