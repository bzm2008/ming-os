"""Observe installed user-facing UI with QMP display and ordinary input only."""
import hashlib
import json
import re
import os
import subprocess
import time
import unittest


def markers(norm, raw, *groups):
    state = norm(raw)
    return all(any(norm(label) in state for label in group) for group in groups)


DRAWER_MENU_LABELS = ('打开应用抽屉', '打开应用抽层')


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
                   ('主文件夹', '回收站'), ('个项目', '个文件', '搜索文件名')) or markers(
                       norm, raw, ('Ming 文件', 'Thunar'), ('转到(G)',), ('书签(B)',), ('帮助(H)',),
                       ('文件系统',), ('MING-ROOT-B', 'MING-ROOT-A'),
                       ('回收站',), ('个文件夹',), ('个文件',))


def app_drawer(norm, raw):
    return markers(norm, raw, ('搜索应用',), ('关闭',), ('全部', '常用'),
                   ('网络', '工具', '系统'))


def desktop_context(norm, raw):
    # #89 OCR read the stock Chinese menu's 屉 as 层. Require three
    # independent commands in that same menu before locating the one
    # exact drawer control (no fuzzy or partial-label input).
    return markers(norm, raw, DRAWER_MENU_LABELS, ('刷新桌面',),
                   ('新建空白文件',), ('新建文件夹',))


# Stock #92 screenshot recognized 蘅 as 荷. Only the launcher gate uses
# this exact alternative; the three full browser-page proofs stay unchanged.
DESKTOP_BROWSER_LABELS = ('若蘅浏览器', '若荷浏览器', 'Ruoheng Browser')


def desktop_browser_launcher(norm, raw):
    return markers(norm, raw, DESKTOP_BROWSER_LABELS)


# Source-pinned first row geometry in ming-phone-desktop.py. Never click
# based on expected slot alone: localized screen crops must name the app
# (or show the source-pinned brand icon) and two independent neighboring
# tiles in fresh QMP frames.
STOCK_TILE_LABELS = (
    ('Ming 设置',), ('Ming 文件',), DESKTOP_BROWSER_LABELS, ('Ming 应用',),
)
def stock_tile_audit(G, inspected, tile):
    flags = [bool(evidence.intersection(map(G.button_label, allowed)))
             for evidence, allowed in zip(inspected, STOCK_TILE_LABELS)]
    return len(flags) == len(STOCK_TILE_LABELS) and flags[tile] and sum(flags) >= 3


def same_ruoheng_icon(frame, reference):
    """Recognize the shipped icon by opaque-color pixels, not wallpaper."""
    from PIL import Image
    icon = reference.convert('RGBA').resize((34, 34), Image.Resampling.BILINEAR)
    positions = [(x, y, pixel[:3]) for y in range(34) for x in range(34)
                 if (pixel := icon.getpixel((x, y)))[3] >= 250]
    if len(positions) < 150:
        return False
    rgb = frame.convert('RGB')
    for dx in (-2, -1, 0, 1, 2):
        for dy in (-2, -1, 0, 1, 2):
            diffs = [max(abs(a-b) for a, b in zip(p, rgb.getpixel((242+x+dx, 99+y+dy))))
                     for x, y, p in positions]
            if sum(diffs) / len(diffs) <= 16 and sum(d <= 28 for d in diffs) / len(diffs) >= .85:
                return True
    return False


