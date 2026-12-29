"""Verified normal GUI dialog actions on the disposable synthetic desktop only."""
import hashlib
import os
import re
import tempfile
from pathlib import Path

import gi
gi.require_version('Atspi', '2.0')
from gi.repository import Atspi, GLib
from PIL import Image
from Xlib import error


from dialog_rules import SETUP_PACKAGES, button_name, decision, normalized, reviewed_local_dialog


def window_title(conn, wid):
    window = conn.create_resource_object('window', wid)
    try:
        prop = window.get_full_property(conn.intern_atom('_NET_WM_NAME'), conn.intern_atom('UTF8_STRING'))
    except (TypeError, ValueError, RuntimeError, error.XError):
        prop = None
    if prop and prop.value:
        try:
            return bytes(prop.value).decode('utf-8', errors='strict')
        except (UnicodeError, TypeError, ValueError):
            pass
    try:
        return str(window.get_wm_name() or '')
    except error.XError:
        return ''


def descendants(root, limit=256):
    pending = [root]
    count = 0
    while pending and count < limit:
        node = pending.pop(0)
        if not node:
            continue
        count += 1
        yield node
        pending.extend(node.get_child_at_index(i) for i in range(min(32, node.get_child_count())))


def accessible_dialog(pid, title, package):
    """Read only the exact app/dialog's visible accessibility semantics."""
    try:
        desktop = Atspi.get_desktop(0)
        if desktop is None:
            return None
        scopes = []
        for index in range(min(64, desktop.get_child_count())):
            app = desktop.get_child_at_index(index)
            if not app or app.get_process_id() != pid:
                continue
            for node in descendants(app):
                if (node.get_role() in {Atspi.Role.DIALOG, Atspi.Role.FRAME, Atspi.Role.ALERT}
                        and node.get_state_set().contains(Atspi.StateType.SHOWING)
                        and normalized(node.get_name()) == normalized(title)):
                    scopes.append(node)
        if len(scopes) != 1:
            return None
        texts = []
        buttons = []
        for node in descendants(scopes[0]):
            states = node.get_state_set()
            if not states.contains(Atspi.StateType.SHOWING) or node.get_role() == Atspi.Role.PASSWORD_TEXT:
                continue
            role = node.get_role()
            name = node.get_name() or ''
            if role == Atspi.Role.PUSH_BUTTON:
                if states.contains(Atspi.StateType.SENSITIVE):
                    buttons.append((button_name(name), node))
            elif role in {Atspi.Role.LABEL, Atspi.Role.PARAGRAPH, Atspi.Role.TEXT, Atspi.Role.ENTRY}:
                editable = role == Atspi.Role.ENTRY or states.contains(Atspi.StateType.EDITABLE)
                iface = node.get_text_iface()
                if editable:
                    # Do not inspect arbitrary account or private fields.
                    # The exact synthetic note path is an explicit exception.
                    if package == 'noblenote' and iface is not None and 0 < iface.get_character_count() <= 256:
                        path = iface.get_text(0, iface.get_character_count())
                        if path == '/home/catalogfixture/nobleNote':
                            texts.append(path)
                else:
                    texts.append(name)
                    if iface is not None and 0 < iface.get_character_count() <= 4096:
                        texts.append(iface.get_text(0, iface.get_character_count()))
        return ' '.join(texts), buttons
    except (AttributeError, GLib.Error, TypeError, ValueError, RuntimeError):
        return None


def screenshot_dialog(box, target, run):
    with tempfile.TemporaryDirectory(prefix='catalog-dialog-') as directory:
        screen = Path(directory) / 'screen.png'
        if run(['scrot', str(screen)]).returncode != 0:
            return False
        with Image.open(screen) as image:
            x, y = box['x'], box['y']
            image.crop((x, y, x+box['width'], y+box['height'])).save(target)
    return True


def ocr_dialog(target, run, mode=11):
    with tempfile.TemporaryDirectory(prefix='catalog-ocr-') as directory:
        enlarged = Path(directory) / 'enlarged.png'
        with Image.open(target) as image:
            image.resize((image.width*2, image.height*2), getattr(Image, 'Resampling', Image).BICUBIC).save(enlarged)
        output = run(['tesseract', str(enlarged), 'stdout', '-l', 'chi_sim+eng' if mode == 11 else 'eng+chi_sim', '--psm', str(mode), 'tsv'], 20)
    if output.returncode != 0:
        return '', []
    words = []
    lines = {}
    for line in output.stdout.splitlines():
        fields = line.split('\t', 11)
        if len(fields) == 12 and fields[0] == '5' and fields[11].strip():
            word = (button_name(fields[11]), fields[11], tuple(map(int, fields[6:10])))
            words.append(word)
            lines.setdefault(tuple(fields[1:5]), []).append(word)
    # Multiword buttons and localized labels split by OCR are represented by
    # their bounded adjacent-word union; no hardcoded screen coordinates.
    candidates = list(words)
    for row in lines.values():
        for start in range(len(row)):
            for end in range(start+2, min(start+6, len(row)+1)):
                window = row[start:end]
                bounds = [entry[2] for entry in window]
                if any(right[0] - (left[0]+left[2]) > max(left[3], right[3])*2
                       for left, right in zip(bounds, bounds[1:])):
                    continue
                x = min(entry[0] for entry in bounds)
                y = min(entry[1] for entry in bounds)
                width = max(entry[0]+entry[2] for entry in bounds)-x
                height = max(entry[1]+entry[3] for entry in bounds)-y
                text = ' '.join(entry[1] for entry in window)
                candidates.append((button_name(text), text, (x, y, width, height)))
    return ' '.join(word[1] for word in words), candidates


