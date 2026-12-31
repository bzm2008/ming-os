"""Measure and exercise the actual GTK workbench in a fresh offline QA process."""
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import stat
import sys
import threading
import time

SIDE, CASE, VIEW = sys.argv[1:]
ROOT = Path.home()
SOURCE = Path("/" + SIDE)
REPEAT = os.getenv("PAPYRUS_QA_PAIR", "")
assert REPEAT in ("", "1", "2", "3", "4", "5", "6")
OUT = Path("/out") / (("repeat-" + REPEAT + "-" if REPEAT else "") + VIEW + "-" + CASE + "-" + SIDE + ".json")
assert (sys.platform == "linux" and sys.flags.isolated and os.getuid() == os.geteuid() >= 1000
        and Path("/.dockerenv").is_file() and set(os.listdir("/sys/class/net")) == {"lo"}
        and os.getenv("MING_LIST_LAB") == "disposable" and ROOT.parent == Path("/tmp")
        and ROOT.stat().st_uid == os.getuid() and SIDE in ("baseline", "candidate")
        and CASE in ("search", "new", "ai") and VIEW in ("normal", "compact", "large-text")
        and os.environ["DISPLAY"].startswith(":") and not OUT.exists())
os.umask(0o077)
sys.path.insert(0, str(SOURCE))
partial = {"passed": False, "source_side": SIDE, "case": CASE, "view": VIEW, "stage": "load"}


def checkpoint(stage, **fields):
    partial.update(stage=stage, **fields)
    OUT.write_text(json.dumps(partial, indent=2) + "\n")


checkpoint("load")



def memory():
    tracked = {"Pss", "Rss", "Private_Clean", "Private_Dirty"}
    values = {}
    for line in Path("/proc/self/smaps_rollup").read_text().splitlines():
        key, _, value = line.partition(":")
        if key in tracked:
            values[key] = int(value.split()[0])
    return {"pss_kib": values["Pss"], "rss_kib": values["Rss"],
            "uss_kib": values["Private_Clean"] + values["Private_Dirty"]}


class Sampler:
    def __init__(self):
        self.phase = "load"
        self.rows = {}
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self.run, daemon=True)
        self.thread.start()

    def run(self):
        while not self.stop.is_set():
            phase = self.phase
            self.rows.setdefault(phase, []).append(memory())
            self.stop.wait(.05)

    def result(self):
        self.stop.set()
        self.thread.join(2)
        assert not self.thread.is_alive()
        return {phase: {"sample_count": len(rows),
                        "peak": {key: max(row[key] for row in rows) for key in rows[0]}}
                for phase, rows in self.rows.items()}


