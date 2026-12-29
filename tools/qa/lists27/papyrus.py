"""Measure the actual GTK3 list, a bounded local SQLite writer, and rapid search + Return."""
from pathlib import Path
import sys
import threading
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common

variant, _, tick, wait, settle = common.start('papyrus')
sys.path.insert(0, '/src/apps/papyrus')
from workbench import ui
from workbench.core import Library, blank

app = ui.Gtk.Application(application_id='os.ming.QaLists')
assert app.register(None)
library = Library()
for i in range(250):
    library.create('docx', '离线样本 %03d' % i, blank('docx'))
expected = [doc['id'] for doc in library.list()]
assert len(expected) == 250
tick.reset()
start = time.monotonic()
window = ui.Workbench(app, library)
window.show_all()
window.present()
wait(lambda: window.documents.get_row_at_index(0) is not None)
first = time.monotonic()
wait(lambda: window.documents.get_row_at_index(249) is not None)
full = time.monotonic()
rows = window.documents.get_children()
assert [row.doc_id for row in rows] == expected
assert window.history_count.get_text() == '250+'
result = dict(rows=250, first_row_ms=round((first-start)*1000, 2), full_list_ms=round((full-start)*1000, 2),
              build_gap_ms=tick.gap())
settle(.3)
button = rows[1].get_child().get_children()[-1]
assert isinstance(button, ui.Gtk.Button)
button.grab_focus()
assert window.get_focus() == button
tick.reset()
before = time.process_time()
window.reload_history()
wait(lambda: not getattr(window, '_history_busy', False))
result.update(refresh_cpu_ms=round((time.process_time()-before)*1000, 2),
              refresh_gap_ms=tick.gap(), focus_kept=window.get_focus() == button,
              retained_rows=sum(a is b for a, b in zip(rows, window.documents.get_children())))
if variant == 'new':
    assert result['focus_kept'] and result['retained_rows'] == 250
settle(.2)

# A real SQLite write lock is released by another thread, never by GTK.
locked = threading.Event()


def writer():
    connection = library.connect()
    try:
        connection.execute('BEGIN EXCLUSIVE')
        locked.set()
        time.sleep(.30)
    finally:
        connection.rollback()
        connection.close()


thread = threading.Thread(target=writer)
thread.start()
assert locked.wait(2)
tick.reset()
start = time.monotonic()
window.reload_history()
result['locked_return_ms'] = round((time.monotonic()-start)*1000, 2)
wait(lambda: not thread.is_alive() and not getattr(window, '_history_busy', False))
result['locked_gap_ms'] = tick.gap()
thread.join()
assert [row.doc_id for row in window.documents.get_children()] == expected
if variant == 'new':
    assert result['locked_return_ms'] < 150
    assert result['locked_gap_ms'] < 220
    window.focus_search()
    window.query.set_text('missing text')
    window.reload_history()
    window.query.set_text('离线样本 047')
    window.query.emit('activate')
    wait(lambda: window.content.get_visible_child_name() == 'edit')
    assert window.record['title'] == '离线样本 047'
    window.show_home()
    wait(lambda: window.documents.get_row_at_index(0) is not None)
    assert len(window.documents.get_children()) == 1
    window.query.set_text('')
    window.reload_history()
    wait(lambda: window.documents.get_row_at_index(0) is not None)
    window.filter_by('pdf')
    wait(lambda: window.library_views.get_visible_child_name() == 'empty')
    assert not window.documents.get_children() and window.history_count.get_text() == '0'
    result.update(return_latest=True, filter_cancelled_batches=True)
window.destroy()
settle(.1)
common.save(result)
