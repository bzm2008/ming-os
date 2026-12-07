#!/usr/bin/env python3
"""QA fixture tests: startup flags, window attribution, and independent Office work."""
import importlib.util
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, main
from unittest.mock import Mock, patch

spec=importlib.util.spec_from_file_location('workload',Path(__file__).with_name('installed-fixtures')/'run-installed-workload.py')
w=importlib.util.module_from_spec(spec)
spec.loader.exec_module(w)


class BrowserFixture(TestCase):
    def test_launch_uses_installed_launcher_profile_and_five_local_urls(self):
        with TemporaryDirectory() as d:
            root=Path(d)
            args=w.browser_command(root,root)
            self.assertEqual(args[:4],[w.BROWSER,'--profile',d,'--new-window'])
            self.assertEqual(args[4::2],[(root/f'tab-{i}.html').as_uri() for i in range(1,6)])
            self.assertEqual(args[5::2],['--new-tab']*4)
            self.assertIn('browser.aboutwelcome.enabled',(root/'user.js').read_text())

    def test_window_requires_correct_title_and_process_tree(self):
        belongs=lambda p,r:w.process_ancestry(p,r,{102:101,101:100,404:1,206:207,207:206}.__getitem__)
        lines=('0x01 0 404 wm QA 1: belongs to other process\n'
               '0x02 0 100 wm Firefox onboarding\n'
               '0x03 0 206 wm QA 4: unrelated cyclic process fixture\n'
               '0x04 0 102 wm QA 5: Export reference - Firefox ESR')
        self.assertEqual(w.find_test_window(lines,100,belongs),'QA 5: Export reference - Firefox ESR')
        self.assertIsNone(w.find_test_window(lines.rsplit('\n',1)[0],100,belongs))

    def test_browser_failure_still_runs_office_but_not_combined_telemetry(self):
        with TemporaryDirectory() as d:
            dest=Path(d)/'result'
            with patch.object(w,'installed_build',return_value='mock-id'), \
                 patch.object(w.subprocess,'Popen',return_value=Mock()), \
                 patch.object(w,'wait_for_browser',side_effect=RuntimeError('test no window')), \
                 patch.object(w,'cmd') as cmd, patch.object(w,'render_exports') as renders, \
                 patch.object(w,'stop') as stop:
                with self.assertRaisesRegex(RuntimeError,'test no window'):
                    w.main(dest)
                renders.assert_called_once_with(dest,dest/'exports')
                self.assertIn('post-install-smoke-e02d.py',cmd.call_args.args[1])
                self.assertEqual(w.subprocess.Popen.call_count,1)
                self.assertFalse((dest/'app-receipt.json').exists())
                self.assertEqual(stop.call_count,2)


if __name__=='__main__':
    main()
