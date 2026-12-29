"""Inject volume *notifications*, never real mounts, into a disposable GTK4 Files window."""
from dataclasses import replace
import importlib.util
from pathlib import Path
import sys
from threading import Event
import time
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common

variant, start, tick, wait, settle = common.start('files')
spec = importlib.util.spec_from_file_location('files', '/src/assets/ming-files.py')
ui = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ui)
assert ui.GTK_AVAILABLE and ui.Gtk.init_check()


class Signals:
    def __init__(self):
        self.hooks = {}

    def connect(self, signal, callback):
        self.hooks[signal] = callback
        return len(self.hooks)

    def emit_burst(self):
        assert len(self.hooks) == 4
        for _ in range(25):
            for callback in self.hooks.values():
                callback(self, None)


home = Path.home()
(home / 'Documents').mkdir()
(home / 'Documents' / 'sample.txt').write_text('local fixture')
root = replace(ui.STORAGE.inspect_root(home, home, {}), eligible=True)
inventory = ui.STORAGE.Inventory((root,), frozenset())
with patch.object(ui.STORAGE, 'discover', return_value=inventory):
    app = ui.MingFilesApplication(new_window=True)
    assert app.register(None)
    app.activate()
    window = app.get_active_window()
    wait(lambda: window.on_home and not window.pending_query and window.home_page.get_mapped())
    settle(.25)
    real_monitor, actual_ids = window.volume_monitor, window.volume_signal_ids
    fake = Signals()
    window.volume_monitor, window.volume_signal_ids = fake, []
    window._watch_volumes()
    window.volume_monitor, window.volume_signal_ids = real_monitor, actual_ids
    row = window.sidebar.get_row_at_index(0)
    row.grab_focus()
    assert window.get_focus() == row
    refresh = window.refresh_sidebar
    calls = []

    def measured_refresh():
        before = time.process_time_ns()
        refresh()
        calls.append(time.process_time_ns() - before)

    window.refresh_sidebar = measured_refresh
    original = window.model.execute_query
    started, release = Event(), Event()

    def held(*args):
        started.set()
        assert release.wait(15)
        return original(*args)

    window.model.execute_query = held
    window.reload()
    wait(started.is_set)
    generation = window.query_generation
    tick.reset()
    before = time.monotonic()
    fake.emit_burst()
    wait(lambda: len(calls) >= (100 if variant == 'old' else 1))
    settle(.12)
    end = time.monotonic()
    assert window.pending_query and window.query_generation == generation
    focus = window.get_focus() == window.sidebar.get_row_at_index(0)
    window.model.execute_query = original
    release.set()
    wait(lambda: not window.pending_query)
    settle(.18)
    result = dict(events=100, rebuilt=len(calls), rebuild_cpu_ms=round(sum(calls)/1e6, 3),
                  held_interval_ms=round((end-before)*1000), gap_ms=tick.gap(), focus_kept=focus,
                  deferred_reloads=window.query_generation-generation, populated=window.on_home)
    if variant == 'new':
        assert len(calls) == 1 and result['deferred_reloads'] == 1 and focus
        window.navigate(ui.STORAGE.ALL)
        wait(lambda: not window.pending_query and window.model.current_uri == ui.STORAGE.ALL)
        assert window.store.get_n_items() > 0
        window.selection.set_selected(0)
        item = window.selection.get_selected_item().item.uri
        original_generation = window.query_generation
        fake.emit_burst()
        wait(lambda: not window.pending_query and window.query_generation > original_generation)
        assert window.selection.get_selected_item().item.uri == item
        result['selection_kept'] = True
    fake.emit_burst()
    at_close = len(calls)
    window.close()
    if variant == 'new':
        settle(.15)
        assert len(calls) == at_close
        result['closed_cleanly'] = True
    common.save(result)