def click_named_stock_tile(guest, G, tile):
    from PIL import Image, ImageOps
    if tile not in (0, 2):
        raise ValueError("unsupported stock desktop gesture")
    from pathlib import Path
    reference_path = Path(os.environ['MING_QA_RUOHENG_ICON'])
    with reference_path.open('rb') as stream:
        if hashlib.file_digest(stream, 'sha256').hexdigest() != 'b5d79a76a746be6295bc2c6c066eac1d4b48f9c1e72cdd6e081f85118ea7c21a':
            raise ValueError("unexpected candidate icon digest")
    with Image.open(reference_path) as source:
        reference = source.convert('RGBA')
    def scan():
        guest.qmp.query('screendump', filename=str(guest.shot))
        with Image.open(guest.shot) as shot:
            w, h = shot.size
            if w < 600 or h < 400:
                raise ValueError("unexpected stock screen geometry")
            inspected = []
            icon_verified = same_ruoheng_icon(shot, reference)
            for column in range(len(STOCK_TILE_LABELS)):
                x = 34 + column * 92
                # Discard the icon and adjacent tiles; OCR only this label.
                label = shot.crop((x + 5, 92 + 47, x + 77, 92 + 86)).convert('L')
                label = ImageOps.autocontrast(label)
                allowed = {G.button_label(text) for text in STOCK_TILE_LABELS[column]}
                found = set()
                for scale, mode in ((3, '7'), (4, '6'), (2, '11'), (5, '7')):
                    crop = guest.out / 'stock-tile-label.png'
                    label.resize((label.width * scale, label.height * scale),
                                 Image.Resampling.LANCZOS).save(crop)
                    result = subprocess.run(
                        ['tesseract', str(crop), 'stdout', '-l', 'chi_sim+eng', '--psm', mode, '-c', 'tessedit_create_tsv=1'],
                        text=True, capture_output=True, timeout=15, check=True,
                        env={**os.environ, 'OMP_THREAD_LIMIT': '1'},
                    )
                    rows = G.tsv_lines(result.stdout)
                    found.update(G.button_label(row.text) for row in rows if row.minimum_confidence >= 35)
                    if found.intersection(allowed):
                        break
                if column == 2 and icon_verified:
                    found.add(G.button_label(DESKTOP_BROWSER_LABELS[0]))
                inspected.append(found)
        return (w, h), stock_tile_audit(G, inspected, tile), icon_verified, [
            bool(row.intersection(map(G.button_label, expected)))
            for row, expected in zip(inspected, STOCK_TILE_LABELS)
        ]
    first_size, first_ok, first_icon, first_flags = scan()
    second_size, second_ok, second_icon, second_flags = scan()
    print('MING_QA_STOCK_TILE_AUDIT '+json.dumps(
        {'first': first_flags, 'fresh': second_flags, 'icon_in_both': first_icon and second_icon,
         'stable_size': first_size == second_size}), flush=True)
    if first_size != second_size or not (first_ok and second_ok):
        raise RuntimeError("localized candidate tile and neighbors not confirmed")
    w, h = second_size
    x, y = 34 + tile * 92 + 41, 92 + 23
    guest.qmp.query('input-send-event', events=[
        {'type': 'abs', 'data': {'axis': 'x', 'value': round(x * 32767 / (w - 1))}},
        {'type': 'abs', 'data': {'axis': 'y', 'value': round(y * 32767 / (h - 1))}},
        {'type': 'btn', 'data': {'button': 'left', 'down': True}},
    ])
    try:
        time.sleep(.18)
    finally:
        guest.qmp.query('input-send-event', events=[
            {'type': 'btn', 'data': {'button': 'left', 'down': False}},
        ])
    print('MING_QA_STOCK_VISIBLE_TILE_ACTION '+json.dumps(
        {'control': 'browser' if tile == 2 else 'settings', 'mouse_dwell_ms': 180}), flush=True)


def ruoheng_start(norm, raw):
    return not desktop(norm, raw) and markers(
        norm, raw, ('若蘅浏览器', '若荷浏览器'), ('搜索网页',), ('常用网站',), ('个人收藏',))


def ruoheng_upper(norm, raw):
    return not desktop(norm, raw) and markers(norm, raw, ('搜索网页',), ('常用网站',))


def ruoheng_lower(norm, raw):
    return not desktop(norm, raw) and markers(
        norm, raw, ('个人收藏',), ('浏览器快捷键',))


def ruoheng_address(norm, raw):
    if desktop(norm, raw):
        return False
    for piece in raw.split('|'):
        value=norm(piece)
        if ('file:///usr/share/ming-os/homepage/index.html' in value or
                re.search(r'moz-extension://[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}/start/index\.html',value)):
            return True
    return False