def median(rows):
    return {key: sorted(row[key] for row in rows)[len(rows)//2] for key in rows[0]}


sampler = Sampler()
loaded = time.monotonic()
from workbench import ui
from workbench.core import Library, as_text, blank
from gi.repository import Gdk, Gio, GLib, Gtk
imported_ms = round((time.monotonic() - loaded)*1000, 3)
ctx = GLib.MainContext.default()
app = Gtk.Application(application_id="os.ming.PapyrusMemoryQA", flags=Gio.ApplicationFlags.NON_UNIQUE)
assert app.register(None)
library = Library()
seed = library.create("docx", "合成验收 Memo", {"blocks": [{"style": "paragraph", "text": "本地测试"}]})
library.create("xlsx", "合成表格", blank("xlsx"))
with closing(library.connect()) as connection, connection:
    # Library sorts timestamp ties by random document UUID. Reproduce the
    # same user-visible order across independent data directories.
    connection.execute("UPDATE docs SET updated=CASE kind WHEN 'docx' THEN ? ELSE ? END",
                       ("2024-01-02T03:04:05+00:00", "2024-01-02T03:03:05+00:00"))
assert stat.S_IMODE(library.db.stat().st_mode) == 0o600


def wait(predicate, timeout=10):
    deadline = time.monotonic() + timeout
    while not predicate():
        assert time.monotonic() < deadline, "GTK condition timed out"
        if not ctx.iteration(False):
            time.sleep(.003)


def settle(seconds=.3):
    deadline = time.monotonic() + seconds
    wait(lambda: time.monotonic() >= deadline, seconds + 2)


def steady():
    rows = []
    for _ in range(10):
        settle(.08)
        rows.append(memory())
    return median(rows)


def tree(widget):
    yield widget
    if isinstance(widget, Gtk.Container):
        for child in widget.get_children():
            yield from tree(child)


def geometry(window, widgets):
    result = {"window": [window.get_allocated_width(), window.get_allocated_height()]}
    for name, widget in widgets.items():
        assert widget.get_mapped() and widget.get_sensitive(), name
        x, y = widget.translate_coordinates(window, 0, 0)
        width, height = widget.get_allocated_width(), widget.get_allocated_height()
        assert 0 <= x and 0 <= y and width > 0 and height > 0
        assert x + width <= result["window"][0] and y + height <= result["window"][1], name
        result[name] = [x, y, width, height]
    return result


def frame(window, stage):
    gdk = window.get_window()
    assert gdk is not None
    image = Gdk.pixbuf_get_from_window(gdk, 0, 0, gdk.get_width(), gdk.get_height())
    assert image is not None and image.get_width() > 300 and image.get_height() > 200
    target = OUT.with_name(OUT.stem + "-" + stage + ".png")
    image.savev(str(target), "png", [], [])
    return hashlib.sha256(target.read_bytes()).hexdigest()


def accel(window, chord):
    key, mods = Gtk.accelerator_parse(chord)
    assert Gtk.accel_groups_activate(window, key, mods), chord


def modal(answer, callback, cloud=False):
    observed = []
    def respond():
        for dialog in Gtk.Window.list_toplevels():
            approved_type = (isinstance(dialog, Gtk.Dialog) and dialog.get_title() == "发送给 Scallion？"
                             if cloud else isinstance(dialog, Gtk.MessageDialog))
            if approved_type and dialog.get_mapped():
                observed.append(True)
                dialog.response(answer)
                return GLib.SOURCE_REMOVE
        return GLib.SOURCE_CONTINUE
    source = GLib.timeout_add(20, respond)
    try:
        callback()
    finally:
        if not observed:
            GLib.source_remove(source)
    assert observed, "confirmation dialog absent"


assert ui.desktop_ai_target() == "本机模型"  # No account service or live model is accessed.
sampler.phase = "home-build"
before = memory()
start = time.monotonic()
window = ui.Workbench(app, library)
constructed = time.monotonic()
hidden_editor_at_home = window.content.get_child_by_name("edit") is not None
if SIDE == "candidate":
    assert not hidden_editor_at_home
else:
    assert hidden_editor_at_home
draws = []
def first_draw(*_):
    if not draws:
        draws.append(time.monotonic())
    return False
window.connect("draw", first_draw)
window.show_all()
window.present()
wait(lambda: window.get_mapped() and bool(draws))
first_frame_ms = round((draws[0]-start)*1000, 3)
wait(lambda: not window._history_busy and len(window.documents.get_children()) == 2)
settle()
home_widgets = dict(search=window.query, send=window.send_button, chat=window.chat,
                    **{"new_" + kind: button for kind, button in window.new_buttons.items()})
home_geometry = geometry(window, home_widgets)
home_frame = frame(window, "home")
assert window.chat_panel.get_parent() == window.home_chat and not window.attach.get_visible()
assert window.query.get_accessible().get_name() == "搜索草稿标题"
assert window.chat.get_accessible().get_name() == "给 本机模型 发送消息"
assert not window.dirty()
for module in ("workbench.documents", "workbench.office", "workbench.readback", "workbench.export"):
    assert module not in sys.modules
home_nodes = sum(1 for _ in tree(window))
sampler.phase = "home-idle"
home_memory = steady()
checkpoint("home-ready", home_editor_constructed=hidden_editor_at_home, home_widget_count=home_nodes,
           home_memory=home_memory, home_geometry=home_geometry, home_frame_sha256=home_frame)

# Each independent process covers a first real entry: search and Return, format
# button, or a synthetic, explicitly offline assistant create response.
sampler.phase = "editor-first"
opened = time.monotonic()
if CASE == "search":
    accel(window, "<Control>k")
    assert window.get_focus() == window.query
    window.query.set_text(seed["title"])
    window.query.emit("activate")
elif CASE == "new":
    window.new_buttons["docx"].clicked()
else:
    requests = []
    def decide(text, context, history):
        requests.append(context)
        return dict(action="create", kind="docx", title="AI 合成草稿", data=blank("docx"), reply="合成结果")
    ui.decide = decide
    window.chat.set_text("创建一份合成草稿")
    window.send_button.clicked()
wait(lambda: window.content.get_visible_child_name() == "edit" and
     window.editor_title.get_mapped() and not window.waiting)
wait(lambda: bool(window.record))
editor_ms = round((time.monotonic() - opened)*1000, 3)
assert window.chat_panel.get_parent() == window.right_chat and not window.attach.get_active()
assert window.editor_title.get_accessible().get_name() == "文档标题"
assert window.editor.get_accessible().get_name() == "草稿内容"
if CASE == "search":
    assert window.record["id"] == seed["id"]
    assert window.draft_views.get_visible_child_name() == "preview"
elif CASE == "new":
    assert window.get_focus() == window.editor_title
    assert window.record["kind"] == "docx" and window.draft_views.get_visible_child_name() == "draft"
else:
    assert requests == [None] and window.record["title"] == "AI 合成草稿"
    assert "合成结果" in ui.get_text(window.transcript)
# Observe the same visible draft view regardless of which entry opened it.
window.focus_body()
settle()
editor_widgets = dict(title=window.editor_title, editor=window.editor,
                      manual=window.manual_btn, send=window.send_button, chat=window.chat)
editor_geometry = geometry(window, editor_widgets)
if REPEAT:
    # Workload repetitions stop after the time-critical first document. The
    # first pair in each scenario still exercises the full regression suite.
    assert CASE == "search" and VIEW in ("normal", "large-text")
    sampler.result()
    checkpoint("repeat", passed=True, pair=REPEAT, first_draw_ms=first_frame_ms,
               first_editor_visible_ms=editor_ms, home_memory=home_memory,
               home_geometry=home_geometry, editor_geometry=editor_geometry,
               home_frame_sha256=home_frame, home_widget_count=home_nodes)
    window.destroy()
    raise SystemExit(0)
editor_frame = frame(window, "editor")
sampler.phase = "editor-idle"
editor_memory = steady()
checkpoint("editor-ready", first_editor_visible_ms=editor_ms, editor_memory=editor_memory,
           editor_geometry=editor_geometry, editor_frame_sha256=editor_frame)
sampler.phase = "draft-regression"
editor = window.content.get_child_by_name("edit")
assert editor is not None
active_id = window.record["id"]
window.editor_title.set_text("已编辑合成标题")
window.editor.get_buffer().set_text("# 合成标题\n可回读的本地正文")
assert window.dirty()
modal(Gtk.ResponseType.NO, window.show_home)
assert window.content.get_visible_child_name() == "edit" and window.dirty()
accel(window, "<Control>s")
assert not window.dirty() and library.get(active_id)["title"] == "已编辑合成标题"
assert "可回读的本地正文" in as_text("docx", library.get(active_id)["data"])
window.attach.set_active(True)
window.show_home()
assert window.content.get_visible_child_name() == "home" and not window.attach.get_active()
assert window.chat_panel.get_parent() == window.home_chat
window.open(active_id)
assert window.record["id"] == active_id and window.editor_title.get_text() == "已编辑合成标题"
assert window.content.get_child_by_name("edit") is editor and not window.attach.get_active()
window.show_home()
window.query.set_text("")
window.reload_history()
wait(lambda: not window._history_busy and window.query.get_text() == "")
for kind, button in window.new_buttons.items():
    button.clicked()
    assert window.record["kind"] == kind and window.content.get_child_by_name("edit") is editor
    assert window.editor_title.is_focus() and ui.get_text(window.editor) == as_text(kind, blank(kind))
    window.template_button.clicked()
    assert window.dirty()
    accel(window, "<Control>s")
    assert not window.dirty()
    window.draft_views.set_visible_child_name("preview")
    assert window.preview.get_children()
    window.show_home()
wait(lambda: not window._history_busy)
sampler.phase = "home-after-edit"
home_after = steady()
checkpoint("draft-regression-complete", home_after_memory=home_after)
sampler.phase = "local-account-regression"
window.destroy()
settle(.08)

# A fresh home can still open the actual local-file desk without touching
# the draft editor or changing files. Separately exercise account revision
# handling with synthetic account-state responses, never a real broker.
second = ui.Workbench(app, library)
second.show_all()
second.present()
wait(second.get_mapped)
second.file_desk()
wait(second.desk.get_mapped)
if SIDE == "candidate":
    assert second.content.get_child_by_name("edit") is None
second.desk.destroy()
second.destroy()
ui.desktop_ai_target = lambda: "Scallion"
account = ["a" * 64, "合成账户"]
ui.account_state = lambda: tuple(account)
third = ui.Workbench(app, library)
third.show_all()
third.present()
wait(lambda: third.account_ready and third.account_revision == account[0])
assert third.account_label.get_text() == account[1]
third.tell("assistant", "合成历史")
third.show_record(library.get(active_id))
third.attach.set_active(True)
account[0] = "b" * 64
third.check_account()
wait(lambda: third.account_revision == account[0])
assert not third.history and not third.attach.get_active()
# The normal confirmation path must be reached before any request, and
# cancellation leaves the transcript and request state unchanged.
third.chat.set_text("合成确认")
seen = []
ui.request = lambda *args, **kwargs: seen.append("unexpected")
modal(Gtk.ResponseType.CANCEL, third.send, cloud=True)
assert not seen and not third.waiting
third.destroy()
assert stat.S_IMODE(library.db.stat().st_mode) == 0o600

peaks = sampler.result()
assert all(peaks[phase]["sample_count"] >= 5 for phase in ("home-idle", "editor-idle", "home-after-edit"))
result = dict(passed=True, stage="finished", source_side=SIDE, case=CASE, view=VIEW, import_ms=imported_ms,
              construct_ms=round((constructed-start)*1000, 3), first_draw_ms=first_frame_ms,
              first_editor_visible_ms=editor_ms, home_editor_constructed=hidden_editor_at_home,
              home_widget_count=home_nodes, pre_window_memory=before,
              home_memory=home_memory, editor_memory=editor_memory, home_after_memory=home_after,
              home_geometry=home_geometry, editor_geometry=editor_geometry,
              home_frame_sha256=home_frame, editor_frame_sha256=editor_frame,
              sampled_peaks=peaks,
              checks=["keyboard", "accessible-names", "saved-draft", "cancel-dirty-leave",
                      "four-formats", "file-desk", "account-revision", "cancel-consent"] +
                     (["assistant-create"] if CASE == "ai" else []))
OUT.write_text(json.dumps(result, indent=2) + "\n")
print(OUT.name, result["home_memory"])