def focus(wid, run):
    run(['wmctrl', '-ia', hex(wid)])
    return run(['xdotool', 'getactivewindow']).stdout.strip() == str(wid)


def exact_reviewed_action(package, phase, conn, wid, target, title, box, geometry, run):
    # Never apply a screenshot-specific proof to another scale or changed
    # visual content. The caller already verified exact window process ownership.
    if os.environ.get('GDK_SCALE') != '1' or os.environ.get('QT_SCALE_FACTOR') != '1':
        return None
    with Image.open(target) as image:
        size = image.size
        digest = hashlib.sha256(image.convert('RGB').tobytes()).hexdigest()
    action = reviewed_local_dialog(package, phase, title, size, digest)
    if not action or not focus(wid, run) or window_title(conn, wid) != title or geometry(wid) != box:
        return None
    with tempfile.TemporaryDirectory(prefix='catalog-reviewed-dialog-') as directory:
        current = Path(directory) / 'current.png'
        if not screenshot_dialog(box, current, run):
            return None
        with Image.open(current) as image:
            if image.size != size or hashlib.sha256(image.convert('RGB').tobytes()).hexdigest() != digest:
                return None
    reason, point = action
    if run(['xdotool', 'mousemove', '--sync', str(box['x']+point[0]), str(box['y']+point[1]),
            'click', '1']).returncode:
        return None
    return {'action': reason, 'method': 'exact manually reviewed synthetic dialog crop',
            'reviewed_rgb_sha256': digest, 'screenshot_sha256': hashlib.sha256(target.read_bytes()).hexdigest(),
            'no_account_or_license_accepted': True}


def perform_dialog_action(package, phase, conn, wid, pid, target, geometry, run):
    """Act only on explicit semantic matches in the package-owned dialog."""
    if phase == 'setup' and package not in SETUP_PACKAGES:
        return None
    if not focus(wid, run):
        return None
    box = geometry(wid)
    if not box['fits_screen'] or not screenshot_dialog(box, target, run):
        return None
    title = window_title(conn, wid)
    accessible = accessible_dialog(pid, title, package)
    if accessible:
        text, buttons = accessible
        action = decision(package, phase, title, text, [name for name, _ in buttons])
        if action:
            reason, allowed = action
            matching = [node for name, node in buttons if name in allowed]
            if len(matching) == 1 and focus(wid, run):
                try:
                    iface = matching[0].get_action_iface()
                    if iface and iface.get_n_actions() == 1 and iface.do_action(0):
                        return {'action': reason, 'method': 'AT-SPI verified button action',
                                'screenshot_sha256': hashlib.sha256(target.read_bytes()).hexdigest(),
                                'no_account_or_license_accepted': True}
                except (AttributeError, GLib.Error, TypeError, RuntimeError):
                    pass
    for mode in (11, 6):
        text, words = ocr_dialog(target, run, mode)
        action = decision(package, phase, title, text, [word[0] for word in words])
        if not action:
            continue
        reason, allowed = action
        # OCR may segment localized keyboard accelerators in different ways.
        # Only accept a unique lower-half button label whose spans intersect.
        matching = [word for word in words if word[0] in allowed and word[2][1] >= box['height']]
        if not matching:
            continue
        first = matching[0][2]
        if any(min(first[0]+first[2], bounds[0]+bounds[2]) <= max(first[0], bounds[0])
               or min(first[1]+first[3], bounds[1]+bounds[3]) <= max(first[1], bounds[1])
               for _, _, bounds in matching[1:]):
            continue
        if not focus(wid, run) or window_title(conn, wid) != title or geometry(wid) != box:
            return None
        left, top, width, height = min((entry[2] for entry in matching), key=lambda entry: entry[2]*entry[3])
        x, y = box['x'] + (left + width//2)//2, box['y'] + (top + height//2)//2
        if run(['xdotool', 'mousemove', '--sync', str(x), str(y), 'click', '1']).returncode:
            return None
        return {'action': reason, 'method': 'verified enlarged OCR button action', 'ocr_segmentation': mode,
                'screenshot_sha256': hashlib.sha256(target.read_bytes()).hexdigest(),
                'no_account_or_license_accepted': True}
    return exact_reviewed_action(package, phase, conn, wid, target, title, box, geometry, run)
