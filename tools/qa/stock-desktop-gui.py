"""Observe installed user-facing UI with QMP display and ordinary input only."""
import hashlib
import json
import time
import unittest


def markers(norm, raw, *groups):
    state = norm(raw)
    return all(any(norm(label) in state for label in group) for group in groups)


def desktop(norm, raw):
    return not markers(norm, raw, ('当前为 Live 模式', '安装 Ming OS', '系统安全窗口', '管理员密码', 'kernel panic')) and markers(
        norm, raw, ('回收站', 'Trash', '用户主目录', '主文件夹', '个人文件夹', 'Home'),
        ('文件管理器', 'Ming 文件', 'File Manager', 'Ming 设置', '应用库'),
    )


def settings(norm, raw):
    return markers(norm, raw, ('Ming 设置',), ('常用操作', '快速入口', '从这里开始'),
                   ('账户',), ('显示与无障碍', '网络与蓝牙', '外观与指针'))


def account(norm, raw):
    return markers(norm, raw, ('当前账户',), ('Scallion 账户',),
                   ('Scallion 主站',), ('管理 Scallion 登录',), ('未登录',))


def files(norm, raw):
    return markers(norm, raw, ('Ming 文件',), ('设备与网络位置',),
                   ('主文件夹', '回收站'), ('个项目', '个文件', '搜索文件名'))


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

    def watch(phase, predicate, seconds=90):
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
        return markers(G.norm, raw, ('欢迎使用 Ming OS',), ('开始设置',))

    def network(raw):
        return markers(G.norm, raw, ('连接网络', '连接到网络'), ('跳过，稍后设置',))

    def done(raw):
        return markers(G.norm, raw, ('一切就绪',), ('开始使用 Ming OS',))

    watch('stock-gui-welcome', welcome)
    guest.click_label('stock-gui-welcome', ('开始设置',))
    watch('stock-gui-offline-network', network)
    guest.click_label('stock-gui-offline-network', ('跳过，稍后设置',))
    watch('stock-gui-welcome-done', done)
    guest.click_label('stock-gui-welcome-done', ('开始使用 Ming OS',))
    watch('stock-gui-desktop', is_desktop)
    record('stock-gui-desktop', 'completed stock welcome, skipped network only', True)

    errors = []
    try:
        # Exact product bindings are shipped in xfce4-keyboard-shortcuts.xml.
        keys('meta_l', 'i')
        watch('stock-gui-settings', is_settings)
        record('stock-gui-settings', 'Super+i', True)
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

        def test_reject_false_positives(self):
            n = gates.norm
            self.assertFalse(desktop(n, '当前为 Live 模式\n回收站\n文件管理器\n安装 Ming OS'))
            self.assertFalse(desktop(n, '系统安全窗口创建管理员密码\n回收站\n文件管理器'))
            self.assertFalse(settings(n, '账户\n显示与无障碍\nMing 设置'))
            self.assertFalse(account(n, '当前账户\nScallion 账户\nScallion 主站\n管理 Scallion 登录\n正在读取本机登录状态'))
            self.assertFalse(files(n, 'Thunar\n搜索文件名\n名称\n大小'))

    unittest.main()