def verify_branded_viewport(G, keys, watch, record, phase, gesture, seconds):
    def known(predicate):
        return lambda raw: not G.reject_during_error(raw) and predicate(G.norm, raw)

    full=known(ruoheng_start)
    current=watch(phase,known(ruoheng_upper),seconds)
    if not known(ruoheng_upper)(current):
        raise RuntimeError('Missing Ruoheng upper viewport proof')
    if full(current):
        record(phase,gesture,True)
        return
    # Only a fresh upper-page fingerprint can authorize one reversible
    # page navigation. Check the lower region for two independent labels
    # then require the same upper region after returning, before using any
    # browser chrome. This is not a generic guest keyboard fallback.
    keys('pgdn')
    lower=watch(phase+'-lower',known(ruoheng_lower),30)
    if not known(ruoheng_lower)(lower):
        raise RuntimeError('Missing Ruoheng lower viewport proof')
    record(phase+'-lower','page-down reveals favorites and browser shortcuts',True)
    keys('pgup')
    restored=watch(phase+'-restored',known(ruoheng_upper),30)
    if not known(ruoheng_upper)(restored):
        raise RuntimeError('Could not restore Ruoheng upper viewport')
    if not full(restored) and not markers(G.norm, restored, ('若蘅浏览器', '若荷浏览器')):
        keys('ctrl','l')
        known_link=watch(phase+'-address',known(ruoheng_address),22)
        if not known(ruoheng_address)(known_link):
            raise RuntimeError('No locally shipped Ruoheng page in active address bar')
        record(phase+'-address','focus revealed the shipped browser page address, without navigation',True)
        keys('esc')
        reopened=watch(phase+'-after-address',known(ruoheng_upper),22)
        if not known(ruoheng_upper)(reopened):
            raise RuntimeError('Ruoheng page not restored after leaving address bar')
    record(phase,gesture+'; upper and lower viewports independently checked',True)


def ruoheng_builtin(norm, raw):
    return not ruoheng_start(norm, raw) and markers(
        norm, raw, ('about:mozilla',), ('Mozilla 之书', 'Mozilla之书', 'Book of Mozilla'))


def observe_first_browser(guest, G, native, keys, watch, record, is_desktop):
    # No web URL, search query, browser profile edit, shell or AI request.
    assert native['network'] == 'none' and native['media_on_cold_boot'] is False
    is_upper = lambda raw: not G.reject_during_error(raw) and ruoheng_upper(G.norm, raw)
    is_builtin = lambda raw: ruoheng_builtin(G.norm, raw)
    on_launcher = lambda raw: is_desktop(raw) and desktop_browser_launcher(G.norm, raw)
    watch('stock-browser-before-first-launch', on_launcher, 45)
    # The real installed desktop already shows this core launcher. Use its
    # own tile instead of introducing a menu/drawer dependency into first use.
    click_named_stock_tile(guest, G, 2)
    verify_branded_viewport(G, keys, watch, record, 'stock-browser-first-launch',
                            'single click of 若蘅浏览器 on native desktop', 150)

    def open_builtin(phase):
        watch(phase+'-from-brand', is_upper, 40)
        keys('ctrl', 'l')
        time.sleep(.35)
        keys('ctrl', 'a')
        for char in 'about:mozilla':
            keys('shift', 'semicolon') if char == ':' else keys(char)
        time.sleep(.20)
        keys('ret')
        watch(phase, is_builtin, 55)

    open_builtin('stock-browser-before-new-tab')
    keys('ctrl', 't')
    verify_branded_viewport(G, keys, watch, record, 'stock-browser-new-tab',
                            'Ctrl+T from an internal control page', 80)
    open_builtin('stock-browser-before-home')
    keys('alt', 'home')
    verify_branded_viewport(G, keys, watch, record, 'stock-browser-home',
                            'Alt+Home from an internal control page', 80)
    watch('stock-browser-before-return-to-desktop', is_upper, 40)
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


def finish_welcome(guest, keys, watch, record, is_done, is_desktop):
    # The stock GTK3 final button grabs focus and explicitly handles Return.
    # Only the whole known final page can authorize either gesture.
    watch('stock-gui-welcome-done', is_done)
    keys('ret')
    print('MING_QA_STOCK_WELCOME_FINAL_ACTION keyboard_return=true', flush=True)
    time.sleep(2)
    watch('stock-gui-welcome-after-return', lambda raw: is_done(raw) or is_desktop(raw), 25)
    if is_done(guest.seen):
        watch('stock-gui-welcome-done', is_done, 12)
        guest.click_label('stock-gui-welcome-done', ('开始使用 Ming OS',), press_seconds=.18)
    watch('stock-gui-desktop', is_desktop)
    record('stock-gui-desktop', 'completed stock welcome, skipped network only', True)


