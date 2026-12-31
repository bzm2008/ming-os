"""Keep app shutdown evidence distinct from window closure and renderer safety."""
from pathlib import Path
import runpy
import unittest

MODULE = Path(__file__).resolve().parents[1] / 'tools/qa/brands27/ecology_tray_exit.py'


class EcologyTrayExit(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qa = runpy.run_path(str(MODULE)) if MODULE.is_file() else {}

    def test_menu_is_exact_unique_and_same_brand(self):
        self.assertIn('permitted', self.qa)
        allow = self.qa['permitted']
        good = {'state': 'eligible', 'recognized': 1, 'eligible': 1, 'malformed': 0}
        self.assertTrue(allow('feishu', '飞书', '退出飞书', good))
        self.assertTrue(allow('workbuddy', ' WorkBuddy ', '_Quit', good))
        for brand, title, label, stats in (
            ('feishu', '飞书', '退出登录', good),
            ('workbuddy', 'WorkBuddy', 'Quit WorkBuddy Account', good),
            ('workbuddy', 'Unknown', '退出', good),
            ('feishu', 'WorkBuddy', '退出', good),
            ('wps', 'WPS', '退出', good),
            ('feishu', '飞书', '退出', dict(good, eligible=2)),
            ('feishu', '飞书', '退出\n', good),
        ):
            self.assertFalse(allow(brand, title, label, stats))

    def test_clicked_window_is_not_process_exit_and_cannot_certify_renderer(self):
        self.assertIn('verified', self.qa)
        data = dict(tray_quit_requested=True, tray_quit_identity=True,
                    tray_quit_menu=True, tray_quit_clicked=True,
                    tray_quit_registry_clear=True, tray_quit_remaining=0,
                    tray_quit_samples=5, tray_quit_quiet_ms=2100,
                    tray_quit_reason=0, window_closed=True, close_remaining=10,
                    renderer_restricted=False)
        self.assertTrue(self.qa['verified'](data))
        for key, value in (('tray_quit_clicked', False), ('close_remaining', 0),
                           ('tray_quit_remaining', 1), ('tray_quit_registry_clear', False),
                           ('tray_quit_samples', 2), ('tray_quit_quiet_ms', 1999),
                           ('tray_quit_reason', 1), ('window_closed', False)):
            self.assertFalse(self.qa['verified'](dict(data, **{key: value})), key)
        self.assertFalse(data['renderer_restricted'])

    def test_second_isolated_ref_has_exactly_the_two_expected_qa_refs(self):
        module = MODULE.parents[2] / 'vm27' / 'candidate_identity.py'
        show = runpy.run_path(str(module))
        self.assertEqual(show.get('ECOLOGY_QA_REFS'), frozenset({
            'refs/heads/dot/2702-apps-20261231',
            'refs/heads/dot/2702-apps-accept-20270101',
        }))
        self.assertEqual(show['ECOLOGY_RELEASE_PIN'], self.qa['IMAGE'])
        self.assertEqual(show['ECOLOGY_RELEASE_BUILD'], self.qa['BUILD'])
