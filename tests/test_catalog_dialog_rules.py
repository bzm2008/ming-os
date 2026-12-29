"""Check safe semantic dialog decisions without a GUI or real data."""
import importlib.util
from pathlib import Path
import unittest

PATH = Path(__file__).resolve().parents[1] / 'tools/qa/catalog-release27/dialog_rules.py'
spec = importlib.util.spec_from_file_location('catalog_dialog_rules', PATH)
rules = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rules)


class CatalogDialogRulesTests(unittest.TestCase):
    def test_local_note_folder_must_match_synthetic_home(self):
        body = 'Welcome to nobleNote! You can choose a directory. /home/catalogfixture/nobleNote'
        action = rules.decision('noblenote', 'setup', 'Welcome to nobleNote', body, ['ok', 'cancel'])
        self.assertEqual(action[0], 'choose-synthetic-default-nobleNote-directory')
        self.assertIsNone(rules.decision('noblenote', 'setup', 'Welcome to nobleNote',
                                         body.replace('/home/catalogfixture', '/home/other'), ['ok', 'cancel']))

    def test_known_local_setup_does_not_accept_license(self):
        body = '欢迎使用 Krusader! 这是您的首次运行，启动 Konfigurator'
        self.assertIsNotNone(rules.decision('krusader', 'setup', '信息 — Krusader', body, ['ok']))
        self.assertIsNone(rules.decision('krusader', 'setup', '信息 — Krusader', body+' 请同意用户协议', ['ok']))

    def test_minizinc_declines_optional_telemetry_only(self):
        title = 'Automatic check for updates'
        body = 'The MiniZinc IDE sends statistics to Google Analytics. Enable the automatic update check?'
        decision = rules.decision('minizinc-ide', 'setup', title, body, ['no', 'yes'])
        self.assertIn('no', decision[1])
        self.assertNotIn('yes', decision[1])
        self.assertIsNone(rules.decision('minizinc-ide', 'setup', title, body, ['yes']))

    def test_normal_exit_is_not_an_ambiguous_or_account_prompt(self):
        self.assertIsNotNone(rules.decision('wiredpanda', 'quit', 'Exit WiRedPanda', 'Are you sure?', ['yes', 'cancel']))
        self.assertIsNone(rules.decision('wiredpanda', 'quit', 'Please confirm', 'Are you sure?', ['yes', 'cancel']))
        self.assertIsNone(rules.decision('wiredpanda', 'quit', 'Exit WiRedPanda', 'Are you sure? Sign in', ['yes', 'cancel']))
        self.assertIsNone(rules.decision('wiredpanda', 'setup', 'Exit WiRedPanda', 'Are you sure?', ['yes', 'cancel']))

    def test_actual_wiredpanda_compatibility_notice(self):
        body = 'This version is not 100% compatible with previous versions of WiRedPanda. You have to save new projects.'
        action = rules.decision('wiredpanda', 'setup', 'WiRedPanda 4.1.12', body, ['ok'])
        self.assertEqual(action[0], 'acknowledge-WiRedPanda-local-file-compatibility-notice')
        self.assertIsNone(rules.decision('wiredpanda', 'setup', 'WiRedPanda', body + ' Accept the license', ['ok']))

    def test_serial_terminal_reports_missing_hardware_without_permission_change(self):
        action = rules.decision('gtkterm', 'setup', '', 'Cannot open /dev/ttyS0: No such file or directory', ['ok'])
        self.assertEqual(action[0], 'acknowledge-unavailable-default-serial-device')
        self.assertIsNone(rules.decision('gtkterm', 'setup', '', 'Cannot open /dev/ttyS0: Permission denied', ['ok']))

    def test_reviewed_exact_crop_does_not_generalize(self):
        digest = 'ebdf235622ec677f08b2e6aac8111a4c31212e95d9889e5cac03c3e91faa85b6'
        action = rules.reviewed_local_dialog('noblenote', 'setup', 'Welcome to nobleNote', (421, 220), digest)
        self.assertEqual(action[1], (284, 196))
        self.assertIsNone(rules.reviewed_local_dialog('noblenote', 'setup', 'Welcome to nobleNote', (842, 440), digest))
        self.assertIsNone(rules.reviewed_local_dialog('noblenote', 'setup', 'Account login', (421, 220), digest))
        self.assertIsNone(rules.reviewed_local_dialog('noblenote', 'quit', 'Welcome to nobleNote', (421, 220), digest))
        self.assertIsNone(rules.reviewed_local_dialog('noblenote', 'setup', 'Welcome to nobleNote', (421, 220), '0'*64))

    def test_localized_button_labels(self):
        self.assertEqual('是y', rules.button_name('是(Y)'))
        self.assertEqual('yes', rules.button_name('&Yes'))
        self.assertEqual('创建我的数据库', rules.button_name('创建我的数据库...'))
        self.assertIsNotNone(rules.decision('gworldclock', 'quit', 'Save Zones',
                                             'Do you want to save your modified zone list?', ['是y', '否n', 'cancel']))


if __name__ == '__main__':
    unittest.main()
