"""Native GTK catalog search and read-only publisher-details acceptance.

The standalone disposable lab sets MING_MARKET_GTK27=1. Ordinary host test
runs skip this test. The catalog and provider state are the checked-in product's
real records; only side-effect boundaries are guarded.
"""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
SCREEN_CASES = {("1366x768", "100"), ("1920x1080", "200")}
QUERIES = (
    ("UU", ("uuyc",)),
    ("远程", ("uuyc", "todesk", "sunlogin")),
    ("金山", ("wps",)),
    ("办公", ("wps", "workbuddy")),
    ("WPS", ("wps",)),
    ("WorkBuddy", ("workbuddy",)),
    ("腾讯AI办公助手", ("workbuddy",)),
    ("腾讯WorkBuddy", ("workbuddy",)),
    ("金山WPS", ("wps",)),
    ("微信", ("wechat",)),
    ("QQ", ("qq",)),
    ("腾讯会议", ("tencent-meeting",)),
    ("飞书", ("feishu",)),
    ("Lark", ("feishu",)),
    ("飞书Lark", ("feishu",)),
    ("钉钉", ("dingtalk",)),
    ("dingding", ("dingtalk",)),
    ("钉钉DingTalk", ("dingtalk",)),
    ("ToDesk远程", ("todesk",)),
    ("百度网盘", ("baidunetdisk",)),
    ("网盘", ("baidunetdisk", "quark", "alipan", "weiyun", "115life", "uc-drive")),
    ("夸克", ("quark", "quark-browser")),
    ("夸克浏览器", ("quark-browser",)),
    ("Quark Drive", ("quark",)),
    ("ＱＱ浏览器", ("qq-browser",)),
    ("360 安全浏览器", ("360-secure-browser",)),
    ("UC网盘", ("uc-drive",)),
    ("UC浏览器", ("uc-browser",)),
    ("腾讯微云", ("weiyun",)),
    ("115网盘", ("115life",)),
    ("移动彩云", ("china-mobile-cloud",)),
    ("１２３网盘", ("123-cloud",)),
    ("jsbg", ("wps",)),
    ("uuyuancheng", ("uuyc",)),
    ("腾讯文档", ("tencent-docs",)),
    ("网易云音乐", ("netease-cloud-music",)),
    ("Kimi", ("kimi",)),
    ("哔哩哔哩", ("bilibili",)),
    ("随手记", ("note-gen",)),
    ("InkNote", ("inknote",)),
    ("ziliaozhengli", ("noteboard",)),
    ("yuyinshuru", ("handy",)),
    ("zhuanxie", ("vibe",)),
)
CATEGORIES = (
    ("办公文档", "wps"),
    ("远程控制", "uuyc"),
    ("AI效率", "workbuddy"),
    ("网盘与下载", "baidunetdisk"),
    ("浏览器", "quark-browser"),
    ("影音娱乐", "netease-cloud-music"),
)
# Independent expected reviewed URI values. Validate the actual click handoff,
# including the path, while leaving browsers and external services untouched.
DETAILS = (
    ("uuyc", "UU", "https://uuyc.163.com/"),
    ("workbuddy", "WorkBuddy", "https://www.workbuddy.cn/"),
    ("wps", "WPS", "https://linux.wps.cn/"),
    ("tencent-docs", "腾讯文档", "https://docs.qq.com/"),
    ("netease-cloud-music", "网易云音乐", "https://music.163.com/"),
    ("quark", "夸克网盘", "https://pan.quark.cn/"),
    ("quark-browser", "夸克浏览器", "https://www.quark.cn/"),
    ("qq-browser", "QQ浏览器", "https://browser.qq.com/"),
    ("uc-browser", "UC浏览器", "https://www.uc.cn/zh-cn/browser/pc.html"),
    ("uc-drive", "UC网盘", "https://drive.uc.cn/"),
    ("weiyun", "腾讯微云", "https://www.weiyun.com/"),
    ("360-secure-browser", "360安全浏览器", "https://browser.360.cn/se/linux/"),
    ("115life", "115网盘", "https://115.com/115/T988755.html"),
    ("china-mobile-cloud", "移动彩云", "https://yun.139.com/w/"),
    ("123-cloud", "１２３网盘", "https://yun.123pan.cn/"),
    ("kimi", "Kimi", "https://www.kimi.com/"),
    ("wechat", "微信", "https://linux.weixin.qq.com/"),
    ("qq", "QQ", "https://im.qq.com/linuxqq/index.shtml"),
    ("tencent-meeting", "腾讯会议", "https://meeting.tencent.com/download/"),
    ("feishu", "飞书", "https://www.feishu.cn/download"),
    ("dingtalk", "钉钉", "https://www.dingtalk.com/download"),
)
# Independent expectations for the new publisher-page-only records.
DETAIL_DISPOSITIONS = {
    "quark": ("官方网页版", "打开网页版"),
    "quark-browser": ("仅提供官网", "访问官网"),
    "qq-browser": ("仅提供官网", "访问官网"),
    "uc-browser": ("仅提供官网", "访问官网"),
    "uc-drive": ("官方网页版", "打开网页版"),
    "weiyun": ("官方网页版", "打开网页版"),
    "360-secure-browser": ("厂商安装方式 · 待验证", "访问官网"),
    "115life": ("厂商 Linux 安装包 · 待验证", "前往官方下载页"),
    "china-mobile-cloud": ("官方网页版", "打开网页版"),
    "123-cloud": ("官方网页版", "打开网页版"),
}
HAN = re.compile(r"[\u3400-\u9fff]")


