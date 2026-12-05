"""token 产物陈旧检测 —— 主题/关怀模式能否生效的前提。

缺陷原形（2026-10-28 PM 实测）：`generate_if_missing()` 只要见到
`tokens.css` 和 `tokens-gtk414.css` 同时存在就 `return True`，于是
**首次生成之后主题切换永久失效** —— 用户改「深色模式」什么都不发生，
而调用方拿到的是 `(True, "tokens already present")`。

为什么这一条比一般单测重要：`ming-tokens-gen` 把 dark / care / accent
**烘焙进** CSS 的 `:root`（不是运行时切 `.ming-theme-dark` 类 —— 外壳从未
用过那些类）。所以"要不要重新生成"直接决定主题能否切换。
"""
import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ming_shell import tokens as tok  # noqa: E402


class TokensStaleTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="ming-tok-")
        self.settings = os.path.join(self.dir, "settings.json")
        self.out = os.path.join(self.dir, "out")
        os.makedirs(self.out)

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def _write(self, path, text="x"):
        with open(path, "w") as fh:
            fh.write(text)

    def _artefacts(self, mtime=1000.0):
        for name in (tok.TOKENS_CSS, tok.TOKENS_GTK414_CSS, tok.TOKENS_JSON):
            p = os.path.join(self.out, name)
            self._write(p)
            os.utime(p, (mtime, mtime))

    def test_missing_artefact_is_stale(self):
        """产物缺一个就必须重新生成。"""
        self._artefacts()
        os.unlink(os.path.join(self.out, tok.TOKENS_GTK414_CSS))
        self.assertTrue(tok.tokens_are_stale(self.out, self.settings))

    def test_no_settings_file_is_not_stale(self):
        """没有 settings.json ⇒ 一切走契约默认值，产物不会因它陈旧。"""
        self._artefacts(1000.0)
        self.assertFalse(tok.tokens_are_stale(self.out, self.settings))

    def test_settings_newer_is_stale(self):
        """★ 核心：settings 比产物新 ⇒ 必须重新生成（否则改主题不生效）。"""
        self._artefacts(1000.0)
        self._write(self.settings)
        os.utime(self.settings, (2000.0, 2000.0))
        self.assertTrue(tok.tokens_are_stale(self.out, self.settings))

    def test_settings_older_is_not_stale(self):
        """settings 比产物旧 ⇒ 产物已经反映了它，不要白跑一次生成。"""
        self._artefacts(2000.0)
        self._write(self.settings)
        os.utime(self.settings, (1000.0, 1000.0))
        self.assertFalse(tok.tokens_are_stale(self.out, self.settings))

    def test_equal_mtime_is_not_stale(self):
        """边界：mtime 相等不算陈旧（避免无限重生成）。"""
        self._artefacts(1000.0)
        self._write(self.settings)
        os.utime(self.settings, (1000.0, 1000.0))
        self.assertFalse(tok.tokens_are_stale(self.out, self.settings))

    def test_generate_skips_when_fresh(self):
        """产物齐全且不陈旧 ⇒ 直接返回 True 且**不调用**生成器。

        `generator` 是路径字符串（不是 callable）。传一个必失败路径：
        如果它真被调用了，`generate_if_missing` 会返回 False —— 于是
        "返回 True + detail 含 already present" 就证明它没被调用。
        """
        self._artefacts(2000.0)
        self._write(self.settings)
        os.utime(self.settings, (1000.0, 1000.0))
        ok, detail = tok.generate_if_missing(
            self.out, generator="/nonexistent/should-not-run")
        self.assertTrue(ok)
        self.assertIn("already present", detail)

    def test_css_is_stale_when_settings_touched(self):
        """★ 端到端：改完 settings 再启动 ⇒ `generate_if_missing` 真的去调生成器。

        用 `XDG_CONFIG_HOME` 指到临时目录 —— 因为 `generate_if_missing()` 内部
        走的是**默认** settings 路径（它没有 settings 参数），只有这样才能让
        陈旧判断看到我们写的那份 settings.json。
        """
        self._artefacts(1000.0)
        cfg = os.path.join(self.dir, "cfg")
        os.makedirs(os.path.join(cfg, "ming"))
        sp = os.path.join(cfg, "ming", "settings.json")
        self._write(sp)
        os.utime(sp, (2000.0, 2000.0))
        old = os.environ.get("XDG_CONFIG_HOME")
        os.environ["XDG_CONFIG_HOME"] = cfg
        try:
            # 一个必失败的生成器路径：如果它真被调用，返回 False。
            ok, detail = tok.generate_if_missing(
                self.out, generator="/nonexistent/ming-tokens-gen")
            self.assertFalse(ok, "陈旧时必须去调生成器，不能报 already present")
            self.assertIn("failed", detail.lower())
        finally:
            if old is None:
                os.environ.pop("XDG_CONFIG_HOME", None)
            else:
                os.environ["XDG_CONFIG_HOME"] = old

    def test_settings_path_respects_xdg_config_home(self):
        old = os.environ.get("XDG_CONFIG_HOME")
        os.environ["XDG_CONFIG_HOME"] = "/tmp/xdg-test"
        try:
            self.assertEqual(tok.settings_path(), "/tmp/xdg-test/ming/settings.json")
        finally:
            if old is None:
                os.environ.pop("XDG_CONFIG_HOME", None)
            else:
                os.environ["XDG_CONFIG_HOME"] = old


if __name__ == "__main__":
    unittest.main()
