"""No hardware, graphical desktop or access to account state required."""
from pathlib import Path
import importlib.util
import os
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location('software_display', ROOT/'software_display.py')
screen = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(screen)


def processor(n, vendor='AuthenticAMD', family=21, flags='lm sse4a avx xsave'):
    return f'processor : {n}\nvendor_id : {vendor}\ncpu family : {family}\nflags : {flags}\n'


class SoftwareDisplay(unittest.TestCase):
    def test_target_generations_and_no_render_node(self):
        for flags in ('lm sse4a avx xsave', 'lm sse4a avx xsave fma f16c'):
            self.assertTrue(screen.needs_software(processor(0, flags=flags)+'\n'+processor(1, flags=flags), ['card0', 'card0-VGA-1']))

    def test_leave_other_processors_alone(self):
        for value in ('', 'flags : avx sse4a', processor(0,vendor='GenuineIntel'), processor(0,family=23),
                      processor(0,family=16), processor(0,flags='sse4a'), processor(0,flags='sse4a avx avx2'),
                      processor(0)+'\n'+processor(1,family=16), processor(0)+'\n'+processor(0),
                      processor(1)+'flags : extra'):
            with self.subTest(value=value):
                self.assertFalse(screen.needs_software(value, ['card0']))

    def test_unknown_or_accelerated_graphics_is_unchanged(self):
        for entries in ([], ['card0-DP-1'], ['renderD128'], ['renderD128','card0'], ['card1','renderD241']):
            self.assertFalse(screen.needs_software(processor(0), entries))
        with patch.object(screen.os, 'listdir', side_effect=PermissionError()):
            self.assertFalse(screen.slow_path())

    def test_process_only_graphics_environment(self):
        for selected in (False, True):
            with patch.dict(os.environ, {'LANG':'zh_CN.UTF-8','DISPLAY':':0'}, clear=True), patch.object(screen,'slow_path',return_value=selected):
                before=dict(os.environ)
                screen.before_gtk()
                self.assertEqual(dict(os.environ), dict(before, GSK_RENDERER='cairo', LIBGL_ALWAYS_SOFTWARE='1',
                                                       GALLIUM_DRIVER='softpipe') if selected else before)

    def test_only_after_authorization_and_before_gui_import(self):
        shell=(ROOT.parents[2]/'tools/iso27/ming-live-install').read_text()
        self.assertLess(shell.index('ming-installer-verify receipt'),shell.index('software_display.py'))
        self.assertLess(shell.index('software_display.py'),shell.index('exec /usr/bin/calamares'))
        self.assertIn('/usr/bin/python3 -IB /usr/lib/ming-os/lightdm27/software_display.py',shell)
        greeter=(ROOT/'ming-lightdm-greeter').read_text()
        self.assertLess(greeter.index('before_gtk()'),greeter.index('from login27 import run'))


if __name__ == '__main__':
    unittest.main()