def walk(widget):
    yield widget
    child = widget.get_first_child()
    while child:
        yield from walk(child)
        child = child.get_next_sibling()


def sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def ink_contrast(image, box, *, search=False):
    """Sample actual whitespace separately from the Pango ink rectangle."""
    def luminance(rgb):
        channels = (v / 255 for v in rgb)
        linear = (v / 12.92 if v <= .04045 else ((v + .055) / 1.055) ** 2.4
                  for v in channels)
        return sum(k * v for k, v in zip((.2126, .7152, .0722), linear))

    x, y, w, h = box
    # A bold CJK label can have more solid ink pixels than any one shade
    # of a gradient. Use the median-luminance pixel in the line spacing
    # just outside the ink bounds. Gtk.Text is the full entry allocation,
    # so sample its trailing blank quarter, away from the short WPS query.
    if search:
        points = [(i, y + h // 2) for i in range(x + 3 * w // 4, x + w - 2)]
    else:
        points = [(i, j) for i in range(x, x + w) for j in (y - 2, y + h + 1)]
    candidates = [(point, image.getpixel(point)[:3]) for point in points]
    candidates.sort(key=lambda pair: luminance(pair[1]))
    surface_point, bg = candidates[len(candidates) // 2]
    crop = image.crop((x, y, x + w, y + h)).convert("RGB")
    colors = crop.getcolors(w * h)
    count = sum(n for n, rgb in colors if rgb == bg)
    background = luminance(bg) + .05
    # The strongest 1% of ink pixels avoid counting just one stray pixel
    # while still measuring antialiased strokes, including GTK opacity.
    target = max(1, (w * h - count + 99) // 100)
    samples = []
    for n, rgb in colors:
        value = luminance(rgb) + .05
        samples.append((max(value, background) / min(value, background), n, rgb))
    for ratio, n, rgb in sorted(samples, reverse=True):
        target -= n
        if target <= 0:
            return dict(screen_px=box, surface=bg, surface_px=surface_point,
                        stroke=rgb, ratio=round(ratio, 3))


def guarded(*_args, **_kwargs):
    raise AssertionError("network, helper or installation action is forbidden in this lab")


class StoreThemeLifecycle(unittest.TestCase):
    def test_dense_ink_on_gradient_and_faded_disabled_text(self):
        try:
            from PIL import Image
        except ImportError:
            self.skipTest("Pillow is part of the GTK lab")
        for bg, fg in ((20, 246), (246, 20), (0, 76)):
            frame = Image.new("RGB", (40, 20))
            for x in range(40):
                level = bg + x // 5
                frame.paste((level,) * 3, (x, 0, x + 1, 20))
            # Ink dominates the crop, never the independently sampled gutters.
            frame.paste((fg,) * 3, (2, 4, 36, 16))
            reading = ink_contrast(frame, [2, 4, 36, 12])
            self.assertEqual(reading["stroke"], (fg,) * 3)
            self.assertEqual(frame.getpixel(reading["surface_px"]), reading["surface"])
            self.assertEqual(reading["ratio"] >= 4.5, fg != 76)

    def test_realize_cycles_disconnect_manager_callbacks(self):
        spec = importlib.util.spec_from_file_location("store_theme", ROOT / "assets/ming-store.py")
        store = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(store)

        class Signals:
            def __init__(self):
                self.handlers = {}

            def connect(self, event, callback):
                if event in self.handlers:
                    raise AssertionError("duplicate subscription " + event)
                self.handlers[event] = callback
                return event

            def disconnect(self, event):
                del self.handlers[event]

        manager, window = Signals(), Signals()
        classes = {"ming-store"}
        window.add_css_class, window.remove_css_class = classes.add, classes.discard
        manager.get_dark = lambda: manager.dark
        manager.get_high_contrast = lambda: manager.contrast
        store._watch_store_theme(window, manager)
        for cycle in range(2):
            manager.dark, manager.contrast = bool(cycle), False
            window.handlers["realize"](window)
            self.assertEqual("store-dark" in classes, manager.dark)
            manager.dark = True
            manager.handlers["notify::dark"](manager, None)
            manager.contrast = True
            manager.handlers["notify::high-contrast"](manager, None)
            self.assertEqual(classes, {"ming-store", "store-dark", "store-contrast"})
            manager.dark = False
            manager.handlers["notify::dark"](manager, None)
            self.assertEqual(classes, {"ming-store", "store-contrast"})
            manager.contrast = False
            manager.handlers["notify::high-contrast"](manager, None)
            self.assertEqual(classes, {"ming-store"})
            window.handlers["unrealize"](window)
            self.assertEqual(set(window.handlers), {"realize"})
            self.assertFalse(manager.handlers)


@unittest.skipUnless(os.environ.get("MING_MARKET_GTK27") == "1",
                     "run only through the isolated Debian GTK lab")
class MarketGTK(unittest.TestCase):
    def setUp(self):
        self.assertTrue(Path("/.dockerenv").is_file())
        self.assertNotEqual(os.getuid(), 0)
        self.assertRegex(os.environ.get("DISPLAY", ""), r"^:\d+$")
        self.assertFalse(os.environ.get("WAYLAND_DISPLAY"))
        case = os.environ["MING_MARKET_SCREEN"], os.environ["MING_MARKET_TEXT"]
        self.assertIn(case, SCREEN_CASES)
        self.screen = tuple(map(int, case[0].split("x")))
        self.out = Path(os.environ["MING_MARKET_OUTPUT"])
        self.assertTrue(self.out.is_dir())

        spec = importlib.util.spec_from_file_location("market_gtk27", ROOT / "assets/ming-store.py")
        self.store = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.store)
        self.assertTrue(self.store.gtk_dependency_status()["ok"])
        from gi.repository import Adw, Gdk, Gio, GLib, Gtk, Pango
        self.Adw, self.Gdk, self.Gio, self.GLib, self.Gtk, self.Pango = Adw, Gdk, Gio, GLib, Gtk, Pango
        Adw.init()
        self.assertTrue(hasattr(Adw, "OverlaySplitView"))
        interface = Gio.Settings.new("org.gnome.desktop.interface")
        self.assertAlmostEqual(interface.get_double("text-scaling-factor"), int(case[1]) / 100)
        self.app = Adw.Application(application_id="os.ming.Tests.MarketGTK",
                                   flags=Gio.ApplicationFlags.NON_UNIQUE)
        self.assertTrue(self.app.register(None))
        # Keep the GTK display connected. Xvfb resets a session when its last client closes.
        # Xvfb starts the pointer over a card. Park it in the free margin
        # before GTK maps the first window, so normal hover hints don't
        # cover the subject while recording an unrelated keyboard action.
        x, y = self.screen[0] - 3, self.screen[1] - 3
        subprocess.run(["xdotool","mousemove","--sync",str(x),str(y)],check=True,timeout=5)
        position = subprocess.check_output(["xdotool","getmouselocation","--shell"],timeout=5).splitlines()
        self.assertIn(("X=%d"%x).encode(),position)
        self.assertIn(("Y=%d"%y).encode(),position)
        css = Gtk.CssProvider()
        css.load_from_data(self.store.MING_MINT_CSS.encode("utf-8"))
        Gtk.StyleContext.add_provider_for_display(
            Gdk.Display.get_default(), css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)

        self.controller = self.store.StoreController(process_spawner=guarded)
        self.vendor = self.controller.catalog.registry.get("vendor-official")
        self.assertFalse(self.controller.live_mode(), "lab must exercise the installed UI path")
        self.report = {
            "schema": 1,
            "scope": "real GTK4 source entry point in Debian 13 Xvfb, no ISO or actual installations",
            "screen_px": self.screen, "pointer_outside_cards": True,
            "requested_text_percent": int(case[1]),
            "text_setting_readback": interface.get_double("text-scaling-factor"),
            "gtk_xft_dpi": Gtk.Settings.get_default().get_property("gtk-xft-dpi"),
            "catalog_sha256": sha256(ROOT / "assets/ming-store-catalog/vendor-official.json"),
            "market_module_sha256": sha256(ROOT / "assets/ming_market27.py"),
            "store_sha256": sha256(ROOT / "assets/ming-store.py"),
            "queries": {}, "categories": {}, "details": {}, "errors": [],
            "scenario_completed": False,
            "screenshots": {}, "network_or_installation_attempts_allowed": False,
        }
        self.addCleanup(self.save_report)
        self.guards = []

        # Guard the final action boundaries, without changing catalog content,
        # search, renderer, installation states or availability-resolution logic.
        for patcher in (
            patch("urllib.request.OpenerDirector.open", side_effect=guarded),
            patch.object(self.controller, "create_transaction", side_effect=guarded),
        ):
            guard = patcher.start()
            self.guards.append(guard)
            self.addCleanup(patcher.stop)
            self.addCleanup(guard.assert_not_called)
        self.uri_sink = patch.object(Gio.AppInfo, "launch_default_for_uri", return_value=True)
        self.uri_launch = self.uri_sink.start()
        self.addCleanup(self.uri_sink.stop)

        self.window = self.store._build_window(self.app, self.controller)
        self.addCleanup(self.window.destroy)
        self.window.present()
        self.search = self.wait(lambda w: isinstance(w, Gtk.SearchEntry))
        self.page = self.wait(lambda w: w.has_css_class("store-page"))
        self.scroller = self.page.get_parent()
        # GtkScrolledWindow may place a GtkViewport around the child.
        while not isinstance(self.scroller, Gtk.ScrolledWindow):
            self.assertIsNotNone(self.scroller)
            self.scroller = self.scroller.get_parent()
        self.settle(.25)
        self.report["window_px"] = [self.window.get_width(), self.window.get_height()]
        self.report["device_pixel_scale"] = self.window.get_scale_factor()

    def save_report(self):
        self.report["forbidden_calls_observed"] = sum(guard.call_count for guard in self.guards)
        self.report["functional_checks_passed"] = (self.report["scenario_completed"]
                                                   and not self.report["errors"]
                                                   and not self.report["forbidden_calls_observed"])
        (self.out / "result.json").write_text(json.dumps(self.report, ensure_ascii=False,
                                                        indent=2) + "\n", encoding="utf-8")

    def iteration(self):
        self.GLib.MainContext.default().iteration(False)

    def settle(self, seconds=.15):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            self.iteration()
            time.sleep(.005)
        self.Gdk.Display.get_default().sync()

    def wait(self, match, root=None, timeout=30):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            self.iteration()
            found = next((w for w in walk(root or self.window)
                          if w.get_mapped() and match(w)), None)
            if found is not None:
                return found
            time.sleep(.005)
        raise AssertionError("expected mapped GTK control did not appear")

    def labels(self, root):
        return [w for w in walk(root)
                if isinstance(w, self.Gtk.Label) and w.get_mapped()]

    def button_labels(self, root):
        return [w.get_label() for w in walk(root)
                if isinstance(w, self.Gtk.Button) and w.get_mapped() and w.get_label()]

    def button(self, root, label):
        return self.wait(lambda w: isinstance(w, self.Gtk.Button)
                         and w.get_label() == label, root)

    def heading(self, text):
        return self.wait(lambda w: isinstance(w, self.Gtk.Label)
                         and w.has_css_class("store-heading")
                         and w.get_text() == text, self.page)

    def item_title(self, key):
        return self.store.MARKET.title(self.vendor.get(key))

    def result_button(self, key):
        title = self.item_title(key)
        return self.wait(lambda w: isinstance(w, self.Gtk.Button)
                         and w.has_css_class("store-shortcut")
                         and "厂商官方" in (w.get_tooltip_text() or "")
                         and any(label.get_text() == title for label in self.labels(w)),
                         self.page)

    def choose(self, button):
        self.assertTrue(button.get_mapped())
        self.assertTrue(button.get_sensitive(), button.get_label())
        # Exercise the same real Gtk.Button signal connected by _build_window.
        # No controller navigation helpers or synthetic catalog rows are used.
        button.emit("clicked")

    def bounds(self, widget):
        ok, rect = widget.compute_bounds(self.window)
        self.assertTrue(ok)
        return [round(rect.get_x()), round(rect.get_y()),
                round(rect.get_width()), round(rect.get_height())]

    def reveal(self, widget):
        self.settle()
        _, y, _, height = self.bounds(widget)
        _, vy, _, viewport_height = self.bounds(self.scroller)
        adjustment = self.scroller.get_vadjustment()
        if y < vy or y + height > vy + viewport_height:
            adjustment.set_value(max(0, adjustment.get_value() + y - vy - 8))
        self.settle()

    def label_metrics(self, label):
        layout = label.get_layout()
        _, logical = layout.get_pixel_extents()
        shaped = json.loads(layout.serialize(self.Pango.LayoutSerializeFlags.OUTPUT).get_data())
        fonts = sorted({run["font"]["description"] for line in shaped.get("output", {}).get("lines", [])
                        for run in line.get("runs", []) if "font" in run})
        font_px = []
        for font in fonts:
            description = self.Pango.FontDescription.from_string(font)
            multiplier = 1 if description.get_size_is_absolute() else 96 / 72
            font_px.append(round(description.get_size() * multiplier / self.Pango.SCALE, 3))
        return {
            "text": label.get_text(), "bounds": self.bounds(label),
            "viewport_bounds": self.bounds(self.scroller), "line_count": layout.get_line_count(),
            "logical_text_px": [logical.width, logical.height],
            "ellipsized": layout.is_ellipsized(), "unknown_glyphs": layout.get_unknown_glyphs_count(),
            "font_descriptions": fonts, "font_px_at_96dpi": font_px,
        }

    def capture(self, name, *, transition=False):
        self.settle(.25)
        if not name.startswith("failure-"):
            self.assertFalse(any(w.get_mapped() and isinstance(w, self.Adw.MessageDialog)
                                 for w in self.Gtk.Window.list_toplevels()), "unexpected foreground dialog")
        path = self.out / (name + ".png")
        from PIL import Image
        if transition:
            # A reported scheme change precedes the actual repaint. Require
            # two consecutive equal frames, without assuming any palette.
            previous = None
            with tempfile.TemporaryDirectory(dir=self.out) as temp:
                for attempt in range(5):
                    frame = Path(temp) / f"frame-{attempt}.png"
                    subprocess.run(["scrot", str(frame)], check=True, timeout=8)
                    with Image.open(frame) as screenshot:
                        current = hashlib.sha256(screenshot.convert("RGB").tobytes()).digest()
                    if current == previous:
                        frame.rename(path)
                        break
                    previous = current
                    self.settle(.12)
                else:
                    self.fail("theme did not reach two stable frames: " + name)
        else:
            subprocess.run(["scrot", str(path)], check=True, timeout=8)
        with Image.open(path) as image:
            self.assertEqual(image.size, self.screen)
            self.assertEqual(image.format, "PNG")
        self.report["screenshots"][name] = {"path": path.name, "sha256": sha256(path)}
        if transition:
            self.report["screenshots"][name]["frames_until_stable"] = attempt + 1

    def detail_metrics(self, row):
        label, = [w for w in self.labels(row) if w.get_text() == row.get_subtitle()]
        metrics = self.label_metrics(label)
        layout = label.get_layout()
        ink, _ = layout.get_pixel_extents()
        dx, dy = label.get_layout_offsets()
        x, y, _, _ = metrics["bounds"]
        last = layout.get_line_readonly(layout.get_line_count() - 1)
        metrics.update(row_title=row.get_title(), row_bounds=self.bounds(row),
                       label_parent_bounds=self.bounds(label.get_parent()),
                       ink_bounds=[x + dx + ink.x, y + dy + ink.y, ink.width, ink.height],
                       last_line=label.get_text().encode("utf-8")[last.start_index:].decode("utf-8"),
                       suffix_buttons=[self.bounds(child) for child in walk(row)
                                       if isinstance(child, self.Gtk.Button) and child.get_mapped()])
        return metrics

    def check_detail(self, metrics):
        self.assertFalse(metrics["unknown_glyphs"] or metrics["ellipsized"], metrics)
        self.assertTrue(metrics["font_px_at_96dpi"], metrics)
        self.assertGreaterEqual(min(metrics["font_px_at_96dpi"]),
                                13.9 * self.report["text_setting_readback"], metrics)
        x, y, w, h = metrics["bounds"]
        ix, iy, iw, ih = metrics["ink_bounds"]
        left, _, vw, _ = metrics["viewport_bounds"]
        lw, lh = metrics["logical_text_px"]
        self.assertTrue(0 < lw <= w + 1 and 0 < lh <= h + 1, metrics)
        self.assertTrue(left <= x and x + w <= left + vw, metrics)
        self.assertTrue(x - 1 <= ix and ix + iw <= x + w + 1 and
                        y - 1 <= iy and iy + ih <= y + h + 1, metrics)
        for container in ("row_bounds", "label_parent_bounds"):
            cx, cy, cw, ch = metrics[container]
            self.assertTrue(cx <= x and x + w <= cx + cw and cy <= y and y + h <= cy + ch, metrics)
        for bx, _, _, _ in metrics["suffix_buttons"]:
            self.assertGreaterEqual(bx - ix - iw, 8, metrics)

    def wps_pixels(self, name, labels, dark=False):
        from PIL import Image
        # This unmanaged Xvfb lab maps the only window at (0,0), scale 1.
        # GTK label bounds are window-relative, inside the CSD border.
        self.assertEqual(self.window.get_scale_factor(), 1)
        dx, dy = self.window.get_surface_transform()
        with Image.open(self.out / (name + ".png")) as image:
            for metrics in labels:
                x, y, w, h = metrics["ink_bounds"]
                vx, vy, vw, vh = metrics["viewport_bounds"]
                self.assertTrue(vx <= x and x + w <= vx + vw and vy <= y and y + h <= vy + vh, metrics)
                sample = ink_contrast(image, [round(x + dx), round(y + dy), w, h])
                metrics["ink_contrast"] = sample
                self.assertEqual(sum(sample["surface"]) < sum(sample["stroke"]), dark, metrics)
                self.assertGreaterEqual(sample["ratio"], 4.5, metrics)

    def theme_pixels(self, name, dark, *, home=False, review=None):
        from PIL import Image
        manager = self.Adw.StyleManager.get_default()
        self.assertEqual(manager.get_dark(), dark)
        self.assertEqual(self.window.has_css_class("store-dark"), dark)
        self.assertEqual(self.window.has_css_class("store-contrast"), manager.get_high_contrast())
        dx, dy = self.window.get_surface_transform()
        evidence = self.report.setdefault("theme", {})[name] = {
            "dark": dark, "high_contrast": manager.get_high_contrast(),
            "surface_offset": [dx, dy], "labels": {},
        }

        def sample(key, widget):
            x, y, w, h = self.bounds(widget)
            if isinstance(widget, self.Gtk.Label):
                layout = widget.get_layout()
                self.assertFalse(layout.get_unknown_glyphs_count(), key)
                ink, _ = layout.get_pixel_extents()
                ox, oy = widget.get_layout_offsets()
                x, y, w, h = x + ox + ink.x, y + oy + ink.y, ink.width, ink.height
            box = [round(x + dx), round(y + dy), w, h]
            reading = ink_contrast(image, box, search=isinstance(widget, self.Gtk.Text))
            evidence["labels"][key] = reading
            self.assertEqual(sum(reading["surface"]) < sum(reading["stroke"]), dark, (key, reading))
            self.assertGreaterEqual(reading["ratio"], 4.5, (key, reading))

        with Image.open(self.out / (name + ".png")) as image:
            if review is not None:
                labels = self.labels(review)
                sample("notice", next(w for w in labels if w.get_text() == "请确认软件来源"))
                sample("error", next(w for w in labels if w.has_css_class("deb-error")))
                sample("disabled", next(w for w in labels if w.get_text() == "查看安装详情"))
                return
            # The 30px content gutter remains free of cards on both screen sizes.
            left, top, _, _ = self.bounds(self.scroller)
            point = round(left + dx + 12), round(top + dy + 20)
            rgb = image.getpixel(point)[:3]
            evidence["main_surface"] = {"point": point, "rgb": rgb}
            self.assertEqual(sum(rgb) < 3 * 128, dark, evidence)
            sidebar = self.wait(lambda w: w.has_css_class("store-side"))
            for text in ("应用商店", "商店设置", "发现", "管理"):
                sample(text, next(w for w in self.labels(sidebar) if w.get_text() == text))
            classes = ("store-hero-title", "store-title", "store-summary") if home else ("store-heading",)
            for style in classes:
                sample(style, next(w for w in self.labels(self.page) if w.has_css_class(style)))
            if not home:
                sample("search", self.wait(lambda w: isinstance(w, self.Gtk.Text) and
                                           w.get_text() == "WPS", self.search))

    def dark_home_case(self):
        manager = self.Adw.StyleManager.get_default()
        original = manager.get_color_scheme()
        try:
            manager.set_color_scheme(self.Adw.ColorScheme.FORCE_DARK)
            self.capture("home-dark", transition=True)
            self.theme_pixels("home-dark", True, home=True)
        finally:
            manager.set_color_scheme(original)
            self.settle(.3)

    def dark_deb_case(self):
        # A missing file exercises only the real inspection failure dialog.
        missing = self.out / "missing.deb"
        self.assertFalse(os.path.lexists(missing))
        manager = self.Adw.StyleManager.get_default()
        original = manager.get_color_scheme()
        dialog = None
        try:
            manager.set_color_scheme(self.Adw.ColorScheme.FORCE_DARK)
            dialog = self.store._present_local_deb(self.window, self.controller, missing)
            self.wait(lambda w: isinstance(w, self.Gtk.Label) and w.get_text() == "无法读取安装包", dialog)
            details = self.wait(lambda w: w.has_css_class("deb-details"), dialog)
            self.assertFalse(details.get_sensitive())
            self.settle(.35)
            self.capture("deb-error-dark", transition=True)
            self.assertFalse(details.is_sensitive())
            self.assertIsNot(self.window.get_focus(), details)
            self.theme_pixels("deb-error-dark", True, review=dialog)
        finally:
            if dialog:
                dialog.close()
            manager.set_color_scheme(original)
            self.settle(.4)

    def enter_search(self, query, targets):
        # If the sidebar is showing a featured page, click Discover first. All
        # recorded search cases must use the real general-market search entry.
        previous = self.search.get_text()
        old_heading = next((w for w in self.labels(self.page)
                            if w.has_css_class("store-heading")), None)
        start = time.monotonic()
        self.search.grab_focus()
        self.search.set_text(query)
        self.assertEqual(self.search.get_text(), query)
        # SearchEntry debounces search-changed. Wait for a new results heading
        # and the expected item, rather than reading the pre-debounce page.
        if query != previous:
            self.settle(.35)
        result_heading = self.wait(lambda w: isinstance(w, self.Gtk.Label)
                                   and w.has_css_class("store-heading")
                                   and w.get_text().startswith("搜索结果 · ")
                                   and (query == previous or w is not old_heading), self.page)
        buttons = [self.result_button(key) for key in targets]
        return result_heading, buttons, round((time.monotonic() - start) * 1000)

    def result_measurement(self, button):
        values = [self.label_metrics(w) for w in self.labels(button)
                  if w.has_css_class("store-title") or w.has_css_class("store-summary")]
        self.assertEqual(len(values), 2, values)
        self.assertTrue(all(HAN.search(value["text"]) for value in values))
        self.assertFalse(any(value["unknown_glyphs"] for value in values))
        return values

    def search_case(self, index, query, targets):
        heading, buttons, elapsed = self.enter_search(query, targets)
        self.reveal(buttons[0])
        all_buttons = [w for w in walk(self.page) if isinstance(w, self.Gtk.Button)
                       and w.has_css_class("store-shortcut") and w.get_mapped()]
        names = [next(label.get_text() for label in self.labels(button)
                      if label.has_css_class("store-title")) for button in all_buttons]
        selected = {key: self.result_measurement(button) for key, button in zip(targets, buttons)}
        self.report["queries"][query] = {
            "entry_text": self.search.get_text(), "heading": heading.get_text(),
            "render_time_ms_including_debounce": elapsed, "first_twelve_titles": names[:12],
            "target_labels": selected,
        }
        if query in {"远程", "金山", "WorkBuddy", "网盘", "飞书", "钉钉"}:
            self.capture(f"search-{index:02d}")

    def nav(self, name):
        fold = next((w for w in walk(self.window) if isinstance(w, self.Gtk.Button)
                     and w.get_mapped() and w.get_tooltip_text() == "侧栏"), None)
        if fold:
            self.choose(fold)
        row = self.wait(lambda w: isinstance(w, self.Gtk.ListBoxRow)
                        and getattr(w, "page_name", "") == name)
        sidebar = row.get_parent()
        if sidebar.get_selected_row() is row:
            sidebar.emit("row-activated", row)
        else:
            sidebar.select_row(row)

    def category_case(self, index, category, key):
        self.nav("categories")
        self.heading("分类")
        row = self.wait(lambda w: isinstance(w, self.Adw.ActionRow)
                        and w.get_title() == category, self.page)
        self.reveal(row)
        subtitle = row.get_subtitle()
        self.assertIn("个条目", subtitle)
        self.choose(self.button(row, "查看"))
        self.heading(category)
        result = self.result_button(key)
        self.reveal(result)
        self.report["categories"][category] = {
            "category_row_subtitle": subtitle, "target_labels": self.result_measurement(result)}
        if category in {"远程控制", "办公文档"}:
            self.capture(f"category-{index:02d}")

    def detail_case(self, index, key, query, expected_url):
        item = self.vendor.get(key)
        mode = item["installation_mode"]
        _, buttons, _elapsed = self.enter_search(query, (key,))
        result = buttons[0]
        self.reveal(result)
        self.choose(result)
        title = self.item_title(key)
        self.heading(title)
        intro = self.wait(lambda w: isinstance(w, self.Adw.ActionRow)
                          and w.get_title() == "软件介绍", self.page)
        self.assertRegex(intro.get_subtitle(), HAN)
        expected_caption = self.store.channel_caption(item)
        action_label = self.store.website_label(item)
        if key in DETAIL_DISPOSITIONS:
            self.assertEqual(mode, "website")
            self.assertEqual((expected_caption, action_label), DETAIL_DISPOSITIONS[key])
        source = self.wait(lambda w: isinstance(w, self.Adw.ActionRow)
                           and expected_caption in w.get_subtitle(), self.page)
        self.reveal(intro)
        actions = self.button_labels(self.page)
        wps = key == "wps" and mode == "user-provided"
        website = self.button(intro, "获取 WPS" if wps else action_label)
        if not wps:
            self.assertIn("软件不会自动安装", website.get_tooltip_text())
        self.assertEqual(self.store.official_link(item), expected_url)
        if mode == "website":
            forbidden = {"安装", "更新", "卸载", "使用本地 DEB", "选择 Wine 安装包",
                         "在工具箱安装", "兼容助手", "检查软件源"}
            self.assertFalse(forbidden.intersection(actions), actions)
            self.assertFalse(hasattr(website, "store_action"))
            self.assertFalse(item["enabled"])
            self.assertTrue(item["disabled_reason"])
            self.assertIn(item["disabled_reason"], source.get_subtitle())
            with self.assertRaises(self.controller.core.ProviderUnavailable):
                self.vendor.resolve(key)
            disposition = "read-only official website; no local installation"
        elif mode == "user-provided":
            self.assertIn("获取 WPS" if wps else "使用本地 DEB", actions)
            self.assertNotIn("安装", actions)
            disposition = "verified UI requires user-provided local DEB; no direct installation asserted"
        else:
            self.assertEqual(mode, "catalog")
            enabled = True
            try:
                self.vendor.resolve(key)
            except self.controller.core.StoreError:
                enabled = False
            if enabled:
                install = self.button(intro, "安装")
                self.assertTrue(install.get_sensitive())
            else:
                blocked = self.button(intro, "暂不可安装")
                self.assertFalse(blocked.get_sensitive())
            disposition = ("direct package action available; not clicked or installed"
                           if enabled else "package action disabled by real provider")
        self.uri_launch.reset_mock()
        self.choose(website)
        if wps:
            # Stop at the real consent prompt. A website is never visited here.
            prompt = next((w for w in self.Gtk.Window.list_toplevels() if w.get_mapped() and
                           isinstance(w, self.Adw.MessageDialog) and "金山官网" in w.get_heading()), None)
            self.assertIsNotNone(prompt)
            self.assertTrue(prompt.has_response("site") and prompt.has_response("local"))
            self.assertIn("30327 版有网页子进程隔离风险", prompt.get_body())
            self.assertEqual(prompt.get_default_response(),"cancel")
            # Adw.MessageDialog.response() alone emits a signal and leaves
            # its window mapped. Activate the real Cancel button instead.
            answers = []
            prompt.connect("response", lambda dialog, answer: answers.append(answer))
            self.choose(self.button(prompt, "取消"))
            self.settle(.4)
            self.assertEqual(answers, ["cancel"])
            self.assertFalse(prompt.get_mapped(), "WPS prompt is covering the Store after cancellation")
            self.uri_launch.assert_not_called()
        else:
            self.uri_launch.assert_called_once_with(expected_url, None)
        rows = [intro, source]
        for field, caption in (("license", "许可说明"), ("installation_note", "安装说明")):
            if not item.get(field) or (field == "installation_note" and item[field] == item.get("disabled_reason")):
                continue
            row = self.wait(lambda w: isinstance(w, self.Adw.ActionRow) and w.get_title() == caption, self.page)
            self.assertEqual(row.get_subtitle(), item[field])
            rows.append(row)
        detail_labels = [self.label_metrics(w) for w in self.labels(intro)
                         if w.get_text() == intro.get_title()]
        readings = [self.detail_metrics(row) for row in rows]
        detail_labels.extend(readings)
        self.assertTrue(any(value["text"] == intro.get_subtitle() for value in detail_labels))
        self.assertFalse(any(value["unknown_glyphs"] for value in detail_labels))
        self.report["details"][key] = {
            "name": title, "installation_mode": mode, "channel": expected_caption,
            "description": intro.get_subtitle(), "source_text": source.get_subtitle(),
            "actual_buttons": actions, "clicked_browser_handoff": None if wps else expected_url, "wps_consent_cancelled": wps,
            "disposition": disposition, "actually_installed": False,
            "no_foreground_prompt": not any(w.get_mapped() and isinstance(w, self.Adw.MessageDialog)
                                             for w in self.Gtk.Window.list_toplevels()),
            "detail_labels": detail_labels,
        }
        if key in {"uuyc", "workbuddy", "wps", "tencent-docs", "wechat", "feishu", "dingtalk",
                   "quark", "quark-browser", "115life", "china-mobile-cloud", "123-cloud", "deepseek-harness", "kimi-code"}:
            self.capture(f"detail-{index:02d}")
        for metrics in readings:
            self.check_detail(metrics)
        if wps:
            self.assertEqual([row.get_title() for row in rows[2:]], ["许可说明", "安装说明"])
            self.assertIn("网页子进程隔离风险", rows[-1].get_subtitle())
            self.assertGreater(len(readings[1]["last_line"].strip()), 1, readings[1])
            self.wps_pixels(f"detail-{index:02d}", readings)
            self.theme_pixels(f"detail-{index:02d}", False)
            manager = self.Adw.StyleManager.get_default()
            original = manager.get_color_scheme()
            try:
                manager.set_color_scheme(self.Adw.ColorScheme.FORCE_DARK)
                self.capture("wps-dark", transition=True)
                self.assertTrue(manager.get_dark())
                dark = [self.detail_metrics(row) for row in rows]
                self.report["details"][key]["dark_labels"] = dark
                self.report["details"][key]["high_contrast_active"] = manager.get_high_contrast()
                for metrics in dark:
                    self.check_detail(metrics)
                self.wps_pixels("wps-dark", dark, dark=True)
                self.theme_pixels("wps-dark", True)
                # Both original GTK actions must remain focusable without
                # activating a helper, changing permissions or opening a site.
                focus = self.report["details"][key]["focus_checks"] = []
                for button in (self.button(source, "兼容助手"), website):
                    self.assertTrue(button.grab_focus())
                    self.assertIs(self.window.get_focus(), button)
                    focus.append(button.get_label())
                manager.set_color_scheme(self.Adw.ColorScheme.FORCE_LIGHT)
                self.capture("wps-light-restored", transition=True)
                self.theme_pixels("wps-light-restored", False)
                restored = [self.detail_metrics(row) for row in rows]
                self.report["details"][key]["restored_labels"] = restored
                self.assertEqual([r["text"] for r in restored], [r["text"] for r in readings])
                self.wps_pixels("wps-light-restored", restored)
            finally:
                manager.set_color_scheme(original)
                self.settle(.3)
        self.choose(self.wait(lambda w: isinstance(w, self.Gtk.Button)
                              and w.get_tooltip_text() == "后退"))
        self.result_button(key)

    def record_case(self, name, function, *args):
        try:
            function(*args)
        except Exception as exc:
            self.report["errors"].append({"case": name, "error": str(exc)})
            try:
                self.capture(f"failure-{len(self.report['errors']):02d}")
            except Exception as capture_error:
                self.report["errors"].append({"case": name, "error": "capture failed: " + str(capture_error)})
            # Recover through ordinary UI navigation so an independent failure
            # doesn't suppress subsequent evidence.
            try:
                self.nav("home")
                self.settle(.4)
            except Exception:
                pass
        finally:
            self.save_report()

    def portable_case(self):
        heading, _, _ = self.enter_search("Saber", ())
        self.assertIn("搜索结果",heading.get_text())
        title="Saber（手写笔记）"
        shortcut=self.wait(lambda w: isinstance(w,self.Gtk.Button) and w.has_css_class("store-shortcut")
                           and "个人应用 · AppImage" in (w.get_tooltip_text() or "")
                           and any(label.get_text()==title for label in self.labels(w)),self.page)
        self.reveal(shortcut)
        labels=self.result_measurement(shortcut)
        self.assertIn("查看",self.button_labels(shortcut.get_parent()))
        self.choose(shortcut)
        self.heading(title)
        button=self.button(self.page,"查看本机状态")
        self.reveal(button)
        self.assertTrue(button.get_sensitive())
        self.assertNotIn("安装",self.button_labels(self.page))
        self.assertNotIn("授权并安装",self.button_labels(self.page))
        self.assertTrue(any("1.38.0" in label.get_text() for label in self.labels(self.page)))
        self.assertTrue(any("GLIBC 2.43" in label.get_text() and "暂不提供安装/更新" in label.get_text()
                            for label in self.labels(self.page)))
        self.report["portable"] = {"labels":labels,"review_visible":True, "runtime_hold":True,
                                   "automatic_download":False,"installed":False}
        self.capture("portable-saber")

    def transfer_case(self):
        self.nav("home")
        self.settle(.35)
        heading, _, elapsed = self.enter_search("局域网互传", ())
        self.assertIn("搜索结果", heading.get_text())
        title = "LocalSend（局域网互传）"
        card = self.wait(lambda w: isinstance(w,self.Gtk.Button) and w.has_css_class("store-shortcut")
                         and "个人应用 · AppImage" in (w.get_tooltip_text() or "")
                         and any(v.get_text()==title for v in self.labels(w)), self.page)
        self.reveal(card)
        labels = self.result_measurement(card)
        self.assertIn("查看", self.button_labels(card.get_parent()))
        self.choose(card)
        self.heading(title)
        button = self.button(self.page, "查看本机状态")
        self.reveal(button)
        self.assertTrue(button.get_sensitive())
        self.assertFalse({"安装", "授权并安装", "预览更新", "确认更新"} & set(self.button_labels(self.page)))
        self.assertTrue(any("1.19.1" in v.get_text() for v in self.labels(self.page)))
        self.assertTrue(any("确认安装或更新后才会联网下载" in v.get_text() for v in self.labels(self.page)))
        self.report["portable_transfer"] = dict(query="局域网互传", labels=labels, elapsed_ms=elapsed,
                identity="localsend", state_review_visible=True, downloaded=False, installed=False)
        self.capture("portable-localsend")

    def test_native_market(self):
        self.wait(lambda w: w.has_css_class("store-hero-link"), timeout=40)
        self.capture("home")
        self.record_case("theme:home", self.dark_home_case)
        for index, (query, keys) in enumerate(QUERIES):
            self.record_case("search:" + query, self.search_case, index, query, keys)
        for index, (group, key) in enumerate(CATEGORIES):
            self.record_case("category:" + group, self.category_case, index, group, key)
        self.nav("home")
        self.settle(.4)
        for index, (key, query, url) in enumerate(DETAILS):
            self.record_case("detail:" + key, self.detail_case, index, key, query, url)
        self.record_case("personal-saber", self.portable_case)
        self.record_case("personal-localsend", self.transfer_case)
        self.record_case("theme:missing-deb", self.dark_deb_case)
        self.report["scenario_completed"] = True
        self.assertFalse(self.report["errors"], self.report["errors"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
