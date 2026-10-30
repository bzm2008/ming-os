"""尺寸令牌热切换 —— 纯逻辑 + provider 生命周期。

## 这个文件防的是什么

`5cdda88` 做了主题热切换，但只断言了"颜色变了"。
颜色走 CSS 变量，全局 provider 一换就生效 —— **看起来热切换成功了**。

而**尺寸令牌是字面数字烘焙进组件自己的样式表**的：
`font-size-caption` / `size-topbar` / `radius-*` / `padding` 全由
`build_stylesheet(tokens)` 在**构造时**注入一次，之后再也不重算。

结果：**关怀模式把字号 14px→18px，界面纹丝不动。**
用户以为功能坏了 —— 和"C 角"批评的"界面对用户撒谎"是同一类问题。

## 两个被测点

1. `size_tokens_changed()` —— 哪些尺寸变了要重排（纯逻辑，Mac 可测）
2. `attach_window_css()` —— 每个组件的 provider 换新时**先摘旧的**
   （`add_provider_for_display` 是叠加的，不摘就泄漏 + 样式互相覆盖）
"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ming_shell import tokens as tok  # noqa: E402


class FakeTokens(object):
    """只实现 `get_size`，够 `size_tokens_changed` 用。

    真实的 Tokens 不可变、构造要读盘；这里只要"能返回不同的值"即可
    —— 被测函数只吃 `get_size`，不该依赖别的。
    """

    def __init__(self, sizes):
        self._sizes = sizes

    def get_size(self, name, fallback=None):
        if name in self._sizes:
            return self._sizes[name]
        return fallback if fallback is not None else 0


def _tokens(**overrides):
    """造一份"默认 14px 字号 + 32px 顶栏"的令牌，按需覆盖。"""
    base = {}
    for name in tok.LAYOUT_TOKENS:
        base[name] = 8
    base["size-topbar"] = 32
    base["font-size-body"] = 14
    base["font-size-caption"] = 13
    base.update(overrides)
    return FakeTokens(base)



class FakeProvider(object):
    """只要能被 `load_css()` 装载成功即可 —— 它按四级退化试
    `load_from_string` / `load_from_data(2参)` / `load_from_data(1参)`。

    真实的 `Gtk.CssProvider` 是 C 对象，测试环境未必有 GTK；
    被测的是**生命周期**（谁上谁下），不是 GTK 真的解析了这段 CSS。
    """

    def __init__(self):
        self.css = None

    def load_from_string(self, text):
        self.css = text


class SizeTokenDiffTests(unittest.TestCase):
    """`size_tokens_changed()` —— 决定"要不要重排"的唯一判据。"""

    def test_identical_tokens_report_no_change(self):
        """一模一样的令牌 ⇒ 不用重排（否则每次热切换都白重建一次）。"""
        self.assertEqual(tok.size_tokens_changed(_tokens(), _tokens()), {})
        self.assertFalse(tok.needs_relayout(_tokens(), _tokens()))

    def test_font_size_change_is_detected(self):
        """★ 核心：关怀模式把正文字号 14→18 ⇒ 必须判定为"要重排"。

        这条如果坏了，就是本文件开头说的那个 bug：
        用户开关怀模式，字没变大。
        """
        old, new = _tokens(), _tokens(**{"font-size-body": 18})
        changed = tok.size_tokens_changed(old, new)
        self.assertIn("font-size-body", changed)
        self.assertEqual(changed["font-size-body"], (14, 18))
        self.assertTrue(tok.needs_relayout(old, new))

    def test_topbar_height_change_is_detected(self):
        """`size-topbar` 32→40 ⇒ 窗口高度必须重算（否则内容被裁）。"""
        old, new = _tokens(), _tokens(**{"size-topbar": 40})
        self.assertIn("size-topbar", tok.size_tokens_changed(old, new))

    def test_radius_and_padding_changes_are_detected(self):
        """圆角 / 间距 / 边框宽度变了同样要重排 —— 它们都是烘焙进 CSS 的。"""
        for name, new_value in (("radius-sm", 12), ("space-3", 16),
                                ("border-width", 2), ("icon-size", 32)):
            if name not in tok.LAYOUT_TOKENS:
                continue
            with self.subTest(token=name):
                old, new = _tokens(), _tokens(**{name: new_value})
                self.assertIn(name, tok.size_tokens_changed(old, new))

    def test_none_tokens_report_no_change(self):
        """任一为 None（令牌不可用/降级）⇒ 没有基准可比，保守返回"不重排"。

        理由：这时组件本来就在用 GTK 默认样式，硬重排只会白跑一次。
        """
        self.assertEqual(tok.size_tokens_changed(None, _tokens()), {})
        self.assertEqual(tok.size_tokens_changed(_tokens(), None), {})
        self.assertFalse(tok.needs_relayout(None, None))

    def test_broken_get_size_does_not_raise(self):
        """某个令牌读崩了不能把整个热切换拖死 —— 跳过它，继续比其它的。"""

        class Exploding(object):
            def get_size(self, name, fallback=None):
                raise RuntimeError("boom: %s" % name)

        # 全崩 ⇒ 空 dict（不是异常）
        self.assertEqual(tok.size_tokens_changed(Exploding(), _tokens()), {})

    def test_layout_token_list_covers_care_mode_semantics(self):
        """关怀模式四条语义（字大/高对比/无动画/粗边框）里，
        **尺寸相关的三条**必须在 LAYOUT_TOKENS 里。

        高对比是颜色（走变量，不用重排）；字大/粗边框/间距是尺寸，必须重排。
        """
        for name in ("font-size-body", "font-size-caption",
                     "border-width", "space-3"):
            self.assertIn(name, tok.LAYOUT_TOKENS,
                          "%s 不在 LAYOUT_TOKENS —— 关怀模式改了它不会重排" % name)


class WindowProviderLifecycleTests(unittest.TestCase):
    """`attach_window_css()` / `detach_window_css()` —— 每个组件一份 provider。

    `add_provider_for_display()` 是**叠加**的。组件构造时挂一次、
    热切换时再挂一次，就变成两份规则同时生效、样式互相覆盖、越来越慢。
    """

    def setUp(self):
        # 每个用例从干净的账本开始（模块级状态会跨用例残留）。
        tok._WINDOW_PROVIDERS.clear()
        tok._WINDOW_LEDGER = tok.SwapLedger()

    def _fake_gtk(self, provider_cls=None):
        class FakeStyleContext(object):
            calls = []

            @staticmethod
            def add_provider_for_display(display, provider, priority):
                FakeStyleContext.calls.append(("add", provider))

            @staticmethod
            def remove_provider_for_display(display, provider):
                FakeStyleContext.calls.append(("remove", provider))

        class FakeGdk(object):
            class Display(object):
                @staticmethod
                def get_default():
                    return object()

        class FakeGtk(object):
            StyleContext = FakeStyleContext
            #: 真实 GTK 有这个常量；`attach_window_css` 在 priority=None 时会读它。
            #: 假对象少了它，被测函数会抛 AttributeError —— 那是**测试的**缺陷。
            STYLE_PROVIDER_PRIORITY_APPLICATION = 600

        return FakeGtk, FakeGdk

    def test_attach_with_empty_css_fails_and_reports(self):
        """空 CSS ⇒ 返回 False + detail，**不许静默成功**。

        这是 `load_css` 空串检查的延续：`build_stylesheet(None)` 返回 ""，
        旧代码照样返回 True —— 又一个"返回成功但什么都没做"。
        """
        gtk, gdk = self._fake_gtk()
        ok, detail = tok.attach_window_css("t", gtk, gdk, FakeProvider(), "")
        self.assertFalse(ok)
        self.assertIn("空", detail)
        self.assertEqual(tok.window_ledger().net(), 0)

    def test_first_attach_increments_net_by_one(self):
        gtk, gdk = self._fake_gtk()
        ok, _ = tok.attach_window_css("t", gtk, gdk, FakeProvider(), "x{color:red}")
        self.assertTrue(ok)
        self.assertEqual(tok.window_ledger().net(), 1)

    def test_five_reattaches_net_stays_one(self):
        """★ 核心：连续换 5 次，净挂着必须还是 1（不是 5）。

        泄漏的后果不只是慢 —— 5 份规则同时生效，样式会互相覆盖，
        最终外观取决于 GTK 的插入顺序，不可预测。
        """
        gtk, gdk = self._fake_gtk()
        for i in range(5):
            ok, _ = tok.attach_window_css(
                "t", gtk, gdk, FakeProvider(), "x{color:red}/*%d*/" % i)
            self.assertTrue(ok, "第 %d 次 attach 失败" % i)
        self.assertEqual(tok.window_ledger().net(), 1)
        self.assertEqual(tok.window_ledger().attached, 5)
        self.assertEqual(tok.window_ledger().detached, 4)

    def test_each_component_has_its_own_slot(self):
        """顶栏和 dock 是两个独立槽位 —— 换顶栏不能把 dock 的摘掉。"""
        gtk, gdk = self._fake_gtk()
        tok.attach_window_css("topbar", gtk, gdk, FakeProvider(), "a{}")
        tok.attach_window_css("dock", gtk, gdk, FakeProvider(), "b{}")
        self.assertIsNotNone(tok.window_provider("topbar"))
        self.assertIsNotNone(tok.window_provider("dock"))
        self.assertEqual(tok.window_ledger().net(), 2)
        # 只换顶栏
        tok.attach_window_css("topbar", gtk, gdk, FakeProvider(), "c{}")
        self.assertEqual(tok.window_ledger().net(), 2)

    def test_attach_failure_keeps_old_provider(self):
        """★ 换样式失败时必须保留旧的 —— 不能因为一次失败让界面失去全部样式。

        靠 `attach_window_css` 的顺序保证：先 `load_css`，失败直接返回，
        此时旧 provider 还挂在 display 上。
        """
        gtk, gdk = self._fake_gtk()
        tok.attach_window_css("t", gtk, gdk, FakeProvider(), "a{}")
        prior = tok.window_provider("t")
        self.assertIsNotNone(prior)
        # 空 CSS 会失败
        ok, _ = tok.attach_window_css("t", gtk, gdk, FakeProvider(), "")
        self.assertFalse(ok)
        self.assertIs(tok.window_provider("t"), prior,
                      "失败时不该把旧 provider 丢掉")
        self.assertEqual(tok.window_ledger().net(), 1)

    def test_detach_removes_slot(self):
        gtk, gdk = self._fake_gtk()
        tok.attach_window_css("t", gtk, gdk, FakeProvider(), "a{}")
        self.assertTrue(tok.detach_window_css("t", gtk, gdk))
        self.assertIsNone(tok.window_provider("t"))
        self.assertEqual(tok.window_ledger().net(), 0)

    def test_detach_when_nothing_attached_is_false_not_error(self):
        """没挂过就摘 ⇒ False，不是异常（销毁路径可能重复调）。"""
        gtk, gdk = self._fake_gtk()
        self.assertFalse(tok.detach_window_css("never", gtk, gdk))

    def test_remove_failure_keeps_reference(self):
        """摘除失败 ⇒ 保留引用，否则下次会把同一对象摘两次。"""

        class BoomStyleContext(object):
            @staticmethod
            def add_provider_for_display(display, provider, priority):
                pass

            @staticmethod
            def remove_provider_for_display(display, provider):
                raise RuntimeError("cannot remove")

        class FakeGdk(object):
            class Display(object):
                @staticmethod
                def get_default():
                    return object()

        class FakeGtk(object):
            StyleContext = BoomStyleContext
            STYLE_PROVIDER_PRIORITY_APPLICATION = 600

        tok.attach_window_css("t", FakeGtk, FakeGdk, FakeProvider(), "a{}")
        prior = tok.window_provider("t")
        tok.attach_window_css("t", FakeGtk, FakeGdk, FakeProvider(), "b{}")
        # 新 provider 挂上了，但旧的那次 remove 失败被记了一笔
        self.assertEqual(tok.window_ledger().failures, 1)
        self.assertIsNot(tok.window_provider("t"), prior)

    def test_gtk44_no_remove_provider_still_works(self):
        """GTK 4.4 没有 remove_provider_for_display ⇒ 复用 provider，不累积。

        模拟 GTK 4.4 环境：StyleContext 没有 remove_provider_for_display 属性。
        热切换 5 次，每次都成功，净 provider 数保持为 1（不累积）。
        """
        providers = []

        class FakeGtk44StyleContext:
            # GTK 4.4: 没有 remove_provider_for_display 类方法
            @staticmethod
            def add_provider_for_display(display, provider, priority):
                providers.append(provider)

        class FakeGdk:
            class Display:
                @staticmethod
                def get_default():
                    return object()

        class FakeGtk:
            StyleContext = FakeGtk44StyleContext
            CssProvider = FakeProvider  # Use the module-level FakeProvider
            STYLE_PROVIDER_PRIORITY_APPLICATION = 1

        gtk = FakeGtk()
        gdk = FakeGdk()

        # 首次 attach：创建并挂上 provider
        ok, detail = tok.attach_window_css("dock", gtk, gdk,
                                           FakeProvider(),
                                           "body { color: blue; }")
        self.assertTrue(ok, "首次 attach 应该成功")
        self.assertEqual(len(providers), 1, "首次应该挂 1 个 provider")

        # 后续 4 次热切换：GTK 4.4 下应该复用已有 provider，不再 add
        for i in range(2, 6):
            ok, detail = tok.attach_window_css("dock", gtk, gdk,
                                               FakeProvider(),
                                               "body { color: red; }")
            self.assertTrue(ok, "第 %d 次热切换应该成功" % i)

        # GTK 4.4 下复用 provider，净增量仍为 1（不累积）
        self.assertEqual(len(providers), 1,
                        "GTK 4.4 下复用 provider，5 次热切换后仍只有 1 个")


if __name__ == "__main__":
    unittest.main()
