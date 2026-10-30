"""tokens 的**失败路径**：权限错误不许静默，load_css 四级退化要留诊断。

## 两个缺陷（2026-10-30 对抗性审计 d2/d3 指出，PM 已核实）

### ① `tokens_are_stale` 吞掉所有 `OSError`

原代码：
```python
try:
    settings_mtime = os.path.getmtime(settings)
except OSError:
    settings_mtime = 0.0          # ← PermissionError 也被当成"没有 settings"
```
后果：`settings.json` **存在但读不了**（EPERM）⇒ 判定"不陈旧" ⇒
**主题永远不更新，而且没有任何日志。** 这正是本项目反复出现的那个病（静默失败）。

修法：**只有 `FileNotFoundError`** 才等于"没有 settings"；其余 `OSError`
记日志 + 保守判定为陈旧（宁可多生成一次，也不要静默永不更新）。

### ② `load_css` 失败路径没有诊断

原有四级退化每级 `except: pass`，全失败只有一句笼统的
"所有 load 形式都失败：<最后一个异常>"。如果 GTK 换了 API 导致四级全挂，
**日志里看不出是哪四级、各自为什么失败。**

修法：每级失败记 `(方法名, 异常类型)`，全失败时 detail 带完整尝试记录。
**不改变成功/失败语义**，只改进诊断。
"""
import io
import os
import shutil
import sys
import tempfile
import unittest
from contextlib import redirect_stderr

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ming_shell import tokens as tok  # noqa: E402


class _FakeProvider(object):
    """按配置逐级抛异常，模拟"GTK 换了 API 导致四级全挂"。"""

    def __init__(self, behaviour):
        # behaviour: [(方法名, 异常或 None), ...] —— None 表示这一级成功
        self.behaviour = list(behaviour)
        self.calls = []

    def load_from_string(self, *a):
        return self._step("load_from_string", a)

    def load_from_data(self, *a):
        # 三种调用形式共用这个入口：按参数个数区分
        name = "load_from_data"
        if len(a) >= 2:
            name = "load_from_data(data,-1)"
        elif isinstance(a[0], str):
            name = "load_from_data(data)"
        else:
            name = "load_from_data(list[byte])"
        self.calls.append(name)
        exc = self._exc_for(name)
        if exc is not None:
            raise exc
        return None

    def _step(self, name, args):
        self.calls.append(name)
        exc = self._exc_for(name)
        if exc is not None:
            raise exc
        return None

    def _exc_for(self, name):
        for n, e in self.behaviour:
            if n == name:
                return e
        return Exception("unexpected call: %s" % (name,))


