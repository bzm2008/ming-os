"""A running release must match its verified synthetic user's actual home."""
from pathlib import Path
import runpy
from types import SimpleNamespace
import unittest


class EcologyOwnerTests(unittest.TestCase):
    def test_qa_paths_are_rebound_only_when_fresh_and_restored_on_failure(self):
        root = Path(__file__).resolve().parents[1]
        module = runpy.run_path(str(root / 'tools/vm27/initial_owner.py'))
        self.assertIn('fixture_paths', module)
        home = Path('/home/mingtester')
        paths = SimpleNamespace(HOME=home, LOG=str(home / 'journal'), ROOT=Path('/root'))
        get_paths = module['fixture_paths']
        with get_paths(SimpleNamespace(fresh_owner=False), (paths, ('HOME', 'LOG', 'ROOT'))):
            self.assertEqual(paths.HOME, home)
        with self.assertRaisesRegex(RuntimeError, 'failure fixture'):
            with get_paths(SimpleNamespace(fresh_owner=True), (paths, ('HOME', 'LOG', 'ROOT'))):
                self.assertEqual(paths.HOME, Path('/home/ming'))
                self.assertEqual(paths.LOG, '/home/ming/journal')
                self.assertEqual(paths.ROOT, Path('/root'))
                raise RuntimeError('failure fixture')
        self.assertEqual(paths.HOME, home)
        self.assertEqual(paths.LOG, str(home / 'journal'))
