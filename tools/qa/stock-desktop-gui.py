"""Observe installed user-facing UI with QMP display and ordinary input only."""
import hashlib
import json
import os
import subprocess
import time
import unittest


def markers(norm, raw, *groups):
    state = norm(raw)
    return all(any(norm(label) in state for label in group) for group in groups)


DRAWER_MENU_LABELS = ('打开应用抽屉', '打开应用抽层')
DESKTOP_MENU_ROWS = (('新建空白文件',), ('新建文件夹',), ('刷新桌面',), DRAWER_MENU_LABELS)
MENU_ANCHOR = (19660, 14418)


def desktop(norm, raw):
    if desktop_context(norm, raw) or markers(norm, raw, ('当前为 Live 模式', '安装 Ming OS', '系统安全窗口',
                           '管理员密码', 'kernel panic', '欢迎使用 Ming OS',
                           '开始使用 Ming OS', '搜索应用')):
        return False
    # The installed phone desktop sometimes omits Home/Trash labels.
    # Require four independently named launchers in that layout instead.
    icon_layout = markers(
        norm, raw, ('回收站', 'Trash', '用户主目录', '主文件夹', '个人文件夹', 'Home'),
        ('文件管理器', 'Ming 文件', 'File Manager', 'Ming 设置', '应用库'),
    )
    launcher_layout = markers(
        norm, raw, ('Ming 设置',), ('Ming 文件',), ('Ming 应用',), ('Ming 工具',),
    )
    return icon_layout or launcher_layout


def settings(norm, raw):
    return markers(norm, raw, ('Ming 设置',), ('常用操作', '快速入口', '从这里开始'),
                   ('账户',), ('显示与无障碍', '网络与蓝牙', '外观与指针'))


def account(norm, raw):
    return markers(norm, raw, ('当前账户',), ('Scallion 账户',),
                   ('Scallion 主站',), ('管理 Scallion 登录',), ('未登录',))


def files(norm, raw):
    return markers(norm, raw, ('Ming 文件',), ('设备与网络位置',),
                   ('主文件夹', '回收站'), ('个项目', '个文件', '搜索文件名'))


def app_drawer(norm, raw):
    return markers(norm, raw, ('搜索应用',), ('关闭',), ('全部', '常用'),
                   ('网络', '工具', '系统'))


def desktop_context(norm, raw):
    # #89 OCR read the stock Chinese menu's 屉 as 层. Require three
    # independent commands in that same menu before locating the one
    # exact drawer control (no fuzzy or partial-label input).
    return markers(norm, raw, DRAWER_MENU_LABELS, ('刷新桌面',),
                   ('新建空白文件',), ('新建文件夹',))


def open_blank_desktop_menu(guest):
    # The known stock desktop clusters its launchers along the edges.
    # One non-activating right click in the interior can open the desktop
    # menu. If a tile intercepted it, the exact menu gate rejects it.
    guest.qmp.query('input-send-event', events=[
        {'type': 'abs', 'data': {'axis': 'x', 'value': MENU_ANCHOR[0]}},
        {'type': 'abs', 'data': {'axis': 'y', 'value': MENU_ANCHOR[1]}},
        {'type': 'btn', 'data': {'button': 'right', 'down': True}},
    ])
    try:
        time.sleep(.18)
    finally:
        guest.qmp.query('input-send-event', events=[
            {'type': 'btn', 'data': {'button': 'right', 'down': False}},
        ])


