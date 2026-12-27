#!/usr/bin/env python3
"""Non-root Xvfb tests of production rejection and a separate focus fixture.

The production WM sees no trusted executable in this test. The non-installed
fixture substitutes its test parent's PID at link time only, retaining the
actual XRes peer query and dialog/visibility/grab checks. No passwords, PAM,
Polkit requests, desktop state, keyboard injection or permanent services.
"""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time


def exercise(binary, fixture):
    from Xlib import display, X, protocol
    d = display.Display()
    root = d.screen().root
    atom = d.intern_atom
    home = Path.home()
    log = home / 'wm.log'
    with log.open('wb') as output:
        wm = subprocess.Popen([binary], stdout=output, stderr=subprocess.STDOUT)

    def prop(w, name):
        p = w.get_full_property(atom(name), X.AnyPropertyType)
        return list(p.value) if p else []

    def active(win):
        return prop(root, '_NET_ACTIVE_WINDOW') == [win.id]

    def focus():
        value = d.get_input_focus().focus
        return getattr(value, 'id', value)

    def held(win):
        return active(win) and focus() == win.id

    def wait(why, check):
        end = time.monotonic() + 3
        while time.monotonic() < end and wm.poll() is None:
            if check():
                return
            time.sleep(.02)
        raise RuntimeError((why, focus(), prop(root, '_NET_ACTIVE_WINDOW'),
                            log.read_text(errors='replace')[-1300:]))

    def create(pretend=False, pid=None, take_focus=False, csd=False, normal=False):
        win = root.create_window(200, 180, 420, 250, 0, X.CopyFromParent, background_pixel=0x228866)
        win.change_property(atom('_NET_WM_NAME'), atom('UTF8_STRING'), 8,
                            ('认证' if pretend else 'Ordinary').encode())
        win.set_wm_class(*(('lxpolkit', 'Lxpolkit') if pretend else ('ordinary', 'Ordinary')))
        if pretend:
            win.change_property(atom('_NET_WM_WINDOW_TYPE'), atom('ATOM'), 32,
                                [atom('_NET_WM_WINDOW_TYPE_NORMAL' if normal else '_NET_WM_WINDOW_TYPE_DIALOG')])
        if pid:
            win.change_property(atom('_NET_WM_PID'), atom('CARDINAL'), 32, [pid])
        if take_focus:
            win.set_wm_protocols([atom('WM_TAKE_FOCUS')])
        if csd:
            win.change_property(atom('_GTK_FRAME_EXTENTS'), atom('CARDINAL'), 32, [0]*4)
        win.map()
        d.sync()
        wait('client map', lambda: win.id in prop(root, '_NET_CLIENT_LIST') and
             win.get_attributes().map_state == X.IsViewable)
        return win

    def destroy(win):
        wid = win.id
        win.destroy()
        d.sync()
        wait('client cleanup', lambda: wid not in prop(root, '_NET_CLIENT_LIST'))

    def stays(win):
        time.sleep(.14)
        assert held(win), (focus(), win.id)

    def activate(win):
        event = protocol.event.ClientMessage(window=win, client_type=atom('_NET_ACTIVE_WINDOW'),
                                             data=(32, [2, 0, 0, 0, 0]))
        root.send_event(event, event_mask=X.SubstructureRedirectMask | X.SubstructureNotifyMask)
        d.flush()
        wait('test user restored focus', lambda: held(win))

    def take(win):
        d.sync()
        while d.pending_events():
            ev = d.next_event()
            if (ev.type == X.ClientMessage and ev.window.id == win.id
                    and ev.client_type == atom('WM_PROTOCOLS')
                    and ev.data[1][0] == atom('WM_TAKE_FOCUS')):
                return True
        return False

    def empty_desktop():
        return prop(root, '_NET_ACTIVE_WINDOW') in ([], [X.NONE])

    def first_prompt():
        # D03 owner receipt: real root XID, no managed foreground, NORMAL
        # agent with WM_TAKE_FOCUS. Do not synthesize any key or credential.
        root.set_input_focus(X.RevertToPointerRoot, X.CurrentTime)
        d.sync()
        assert empty_desktop() and focus() == root.id and root.id not in (X.NONE, X.PointerRoot)
        win = create(True, os.getpid(), take_focus=True, normal=True)
        wait('idle desktop WM_TAKE_FOCUS', lambda: take(win))
        assert active(win) and focus() == root.id
        win.set_input_focus(X.RevertToParent, X.CurrentTime)
        d.sync()
        wait('first agent accepted focus', lambda: held(win))
        destroy(win)
        wait('returned to empty desktop', empty_desktop)

        # The same idle-root case with a foreign grab must not get a handoff.
        root.set_input_focus(X.RevertToPointerRoot, X.CurrentTime)
        code = root.grab_keyboard(False, X.GrabModeAsync, X.GrabModeAsync, X.CurrentTime)
        assert getattr(code, 'status', code) == X.GrabSuccess
        blocked = create(True, os.getpid(), take_focus=True, normal=True)
        time.sleep(.15)
        assert empty_desktop() and focus() == root.id and not take(blocked)
        d.ungrab_keyboard(X.CurrentTime)
        d.sync()
        time.sleep(.12)
        assert empty_desktop() and not take(blocked)
        destroy(blocked)

        # Even with no active managed window, an OR owner remains in control.
        # Destroy it with RevertToNone to verify that None is not root.
        overlay = root.create_window(0, 0, 1280, 800, 0, X.CopyFromParent,
                                     override_redirect=True, background_pixel=0x154245)
        overlay.map()
        overlay.set_input_focus(X.RevertToNone, X.CurrentTime)
        d.sync()
        for owner in (overlay.id, X.NONE):
            assert empty_desktop() and focus() == owner
            blocked = create(True, os.getpid(), take_focus=True, normal=True)
            time.sleep(.15)
            assert empty_desktop() and focus() == owner and not take(blocked)
            destroy(blocked)
            if owner == overlay.id:
                overlay.destroy()
                d.sync()
        root.set_input_focus(X.RevertToPointerRoot, X.CurrentTime)
        d.sync()
        print('idle real root agent handoff OK, foreign grab, OR and None refused', flush=True)

    try:
        wait('startup', lambda: prop(root, '_NET_WORKAREA'))
        if fixture:
            first_prompt()
        app = create()
        wait('initial client focus', lambda: held(app))
        for other in [create(), create(True), create(True, os.getpid()+100000)]:
            stays(app)
            destroy(other)
        print('ordinary client, forged class/title and forged PID refused', flush=True)
        if not fixture:
            impostor = create(True, os.getpid())
            stays(app)
            destroy(impostor)
            assert b'verified local authentication dialog' not in log.read_bytes()
            print('production executable rejects same-user peer with matching XRes and claimed PID', flush=True)
            return

        # A real root XID is insufficient if there is an active client.
        root.set_input_focus(X.RevertToPointerRoot, X.CurrentTime)
        d.sync()
        blocked = create(True, os.getpid(), take_focus=True, normal=True)
        time.sleep(.15)
        assert active(app) and focus() == root.id and not take(blocked)
        destroy(blocked)
        activate(app)
        print('real root with active client refused', flush=True)

        # A different managed window has taken real X keyboard focus since
        # the WM last published its active client. Do not override its choice.
        chosen = create()
        chosen.set_input_focus(X.RevertToParent, X.CurrentTime)
        d.sync()
        assert active(app) and focus() == chosen.id
        blocked = create(True, os.getpid(), take_focus=True, normal=True)
        time.sleep(.15)
        assert active(app) and focus() == chosen.id and not take(blocked)
        destroy(blocked)
        activate(app)
        destroy(chosen)
        print('independently changed keyboard focus preserved', flush=True)

        target = create(True, os.getpid())
        wait('verified initial focus', lambda: held(target))
        # Dismissing an active prompt must release focus even if GTK keeps
        # the top-level object for a later authentication request.
        target.unmap()
        d.sync()
        wait('active dialog returned focus on dismissal', lambda: held(app))
        target.map()
        d.sync()
        wait('visible again after dismissal', lambda: held(target))
        time.sleep(.55)  # outside the WM's adaptive reparent observation window
        activate(app)
        # An already visible synthetic notification cannot trigger a new focus request.
        fake = protocol.event.MapNotify(event=root, window=target, override=False)
        root.send_event(fake, event_mask=X.SubstructureNotifyMask)
        d.sync()
        stays(app)
        target.unmap()
        d.sync()
        wait('unmap', lambda: target.get_attributes().map_state == X.IsUnmapped)
        target.map()
        d.sync()
        wait('managed remap', lambda: held(target))
        destroy(target)
        wait('return focus', lambda: held(app))
        print('XRes local PID, initial focus, no synthetic replay, managed remap and return OK', flush=True)

        # The WM must ask a globally active client to focus itself, as GTK does.
        gtk = create(True, os.getpid(), take_focus=True, csd=True)

        wait('WM_TAKE_FOCUS', lambda: take(gtk))
        assert active(gtk) and focus() == app.id
        gtk.set_input_focus(X.RevertToParent, X.CurrentTime)
        d.sync()
        wait('client accepted focus', lambda: held(gtk))
        destroy(gtk)
        wait('focus after GTK', lambda: held(app))
        print('GTK-like WM_TAKE_FOCUS handoff respected', flush=True)

        # No identity-based override while another client has the keyboard.
        result = app.grab_keyboard(False, X.GrabModeAsync, X.GrabModeAsync, X.CurrentTime)
        assert getattr(result, 'status', result) == X.GrabSuccess
        blocked = create(True, os.getpid())
        stays(app)
        second = display.Display()
        check = second.screen().root.grab_keyboard(False, X.GrabModeAsync, X.GrabModeAsync, X.CurrentTime)
        assert getattr(check, 'status', check) == X.AlreadyGrabbed
        second.close()
        d.ungrab_keyboard(X.CurrentTime)
        d.sync()
        stays(app)
        destroy(blocked)
        print('foreign keyboard grab preserved, no delayed focus', flush=True)

        # Real lock uses both an override-redirect surface and keyboard grab.
        # Exercise the independent focus guard as well, without a grab.
        for grab in (False, True):
            cover = root.create_window(0, 0, 1280, 800, 0, X.CopyFromParent,
                                       override_redirect=True, background_pixel=0x154245)
            cover.map()
            cover.set_input_focus(X.RevertToParent, X.CurrentTime)
            if grab:
                code = cover.grab_keyboard(False, X.GrabModeAsync, X.GrabModeAsync, X.CurrentTime)
                assert getattr(code, 'status', code) == X.GrabSuccess
            d.sync()
            wait('cover focus', lambda: focus() == cover.id)
            prompt = create(True, os.getpid())
            time.sleep(.18)
            assert focus() == cover.id and active(app)
            stack = [w.id for w in root.query_tree().children]
            assert stack.index(cover.id) > stack.index(prompt.query_tree().parent.id)
            pixel = int.from_bytes(root.get_image(270, 246, 1, 1, X.ZPixmap, 0xffffff).data[:3], 'little')
            assert pixel == 0x154245, hex(pixel)
            destroy(prompt)
            if grab:
                d.ungrab_keyboard(X.CurrentTime)
            cover.destroy()
            d.sync()
            activate(app)
        print('lock-like cover retained focus, keyboard and visible pixels', flush=True)
    finally:
        wm.terminate()
        wm.wait(timeout=5)
        d.close()


if __name__ == '__main__':
    assert os.getuid() != 0 and len(sys.argv) == 2
    binary = Path(sys.argv[1]).resolve(strict=True)
    fixture = (binary.parent / 'tests' / 'agent-focus-fixture').resolve(strict=True)
    for candidate in (binary, fixture):
        with tempfile.TemporaryDirectory(prefix='ming-agent-focus-') as home:
            env = dict(os.environ, HOME=home, XDG_CONFIG_HOME=home, XDG_RUNTIME_DIR=home)
            for key in ('DISPLAY', 'WAYLAND_DISPLAY', 'XAUTHORITY', 'DBUS_SESSION_BUS_ADDRESS'):
                env.pop(key, None)
            subprocess.run(['xvfb-run', '-a', '-s', '-screen 0 1280x800x24 -nolisten tcp',
                            sys.executable, '-B', '-c',
                            'import runpy,sys; runpy.run_path(sys.argv[1])["exercise"](sys.argv[2],sys.argv[3]=="yes")',
                            __file__, str(candidate), 'yes' if candidate == fixture else 'no'],
                           env=env, timeout=35, check=True)