def observe(guest, G, native, *, shutdown_only=False):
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
        return guest.wait_for(phase, predicate, seconds, prefer=predicate)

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
    finish_welcome(guest, keys, watch, record, done, is_desktop)
    if shutdown_only:
        return True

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
        watch('stock-gui-settings-launcher', is_desktop, 25)
        click_named_stock_tile(guest, G, 0)
        settings_action = 'desktop > Ming 设置'
        watch('stock-gui-settings', is_settings)
        record('stock-gui-settings', settings_action, True)
        # The sidebar has a unique full label, distinct from “打开账户”.
        guest.click_label('stock-gui-settings', ('账户',))
        watch('stock-gui-scallion', is_account)
        record('stock-gui-scallion', 'Settings > 账户; observe signed-out status', True)
    except (RuntimeError, ValueError) as err:
        errors.append('Settings/Scallion: '+type(err).__name__)
        print('MING_QA_STOCK_GUI_INCONCLUSIVE Settings/Scallion: '+type(err).__name__, flush=True)
    # Revalidate a known foreground before any additional input. If Settings
    # partially failed, a known Ming surface can still support independent Files.
    safe = lambda raw: is_desktop(raw) or is_settings(raw) or is_account(raw)
    try:
        watch('stock-gui-before-files', safe, 30)
        keys('meta_l', 'e')
        watch('stock-gui-files', is_files)
        record('stock-gui-files', 'Super+e', True)
    except (RuntimeError, ValueError) as err:
        errors.append('Files: '+type(err).__name__)
        print('MING_QA_STOCK_GUI_INCONCLUSIVE Files: '+type(err).__name__, flush=True)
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
        def test_welcome_fallback_needs_the_whole_confirmed_final_page(self):
            from types import SimpleNamespace
            from unittest.mock import patch
            def exercise(states):
                actions = []
                guest = SimpleNamespace(click_label=lambda *a, **kw: actions.append(('click', a, kw)))
                def watch(phase, predicate, _seconds=90):
                    guest.seen = next(states)
                    if not predicate(guest.seen):
                        raise RuntimeError('unexpected or unverified surface')
                with patch(__name__ + '.time.sleep'), patch('builtins.print'):
                    try:
                        finish_welcome(guest, lambda *keys: actions.append(keys), watch,
                                       lambda *a: actions.append(a),
                                       lambda state: state == 'final', lambda state: state == 'desktop')
                    except RuntimeError:
                        pass
                return actions
            direct = exercise(iter(('final','desktop','desktop')))
            self.assertEqual(direct[0], ('ret',))
            self.assertEqual(direct[-1][0], 'stock-gui-desktop')
            fallback = exercise(iter(('final','final','final','desktop')))
            self.assertEqual(fallback[1], ('click', ('stock-gui-welcome-done', ('开始使用 Ming OS',)),
                                          {'press_seconds': .18}))
            self.assertEqual(exercise(iter(('final','unknown'))), [('ret',)])
            self.assertEqual(exercise(iter(('final','final','unknown'))), [('ret',)])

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

        def test_tiles_need_the_exact_target_and_two_independent_anchors(self):
            inspected = [{gates.button_label(label)} for label in (
                'Ming 设置', 'Ming 文件', '若荷浏览器', 'Ming 应用')]
            self.assertTrue(stock_tile_audit(gates, inspected, 2))
            self.assertTrue(stock_tile_audit(gates, inspected[:3] + [set()], 2))
            self.assertFalse(stock_tile_audit(gates, inspected[:2] + [set(), inspected[-1]], 2))
            self.assertFalse(stock_tile_audit(gates, inspected[:1] + [set(), inspected[2], set()], 2))
            self.assertFalse(stock_tile_audit(gates, [set()] + inspected[1:], 0))
            self.assertFalse(stock_tile_audit(gates, inspected[:3], 2))

        def test_offline_native_files_requires_active_file_manager_markers(self):
            screen = ('Ming 文件 件(F)编辑 转到(G)书签(B)帮助(H) 回收站 '
                      '文件系统 MING-ROOT-B 19 个文件夹 8 个文件')
            self.assertTrue(files(gates.norm, screen))
            self.assertFalse(files(gates.norm, screen.replace('MING-ROOT-B', '')))
            self.assertFalse(files(gates.norm, screen.replace('转到(G)', '')))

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
            from unittest.mock import patch
            actions = []
            guest = object()
            native = {'network': 'none', 'media_on_cold_boot': False}
            tiles = 'Ming 设置\nMing 文件\nMing 应用\nMing 工具\n若荷浏览器'
            def watch(phase, predicate, _seconds):
                actions.append(('watch', phase))
                if phase == 'stock-browser-before-first-launch':
                    self.assertTrue(predicate(tiles))
                    self.assertFalse(predicate(tiles.replace('若荷浏览器', 'Firefox ESR')))
                    return tiles
                return '若蘅浏览器 搜索网页 常用网站 个人收藏'
            with patch(__name__ + '.click_named_stock_tile') as click:
                observe_first_browser(guest, gates, native,
                                      lambda *keys: actions.append(('keys', keys)),
                                      watch, lambda *a: actions.append(('record', *a)),
                                      lambda raw: desktop(gates.norm, raw))
            click.assert_called_once_with(guest, gates, 2)
            self.assertEqual([step[1] for step in actions if step[0] == 'record'],
                             ['stock-browser-first-launch', 'stock-browser-new-tab', 'stock-browser-home'])
            self.assertEqual(sum(step == ('keys', ('ctrl', 'l')) for step in actions), 2)

        def test_split_viewport_is_reversible_and_observes_local_address(self):
            actions=[]
            upper='搜索网页 常用网站'
            state=iter((upper, '个人收藏 浏览器快捷键', upper,
                        'file:///usr/share/ming-os/homepage/index.html', upper))
            def watch(phase,predicate,seconds):
                text=next(state)
                self.assertTrue(predicate(text),phase)
                actions.append(('observe',phase))
                return text
            verify_branded_viewport(gates,lambda *key:actions.append(('key',*key)),
                watch,lambda *args:actions.append(('proof',*args)),'stock-browser-home','test',10)
            self.assertEqual([step for step in actions if step[0]=='key'],
                             [('key','pgdn'),('key','pgup'),('key','ctrl','l'),('key','esc')])
            self.assertEqual([step[1] for step in actions if step[0]=='proof'],
                             ['stock-browser-home-lower','stock-browser-home-address','stock-browser-home'])

        def test_split_viewport_never_acts_on_unknown_content_or_false_address(self):
            for frames, permitted in [
                (('Firefox',), []),
                (('搜索网页 常用网站','个人收藏'), [('pgdn',)]),
                (('搜索网页 常用网站','个人收藏 浏览器快捷键','Ming 设置 Ming 文件 Ming 应用 Ming 工具'),
                 [('pgdn',),('pgup',)]),
                (('搜索网页 常用网站','个人收藏 浏览器快捷键','搜索网页 常用网站','about:newtab'),
                 [('pgdn',),('pgup',),('ctrl','l')]),
            ]:
                keys=[]
                sequence=iter(frames)
                with self.subTest(frames=frames), self.assertRaises(RuntimeError):
                    verify_branded_viewport(gates,lambda *key:keys.append(key),
                        lambda *args:next(sequence),lambda *args:None,'stock-browser-first-launch','test',10)
                self.assertEqual(keys,permitted)
            self.assertFalse(ruoheng_address(gates.norm,'moz-extension://----/start/index.html'))
            self.assertTrue(ruoheng_address(gates.norm,
                'moz-extension://12345678-1234-1234-1234-1234567890ab/start/index.html'))

        def test_browser_still_needs_every_heading_without_a_desktop_overlay(self):
            n = gates.norm
            good = '若荷浏览器 搜索网页 常用网站 个人收藏'
            self.assertTrue(ruoheng_start(n, good))
            for heading in ('若荷浏览器', '搜索网页', '常用网站', '个人收藏'):
                self.assertFalse(ruoheng_start(n, good.replace(heading, '')))
            self.assertFalse(ruoheng_start(n, good+' Ming 设置 Ming 文件 Ming 应用 Ming 工具'))
            self.assertFalse(ruoheng_start(n, good.replace('若荷浏览器','Firefox ESR')))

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
