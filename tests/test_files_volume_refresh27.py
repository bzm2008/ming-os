"""Drive the real coalescer with deterministic timer turns, without mounting anything."""
import ast
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock


class Refresh(unittest.TestCase):
    def setUp(self):
        source = Path(__file__).resolve().parents[1] / 'assets/ming-files.py'
        tree = ast.parse(source.read_bytes())
        window = next(node for node in ast.walk(tree) if isinstance(node, ast.ClassDef) and node.name == 'MingFiles')
        methods = {'_watch_volumes', '_queue_volume_refresh', '_volumes_changed', '_reload_changed_volumes', '_stop_watchers'}
        self.timers = {}
        self.signals = {}

        def connect(signal, callback):
            self.signals[signal] = callback
            return len(self.signals)

        def schedule(ms, callback):
            self.assertTrue(0 < ms <= 120)
            self.timers[len(self.timers)+1] = callback
            return len(self.timers)

        window.body = [node for node in window.body if getattr(node, 'name', None) in methods]
        window.bases = []
        context = dict(GLib=SimpleNamespace(timeout_add=schedule, source_remove=self.timers.pop),
                       STORAGE=SimpleNamespace(TITLES={'home'}))
        exec(compile(ast.Module(body=[window], type_ignores=[]), str(source), 'exec'), context)
        self.w = w = context['MingFiles']()
        w._volume_source = w.user_media_monitor = w.media_root_monitor = w.query_token = w.operation_token = None
        w._volume_reload = w._watchers_stopped = w.pending_query = False
        w.volume_signal_ids = []
        w.volume_monitor = SimpleNamespace(connect=connect, disconnect=Mock())
        w.has_location = True
        w.model = SimpleNamespace(current_uri='home')
        w.refresh_sidebar, w.reload = Mock(), Mock()
        w._watch_volumes()

    def burst(self):
        self.assertEqual(len(self.signals), 4)
        for _ in range(25):
            for emit in self.signals.values():
                emit(None, None)

    def flush(self):
        self.assertEqual(len(self.timers), 1)
        self.assertFalse(self.timers.popitem()[1]())

    def test_mount_burst_pending_and_navigation(self):
        self.w.pending_query = True
        self.burst()
        self.flush()
        self.w.refresh_sidebar.assert_called_once()
        self.w.reload.assert_not_called()
        self.w.pending_query = False
        self.w._reload_changed_volumes()
        self.w._reload_changed_volumes()
        self.w.reload.assert_called_once()
        self.burst()
        self.w.model.current_uri = 'file:///example'
        self.flush()
        self.w.reload.assert_called_once()

    def test_finish_during_burst_and_close(self):
        self.burst()
        self.w._reload_changed_volumes()
        self.w.reload.assert_not_called()
        self.flush()
        self.w.reload.assert_called_once()
        self.burst()
        self.w._stop_watchers()
        self.burst()
        self.assertFalse(self.timers)
        self.assertFalse(self.w._volume_reload)


if __name__ == '__main__':
    unittest.main()
