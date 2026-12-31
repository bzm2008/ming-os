"""A synthetic, offline Blender model witness for the exact 27.0.1 app trial."""
import csv
import hashlib
import io
import os
from pathlib import Path
import re
import stat
import subprocess
import tempfile
import time

MODEL = Path('/home/mingtester/catalog-qa-model.blend')
BINARY = Path('/usr/bin/blender')
HEADER = re.compile(rb'BLENDER[-_][vV]403')
OBJECT = 'MingQAWitness'
CREATION = (
    'bpy.ops.mesh.primitive_cube_add(size=2.5,location=(2.25,0,0)); '
    f'bpy.context.object.name={OBJECT!r}; '
    f'bpy.ops.wm.save_as_mainfile(filepath={str(MODEL)!r},compress=False,check_existing=False)'
)
VERIFY = (
    'import bpy; '
    f'obj=bpy.data.objects[{OBJECT!r}]; '
    'assert obj.type=="MESH" and len(obj.data.vertices)==8 and len(obj.data.polygons)==6; '
    'assert tuple(obj.location)==(2.25,0.0,0.0) and tuple(obj.dimensions)==(2.5,2.5,2.5); '
    'print("MING_BLENDER_MODEL_OK")'
)


def need(condition, label):
    if not condition:
        raise RuntimeError(label)


def blend_file(path, uid):
    need(path.parent.resolve() == path.parent and path.resolve() == path and path.is_file(), 'blender-model')
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(fd, 'rb') as f:
        meta = os.fstat(f.fileno())
        need(stat.S_ISREG(meta.st_mode) and meta.st_uid == uid and meta.st_nlink == 1
             and not meta.st_mode & 0o077 and 16384 <= meta.st_size <= 16*1024**2, 'blender-model')
        raw = f.read(16*1024**2 + 1)
        need(len(raw) == meta.st_size and HEADER.fullmatch(raw[:12]), 'blender-model')
        return {'bytes': len(raw), 'sha256': hashlib.sha256(raw).hexdigest()}


def no_consent(text):
    return re.search(r'\b(license|licence|agreement|terms|privacy|login|payment|consent)\b',
                     text, re.I) is None


def setup_continue(text):
    words = ' '.join(text.casefold().split())
    # The audited Debian package already fixes the Blender version. When
    # the tiny splash version is unreadable, require two extra controls.
    return (all(x in words for x in ('quick setup', 'language', 'keymap', 'continue'))
            and ('4.3.2' in words or all(x in words for x in ('theme', 'mouse select')))
            and no_consent(words))


def viewport_ready(text, named=False):
    words = ' '.join(text.casefold().split())
    return (no_consent(words) and not setup_continue(words)
            and 'python console' not in words
            and all(x in words for x in ('layout', 'object mode', 'collection'))
            and (not named or re.search(r'\bmingqawitness\b', words) is not None))


def screen():
    with tempfile.TemporaryDirectory(prefix='ming-qa-blender-frame-') as tmp:
        snap = Path(tmp) / 'desktop.png'
        subprocess.run(['/usr/bin/scrot', str(snap)], check=True, timeout=4, stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL)
        text = subprocess.check_output(['/usr/bin/tesseract', str(snap), 'stdout', '--psm', '11', 'tsv'],
                                       timeout=8, stderr=subprocess.DEVNULL, universal_newlines=True)
    return [r for r in csv.DictReader(io.StringIO(text), delimiter='\t') if r.get('text')]


def draw_model(window, active):
    # No supplied script, path, content, vendor UI or network. Only operate the
    # exact, focused normal X11 window from this verified installed package.
    need(Path.home() == MODEL.parent and not os.path.lexists(MODEL) and active(), 'blender-focus')
    clicked_setup = False
    ready = False
    deadline = time.monotonic() + 45
    while time.monotonic() < deadline:
        rows = screen()
        spotted = ' '.join(r['text'] for r in rows)
        need(active(), 'blender-focus')
        if setup_continue(spotted):
            found = [r for r in rows if r['text'].strip().casefold() == 'continue']
            if not clicked_setup and len(found) == 1:
                r = found[0]
                x, y = int(r['left']) + int(r['width']) // 2, int(r['top']) + int(r['height']) // 2
                need(500 <= x <= 800 and 480 <= y <= 690, 'blender-setup')
                subprocess.run(['/usr/bin/xdotool', 'mousemove', str(x), str(y), 'click', '1'],
                               check=True, timeout=5)
                clicked_setup = True
                time.sleep(1)
                need(active(), 'blender-focus')
                subprocess.run(['/usr/bin/xdotool', 'key', 'Escape'], check=True, timeout=5)
            time.sleep(.4)
            continue
        if viewport_ready(spotted):
            ready = True
            break
        time.sleep(.5)
    need(ready and active(), 'blender-view-initial')
    # A second ordinary splash can be dismissed without accepting anything.
    subprocess.run(['/usr/bin/xdotool', 'key', 'Escape'], check=True, timeout=5)
    need(active(), 'blender-focus')
    subprocess.run(['/usr/bin/xdotool', 'mousemove', '--window', str(window), '250', '265',
                    'key', '--clearmodifiers', 'shift+F4'], check=True, timeout=5)
    time.sleep(1)
    need(active(), 'blender-focus')
    out = ' '.join(r['text'] for r in screen()).casefold()
    need(active() and 'python' in out and 'console' in out, 'blender-console')
    subprocess.run(['/usr/bin/xdotool', 'type', '--clearmodifiers', '--delay', '3', CREATION],
                   check=True, timeout=8)
    need(active(), 'blender-focus')
    subprocess.run(['/usr/bin/xdotool', 'key', 'Return'], check=True, timeout=5)
    end = time.monotonic() + 14
    while not MODEL.is_file() and time.monotonic() < end:
        time.sleep(.2)
    need(active() and MODEL.is_file() and MODEL.resolve() == MODEL, 'blender-model')
    # Preserve private mode and capture the visible 3D view, not just a
    # console/process/waiting window. No change to the file bytes is made.
    MODEL.chmod(0o600)
    result = blend_file(MODEL, os.getuid())
    subprocess.run(['/usr/bin/xdotool', 'key', '--clearmodifiers', 'shift+F5'], check=True, timeout=5)
    deadline = time.monotonic() + 9
    while time.monotonic() < deadline:
        need(active(), 'blender-focus')
        if viewport_ready(' '.join(row['text'] for row in screen()), named=True) and active():
            return result
        time.sleep(.25)
    raise RuntimeError('blender-view-return')


def reopen_model(owned):
    need(str(BINARY) in owned and BINARY.resolve() == BINARY and BINARY.is_file()
         and BINARY.stat().st_uid == 0 and not BINARY.stat().st_mode & 0o022, 'blender-binary')
    before = blend_file(MODEL, os.getuid())
    output = subprocess.run([str(BINARY), '--background', '--factory-startup', '--disable-autoexec', str(MODEL),
                             '-t', '1', '--python-exit-code', '39', '--python-expr', VERIFY],
                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=28, check=False)
    need(output.returncode == 0 and output.stdout.splitlines().count(b'MING_BLENDER_MODEL_OK') == 1
         and blend_file(MODEL, os.getuid()) == before, 'blender-reopen')
    return before