def desktop_menu_target(G, rows, width, height, transform):
    """Select exactly the independently identified fourth row in a menu."""
    hits = []
    for labels in DESKTOP_MENU_ROWS:
        allowed = {G.button_label(label) for label in labels}
        exact = [row for row in rows if G.button_label(row.text) in allowed and row.minimum_confidence >= 45]
        if len(exact) != 1:
            raise ValueError("menu command is not an unambiguous exact OCR row")
        hits.append(transform(exact[0].bounds))
    mids = [(y1 + y2) / 2 for x1, y1, x2, y2 in hits]
    gaps = [b - a for a, b in zip(mids, mids[1:])]
    x_positions = [x1 for x1, y1, x2, y2 in hits]
    if (min(gaps) < 6 or max(gaps) > 1.7 * min(gaps)
            or max(x_positions) - min(x_positions) > max(12, width // 60)):
        raise ValueError("menu commands not on ordered aligned consecutive rows")
    return G.unique_control(rows, DRAWER_MENU_LABELS, width, height, transform=transform)


def click_desktop_drawer(guest, G):
    """Crop around the just-opened menu twice; never guess an input point."""
    from PIL import Image, ImageOps

    def locate_capture():
        guest.qmp.query('screendump', filename=str(guest.shot))
        with Image.open(guest.shot) as shot:
            width, height = shot.size
            pivot_x = round(MENU_ANCHOR[0] * (width - 1) / 32767)
            pivot_y = round(MENU_ANCHOR[1] * (height - 1) / 32767)
            # The center-point right click opens a stock Gtk popup within
            # this band; crop coordinates are not directly used as input.
            left, top = max(0, pivot_x - width // 8), max(0, pivot_y - height // 3)
            right, bottom = min(width, pivot_x + width // 3), min(height, pivot_y + height // 2)
            band = ImageOps.autocontrast(shot.crop((left, top, right, bottom)).convert('L'))
            crop = guest.out / 'stock-desktop-menu-crop.png'
            band.resize((band.width * 3, band.height * 3), Image.Resampling.LANCZOS).save(crop)
        def transform(bounds):
            x1, y1, x2, y2 = bounds
            return (left + x1 // 3, top + y1 // 3, left + (x2 + 2) // 3, top + (y2 + 2) // 3)
        for mode in ('6', '11', '12'):
            result = subprocess.run(['tesseract', str(crop), 'stdout', '-l', 'chi_sim+eng',
                                     '--psm', mode, 'tsv'], text=True, capture_output=True,
                                    timeout=18, env={**os.environ, 'OMP_THREAD_LIMIT': '1'}, check=True)
            try:
                point = desktop_menu_target(G, G.tsv_lines(result.stdout), width, height, transform)
                return point, (width, height)
            except (G.AmbiguousControl, ValueError):
                continue
        raise RuntimeError("no exact ordered stock menu target in localized capture")

    first, size = locate_capture()
    second, fresh_size = locate_capture()
    if size != fresh_size or any(abs(a-b) > max(40, round(8 * 32767 / n))
                                for a, b, n in zip(first, second, size)):
        raise RuntimeError("stock desktop menu changed before click")
    guest.qmp.query('input-send-event', events=[
        {'type': 'abs', 'data': {'axis': 'x', 'value': second[0]}},
        {'type': 'abs', 'data': {'axis': 'y', 'value': second[1]}},
        {'type': 'btn', 'data': {'button': 'left', 'down': True}},
    ])
    try:
        time.sleep(.18)
    finally:
        guest.qmp.query('input-send-event', events=[
            {'type': 'btn', 'data': {'button': 'left', 'down': False}},
        ])
    print('MING_QA_STOCK_DESKTOP_MENU_CLICK localized_exact_two_frames=true', flush=True)


# Stock #92 screenshot recognized 蘅 as 荷. Only the launcher gate uses
# this exact alternative; the three full browser-page proofs stay unchanged.
DESKTOP_BROWSER_LABELS = ('若蘅浏览器', '若荷浏览器', 'Ruoheng Browser')


def desktop_browser_launcher(norm, raw):
    return markers(norm, raw, DESKTOP_BROWSER_LABELS)


def ruoheng_start(norm, raw):
    return markers(norm, raw, ('若蘅浏览器',), ('搜索网页',), ('常用网站',), ('个人收藏',))


def ruoheng_builtin(norm, raw):
    return not ruoheng_start(norm, raw) and markers(
        norm, raw, ('about:mozilla',), ('Mozilla 之书', 'Mozilla之书', 'Book of Mozilla'))


def observe_first_browser(guest, G, native, keys, watch, record, is_desktop):
    # No web URL, search query, browser profile edit, shell or AI request.
    assert native['network'] == 'none' and native['media_on_cold_boot'] is False
    is_start = lambda raw: ruoheng_start(G.norm, raw)
    is_builtin = lambda raw: ruoheng_builtin(G.norm, raw)
    on_launcher = lambda raw: is_desktop(raw) and desktop_browser_launcher(G.norm, raw)
    watch('stock-browser-before-first-launch', on_launcher, 45)
    # The real installed desktop already shows this core launcher. Use its
    # own tile instead of introducing a menu/drawer dependency into first use.
    guest.click_label('stock-browser-before-first-launch', DESKTOP_BROWSER_LABELS, press_seconds=.18)
    watch('stock-browser-first-launch', is_start, 150)
    record('stock-browser-first-launch', 'single click of 若蘅浏览器 on native desktop', True)

    def open_builtin(phase):
        watch(phase+'-from-brand', is_start, 40)
        keys('ctrl', 'l')
        for char in 'about:mozilla':
            keys('shift', 'semicolon') if char == ':' else keys(char)
        keys('ret')
        watch(phase, is_builtin, 55)

    open_builtin('stock-browser-before-new-tab')
    keys('ctrl', 't')
    watch('stock-browser-new-tab', is_start, 80)
    record('stock-browser-new-tab', 'Ctrl+T from an internal control page', True)
    open_builtin('stock-browser-before-home')
    keys('alt', 'home')
    watch('stock-browser-home', is_start, 80)
    record('stock-browser-home', 'Alt+Home from an internal control page', True)
    watch('stock-browser-before-return-to-desktop', is_start, 40)
    keys('alt', 'f4')
    watch('stock-browser-returned-to-desktop', is_desktop, 45)


def diagnostic_surface(norm, raw):
    """Categorical screen hints only: never print untrusted OCR text."""
    markers_to_check = {
        'desktop_launchers': ('Ming 设置', 'Ming 文件', 'Ming 应用', 'Ming 工具'),
        'drawer_search': ('搜索应用',),
        'drawer_close': ('关闭',),
        'drawer_categories': ('全部', '网络', '办公', '影音'),
        'browser_label': ('若蘅浏览器',),
        'browser_english_label': ('Ruoheng Browser',),
        'browser_engine_label': ('Firefox ESR',),
        'browser_home_groups': ('搜索网页', '常用网站', '个人收藏'),
    }
    detected = [key for key, labels in markers_to_check.items()
                if markers(norm, raw, *[(label,) for label in labels])]
    if desktop_context(norm, raw):
        detected.append('desktop_context')
    return detected


def observe(guest, G, native):
    """Never enter a credential, command, search term, or open account management."""
    results = []
    is_desktop = lambda raw: not G.reject_during_error(raw) and desktop(G.norm, raw)
    is_settings = lambda raw: settings(G.norm, raw)
    is_account = lambda raw: account(G.norm, raw)
    is_files = lambda raw: files(G.norm, raw)

    def keys(*codes):
        guest.qmp.query('send-key', keys=[{'type': 'qcode', 'data': key} for key in codes],
                        **{'hold-time': 100})

    last_phase = None

    def watch(phase, predicate, seconds=90):
        nonlocal last_phase
        last_phase = phase
        guest.wait_for(phase, predicate, seconds, prefer=predicate)

    def record(phase, action, read_only):
        frame = guest.out / (phase + '.ppm')
        with frame.open('rb') as stream:
            digest = hashlib.file_digest(stream, 'sha256').hexdigest()
        results.append(phase)
        print('MING_QA_STOCK_GUI ' + json.dumps({
            'phase': phase, 'gesture': action, 'frame_sha256': digest,
            'read_only': read_only, **{k: native[k] for k in (
                'checked_iso_sha256', 'guest_mib', 'network', 'native_disk_uefi', 'media_on_cold_boot')},
        }, ensure_ascii=False), flush=True)

    # The welcome app waits for genuine local-admin completion before it
    # appears. Do not attempt to dismiss a credential dialog here. Only the
    # optional network step is explicitly skipped in this no-NIC VM.
    def welcome(raw):
        return markers(G.norm, raw, ('欢迎使用 Ming OS',),
                       ('开始设置', '让电脑更简单', '让人人都会用'))

    def network(raw):
        return markers(G.norm, raw, ('连接网络', '连接到网络'), ('跳过，稍后设置',))

    def done(raw):
        return markers(G.norm, raw, ('一切就绪',), ('开始使用 Ming OS',))

    watch('stock-gui-welcome', welcome)
    record('stock-gui-welcome', 'account completion hands off to native welcome', True)
    # The native welcome page grabs focus on its only primary button.
    # Recheck the whole page immediately before using its keyboard action;
    # then independently require the expected offline-network page.
    watch('stock-gui-welcome-recheck', welcome, 12)
    keys('ret')
    watch('stock-gui-offline-network', network)
    guest.click_label('stock-gui-offline-network', ('跳过，稍后设置',))
    watch('stock-gui-welcome-done', done)
    guest.click_label('stock-gui-welcome-done', ('开始使用 Ming OS',))
    watch('stock-gui-desktop', is_desktop)
    record('stock-gui-desktop', 'completed stock welcome, skipped network only', True)

    errors = []
    try:
        observe_first_browser(guest, G, native, keys, watch, record, is_desktop)
    except (RuntimeError, ValueError) as err:
        errors.append('Ruoheng: '+type(err).__name__)
        print('MING_QA_STOCK_BROWSER_DIAG ' + json.dumps({
            'phase': last_phase, 'failure': type(err).__name__,
            'indicators': diagnostic_surface(G.norm, guest.seen),
        }), flush=True)

    try:
        # The desktop itself exposes the canonical Settings launcher. A
        # click proves the real GUI path independently of the Super binding.
        if is_desktop(guest.seen) and markers(G.norm, guest.seen, ('Ming 设置',)):
            watch('stock-gui-settings-launcher', is_desktop, 15)
            guest.click_label('stock-gui-settings-launcher', ('Ming 设置',))
            settings_action = 'desktop > Ming 设置'
        else:
            keys('meta_l', 'i')
            settings_action = 'Super+i'
        watch('stock-gui-settings', is_settings)
        record('stock-gui-settings', settings_action, True)
        # The sidebar has a unique full label, distinct from “打开账户”.
        guest.click_label('stock-gui-settings', ('账户',))
        watch('stock-gui-scallion', is_account)
        record('stock-gui-scallion', 'Settings > 账户; observe signed-out status', True)
    except (RuntimeError, ValueError) as err:
        errors.append(f'Settings/Scallion: {err}')
        print('MING_QA_STOCK_GUI_INCONCLUSIVE Settings/Scallion: ' + str(err), flush=True)
    # Revalidate a known foreground before any additional input. If Settings
    # partially failed, a known Ming surface can still support independent Files.
    safe = lambda raw: is_desktop(raw) or is_settings(raw) or is_account(raw)
    try:
        watch('stock-gui-before-files', safe, 30)
        keys('meta_l', 'e')
        watch('stock-gui-files', is_files)
        record('stock-gui-files', 'Super+e', True)
    except (RuntimeError, ValueError) as err:
        errors.append(f'Files: {err}')
        print('MING_QA_STOCK_GUI_INCONCLUSIVE Files: ' + str(err), flush=True)
    print('MING_QA_STOCK_GUI_SUMMARY ' + json.dumps({
        'verified': results, 'complete': not errors, 'guest_shell': False,
        'fixture_media': False, 'signed_in': False, 'ai_requests': False,
    }), flush=True)
    return not errors


if __name__ == '__main__':
    import importlib.util
    from pathlib import Path
    import sys
    spec = importlib.util.spec_from_file_location('stock_gates', Path(__file__).with_name('stock-install-gates.py'))
    gates = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = gates
    spec.loader.exec_module(gates)

    class TestScreens(unittest.TestCase):
        def test_exact_ming_surfaces(self):
            n = gates.norm
            self.assertTrue(desktop(n, '回收站\n文件管理器'))
            self.assertTrue(settings(n, 'Ming 设置\n常用操作\n账户\n显示与无障碍'))
            self.assertTrue(account(n, '当前账户\nScallion 账户\nScallion 主站\n管理 Scallion 登录\n未登录。'))
            self.assertTrue(files(n, 'Ming 文件\n主文件夹\n设备与网络位置\n7个项目'))

        def test_observed_stock_launcher_layout_without_home_or_trash(self):
            n = gates.norm
            dock = 'Ming 设置\nMing 文件\nMing 应用\nMing 工具'
            self.assertTrue(desktop(n, dock))
            self.assertFalse(desktop(n, 'Ming 设置\nMing 文件\nMing 应用'))
            self.assertFalse(desktop(n, dock+'\n欢迎使用 Ming OS'))
            self.assertFalse(desktop(n, dock+'\n搜索应用'))
            self.assertFalse(desktop(n, dock+'\n请输入新的管理员密码'))

        def test_reject_false_positives(self):
            n = gates.norm
            self.assertFalse(desktop(n, '当前为 Live 模式\n回收站\n文件管理器\n安装 Ming OS'))
            self.assertFalse(desktop(n, '系统安全窗口创建管理员密码\n回收站\n文件管理器'))
            self.assertFalse(settings(n, '账户\n显示与无障碍\nMing 设置'))
            self.assertFalse(account(n, '当前账户\nScallion 账户\nScallion 主站\n管理 Scallion 登录\n正在读取本机登录状态'))
            self.assertFalse(files(n, 'Thunar\n搜索文件名\n名称\n大小'))

        def test_desktop_menu_requires_independent_markers(self):
            n = gates.norm
            commands = '\n刷新桌面\n新建空白文件\n新建文件夹'
            desktop_tiles = '\nMing 设置\nMing 文件\nMing 应用\nMing 工具'
            for label in DRAWER_MENU_LABELS:
                self.assertTrue(desktop_context(n, label + commands))
                self.assertFalse(desktop(n, label + commands + desktop_tiles))
            self.assertFalse(desktop_context(n, '打开应用抽屉\nMing 设置'))
            self.assertFalse(desktop_context(n, '打开应用抽层\n刷新桌面\n添加到桌面'))
            self.assertFalse(desktop_context(n, '应用抽层' + commands))

        def test_desktop_menu_target_uses_exact_aligned_ordered_rows(self):
            rows = [gates.TextLine(label, (25, y, 143, y+14), 85)
                    for label, y in zip(('新建空白文件', '新建文件夹', '刷新桌面', '打开应用抽层'),
                                       (45, 68, 91, 114))]
            identity = lambda bounds: bounds
            self.assertEqual(desktop_menu_target(gates, rows, 800, 600, identity),
                             gates.unique_control(rows, DRAWER_MENU_LABELS, 800, 600))
            for bad in (rows[:-1], rows + rows[-1:], rows[:2] + [
                    gates.TextLine('刷新桌面', (205, 91, 293, 105), 85), rows[-1]],
                    rows[:2] + [gates.TextLine('刷新桌面', (25, 137, 143, 151), 85), rows[-1]]):
                with self.assertRaises(ValueError):
                    desktop_menu_target(gates, bad, 800, 600, identity)

        def test_diagnostic_contains_only_named_indicators(self):
            flags = diagnostic_surface(gates.norm, '搜索应用 关闭 随机文字 Firefox ESR')
            self.assertEqual(flags, ['drawer_search', 'drawer_close', 'browser_engine_label'])

        def test_desktop_browser_label_is_screen_gated_and_not_a_home_proof(self):
            n = gates.norm
            tiles = 'Ming 设置\nMing 文件\nMing 应用\nMing 工具'
            for label in DESKTOP_BROWSER_LABELS:
                self.assertTrue(desktop(n, tiles + '\n' + label))
                self.assertTrue(desktop_browser_launcher(n, tiles + '\n' + label))
                self.assertFalse(ruoheng_start(n, tiles + '\n' + label))
            self.assertFalse(desktop_browser_launcher(n, tiles + '\nFirefox ESR'))
            self.assertFalse(desktop_browser_launcher(n, tiles + '\n浏览器'))

        def test_browser_gesture_uses_desktop_without_opening_a_drawer(self):
            from types import SimpleNamespace
            actions = []
            guest = SimpleNamespace(click_label=lambda *a, **kw: actions.append(('click', a, kw)))
            native = {'network': 'none', 'media_on_cold_boot': False}
            tiles = 'Ming 设置\nMing 文件\nMing 应用\nMing 工具\n若荷浏览器'
            def watch(phase, predicate, _seconds):
                actions.append(('watch', phase))
                if phase == 'stock-browser-before-first-launch':
                    self.assertTrue(predicate(tiles))
                    self.assertFalse(predicate(tiles.replace('若荷浏览器', 'Firefox ESR')))
            observe_first_browser(guest, gates, native,
                                  lambda *keys: actions.append(('keys', keys)),
                                  watch, lambda *a: actions.append(('record', *a)),
                                  lambda raw: desktop(gates.norm, raw))
            clicks = [step for step in actions if step[0] == 'click']
            self.assertEqual(clicks, [('click', ('stock-browser-before-first-launch', DESKTOP_BROWSER_LABELS),
                                       {'press_seconds': .18})])
            self.assertEqual([step[1] for step in actions if step[0] == 'record'],
                             ['stock-browser-first-launch', 'stock-browser-new-tab', 'stock-browser-home'])
            self.assertEqual(sum(step == ('keys', ('ctrl', 'l')) for step in actions), 2)

        def test_browser_requires_branded_labels_and_independent_builtin_control(self):
            n = gates.norm
            brand = '若蘅浏览器　搜索网页　常用网站　个人收藏'
            self.assertTrue(ruoheng_start(n, brand))
            self.assertFalse(ruoheng_start(n, 'Firefox 搜索网页 常用网站'))
            self.assertTrue(ruoheng_builtin(n, 'about:mozilla\nThe Book of Mozilla'))
            self.assertFalse(ruoheng_builtin(n, 'about:mozilla\n'+brand))
            self.assertFalse(ruoheng_builtin(n, 'Book of Mozilla on some page'))
            self.assertTrue(app_drawer(n, '搜索应用\n关闭\n全部 网络 系统\n若蘅浏览器'))
            self.assertFalse(app_drawer(n, '若蘅浏览器 搜索应用'))

    unittest.main()