class StalePermissionTests(unittest.TestCase):
    """缺陷 ①：读 settings 失败不许被当成"没有 settings"。"""

    def setUp(self):
        self.out = tempfile.mkdtemp()
        self.cfg = tempfile.mkdtemp()
        self.settings = os.path.join(self.cfg, "settings.json")
        # 产物齐全且比 settings 新 —— 若判据失效，默认会判"不陈旧"
        for name in (tok.TOKENS_CSS, tok.TOKENS_GTK414_CSS, tok.TOKENS_JSON):
            p = os.path.join(self.out, name)
            with io.open(p, "w", encoding="utf-8") as fh:
                fh.write("x")
            os.utime(p, (2000.0, 2000.0))
        with io.open(self.settings, "w", encoding="utf-8") as fh:
            fh.write("{}")
        os.utime(self.settings, (1000.0, 1000.0))

    def tearDown(self):
        shutil.rmtree(self.out, ignore_errors=True)
        shutil.rmtree(self.cfg, ignore_errors=True)

    def _with_getmtime_raising(self, exc):
        """把 os.path.getmtime 换成对 settings 抛 exc、其余转发的版本。"""
        real = os.path.getmtime

        def fake(path, *a, **kw):
            if os.path.abspath(path) == os.path.abspath(self.settings):
                raise exc
            return real(path, *a, **kw)

        os.path.getmtime = fake
        try:
            return tok.tokens_are_stale(self.out, self.settings)
        finally:
            os.path.getmtime = real

    def test_permission_error_is_stale_and_logs(self):
        """★ 核心：EPERM ⇒ 返回 True，且**必须有日志**。

        这是修掉"静默失败"的直接断言 —— 只返回 True 不够，
        用户/排障者必须能从 stderr 知道发生了什么。
        """
        buf = io.StringIO()
        with redirect_stderr(buf):
            stale = self._with_getmtime_raising(PermissionError(13, "Permission denied"))
        self.assertTrue(stale, "读 settings 失败必须保守判定为陈旧")
        err = buf.getvalue()
        self.assertIn("PermissionError", err, "日志必须说明异常类型")
        self.assertIn("tokens_are_stale", err, "日志必须能定位到函数")

    def test_io_error_is_stale(self):
        """EIO 同理 —— 不许被当成"没有 settings"。"""
        buf = io.StringIO()
        with redirect_stderr(buf):
            stale = self._with_getmtime_raising(OSError(5, "Input/output error"))
        self.assertTrue(stale)
        self.assertIn("OSError", buf.getvalue())

    def test_missing_settings_is_not_stale(self):
        """反向对照：**真的不存在** ⇒ 不陈旧（走契约默认值）。

        没有这条，把实现改成"永远返回 True"也能让上面两条变绿。
        """
        os.unlink(self.settings)
        buf = io.StringIO()
        with redirect_stderr(buf):
            stale = tok.tokens_are_stale(self.out, self.settings)
        self.assertFalse(stale, "settings 真的不存在时不该判陈旧")
        self.assertNotIn("读 settings 失败", buf.getvalue(),
                         "文件不存在不是错误，不该打错误日志")

    def test_permission_error_declared_before_filenotfound_in_source(self):
        """🔒 源码级护栏：`except FileNotFoundError` 必须排在 `except OSError` **前面**。

        反过来（先捕 OSError）会把 FileNotFoundError 一起吞掉，
        于是"没 settings"和"读不了 settings"又混在一起 —— 缺陷原形复现。
        """
        import inspect
        src = inspect.getsource(tok.tokens_are_stale)
        i_fnf = src.find("except FileNotFoundError")
        i_oserr = src.find("except OSError")
        self.assertGreater(i_fnf, 0, "必须单独捕 FileNotFoundError")
        self.assertGreater(i_oserr, 0, "必须单独捕 OSError")
        self.assertLess(i_fnf, i_oserr,
                        "FileNotFoundError 必须在 OSError 之前（否则被吞掉）")


class LoadCssDiagnosticsTests(unittest.TestCase):
    """缺陷 ②：四级全失败时 detail 必须能看出**每一级**为什么失败。"""

    def test_all_four_fail_names_every_attempt(self):
        p = _FakeProvider([
            ("load_from_string", AttributeError("no attr")),
            ("load_from_data(data,-1)", TypeError("takes 2 args")),
            ("load_from_data(data)", TypeError("takes 1 arg")),
            ("load_from_data(list[byte])", TypeError("not a str")),
        ])
        buf = io.StringIO()
        with redirect_stderr(buf):
            ok, detail = tok.load_css(p, "window { color: red; }")
        self.assertFalse(ok)
        # 四级都必须点名
        for name in ("load_from_string", "load_from_data(data,-1)",
                     "load_from_data(data)", "load_from_data(list[byte])"):
            self.assertIn(name, detail, "detail 必须点名 %s" % (name,))
        # 异常类型也要带上
        for exc_name in ("AttributeError", "TypeError"):
            self.assertIn(exc_name, detail)
        # 必须有日志（不许静默）
        self.assertIn("load_css", buf.getvalue())

    def test_success_path_unchanged(self):
        """成功路径语义不变（这一条防"改诊断把功能改坏"）。"""
        p = _FakeProvider([("load_from_string", None)])
        ok, detail = tok.load_css(p, "window { color: red; }")
        self.assertTrue(ok)
        self.assertEqual(detail, "load_from_string")

    def test_falls_through_to_second_level(self):
        """第一级 AttributeError → 第二级成功，仍返回 True。"""
        p = _FakeProvider([
            ("load_from_string", AttributeError("no attr")),
            ("load_from_data(data,-1)", None),
        ])
        ok, detail = tok.load_css(p, "a{color:red}")
        self.assertTrue(ok)
        self.assertEqual(detail, "load_from_data(data, -1)")

    def test_empty_css_still_rejected(self):
        """空 CSS 仍然直接拒（缺陷原形：空串会装个空样式表并返回 True）。"""
        p = _FakeProvider([])
        for bad in ("", "   ", "\n\t ", None):
            ok, detail = tok.load_css(p, bad)
            self.assertFalse(ok, "空 CSS 必须拒：%r" % (bad,))
            self.assertIn("CSS 为空", detail)


if __name__ == "__main__":
    unittest.main()
