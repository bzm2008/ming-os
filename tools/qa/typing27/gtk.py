"""Synthetic editor and explicit privacy-offer fixture in the installed GTK session."""
import json
import os
from pathlib import Path
import runpy
import sys

def main():
    guard = runpy.run_path('/usr/local/lib/ming-qa-typing/typing_guest.py')
    guard['identity'](sys.argv[1])
    guard['check'](guard['session_ready']())
    root = Path(sys.argv[2])
    guard['check'](root == Path('/home/mingtester/.cache/ming-typing-vm/gtk')
                   and root.resolve() == root and root.stat().st_uid == os.getuid())
    import gi
    gi.require_version('Gtk', '4.0')
    from gi.repository import Gdk, GLib, Gtk
    Gtk.init()
    loop = GLib.MainLoop()
    window = Gtk.Window(title='MingTyping-GTK', default_width=580, default_height=300)
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=22)
    for side in ('top', 'start', 'end', 'bottom'):
        getattr(box, 'set_margin_' + side)(24)
    box.append(Gtk.Label(label='MING TYPING GTK'))
    editor = Gtk.Entry()
    editor.set_placeholder_text('Synthetic document')
    box.append(editor)
    marker = Gtk.Button(label='Publish synthetic marked content')
    box.append(marker)
    published = False
    plain_published = 0
    # A separate explicit plain copy action is a diagnostic control only.
    # The installed desktop acceptance still requires ordinary Ctrl+C.
    def plain_copy(_controller, keyval, _keycode, modifiers):
        nonlocal plain_published
        required = Gdk.ModifierType.CONTROL_MASK | Gdk.ModifierType.SHIFT_MASK
        if keyval not in (Gdk.KEY_c,Gdk.KEY_C) or modifiers & required != required:
            return False
        bounds = editor.get_selection_bounds()
        if len(bounds) < 2:
            return False
        start,end = bounds[-2:]
        if start == end:
            return False
        value = editor.get_text()[min(start,end):max(start,end)]
        clip = window.get_clipboard()
        provider = Gdk.ContentProvider.new_for_bytes('text/plain;charset=utf-8',GLib.Bytes.new(value.encode()))
        if clip.set_content(provider):
            Gdk.Display.get_default().sync()
            plain_published += 1
        return True

    key = Gtk.EventControllerKey()
    key.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
    key.connect('key-pressed',plain_copy)
    editor.add_controller(key)

    def publish(_):
        nonlocal published
        clip = window.get_clipboard()
        normal = Gdk.ContentProvider.new_for_bytes('text/plain;charset=utf-8', GLib.Bytes.new(b'MIME VIOLET'))
        hint = Gdk.ContentProvider.new_for_bytes('application/x-ming-private-fixture', GLib.Bytes.new(b'fixture'))
        published = bool(clip.set_content(Gdk.ContentProvider.new_union([normal, hint])))

    marker.connect('clicked', publish)
    window.connect('close-request', lambda *_: (loop.quit(), False)[1])
    window.set_child(box)
    window.present()
    editor.grab_focus()

    def save():
        focus = window.get_focus()
        focused = focus is not None and (focus == editor or focus.is_ancestor(editor))
        data = dict(text=editor.get_text(),focused=focused,mime_published=published,plain_published=plain_published)
        path = root / 'state.tmp'
        path.write_text(json.dumps(data))
        path.replace(root / 'state.json')
        return True

    GLib.timeout_add(80, save)
    loop.run()

if __name__ == '__main__':
    main()
