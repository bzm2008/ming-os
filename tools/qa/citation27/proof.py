"""Bounded shared report vocabulary. No free-form guest text or raw files."""
import hashlib
import io
import re
import zipfile
from xml.etree import ElementTree

from fixture import EXCLUDED, QUOTE, SOURCE, TITLE

STAGES = ('installed', 'https', 'selection', 'toolbar', 'sidebar', 'review', 'handoff',
          'tea', 'choose', 'create', 'write', 'readback', 'open', 'writer', 'edit', 'cleanup', 'passed')
FLAGS = ('ordinary_offline_before', 'ordinary_offline_after', 'extension_active', 'https_served',
         'selected_exact', 'user_gesture', 'no_early_document', 'no_early_handoff',
         'review_before_transfer', 'tea_preview', 'path_selected', 'create_once', 'write_once',
         'digest_matches', 'exclusive_docx', 'local_extract', 'canaries_excluded', 'writer_open',
         'protected_copy_changed', 'original_unchanged', 'profile_removed')
PICTURES = ('selection', 'review', 'tea', 'create', 'write', 'writer')
HASHES = ('extension', 'sentinel', 'document', 'edited', *PICTURES)
EDIT = 'cedarverified'
FAILURES = ('TimeoutError', 'RuntimeError', 'CalledProcessError', 'Error', 'TimeoutExpired',
            'FileNotFoundError', 'AssertionError', 'AttributeError', 'DBusException', 'TypeError',
            'UnicodeDecodeError', 'OverflowError', 'ValueError', 'IndexError', 'PermissionError', 'other')
# Untrusted labels, extracted text, exceptions, paths, process IDs, and UI trees
# must never be serialized. Both ends enforce the same finite vocabulary.
EVENTS = ('toolbar_pressed', 'preview_found', 'preview_pressed', 'transfer_found', 'review_title',
          'review_source', 'review_quote', 'review_canary', 'review_verified', 'transfer_pressed',
          'sidebar_heading', 'sidebar_selection_empty', 'sidebar_sensitive', 'sidebar_unavailable',
          'sidebar_unreadable', 'sidebar_changed', 'sidebar_ready', 'sidebar_delivered',
          'sidebar_native_error', 'sidebar_rejected', 'sidebar_diagnostic_unavailable',
          'text_type_error', 'text_unavailable', 'text_interface', 'text_name_only',
          'tea_window', 'save_found', 'save_pressed', 'chooser_found', 'chooser_submitted',
          'create_window', 'create_verified', 'create_pressed', 'write_window', 'write_verified',
          'write_pressed', 'editor_pressed', 'writer_window', 'writer_saved',
          'create_operation', 'create_scope', 'create_deny', 'create_identity', 'create_allow',
          'write_operation', 'write_scope', 'write_deny', 'write_identity', 'write_allow',
          'write_prefix', 'write_size', 'destination_exists', 'destination_verified', 'audit_verified',
          'digest_verified', 'copy_verified')
CONTROLS = ('extensions', 'toolbar', 'preview', 'transfer', 'save', 'create', 'write', 'editor', 'format')
ACTIONS = ('hidden', 'offscreen', 'no_geometry', 'scroll', 'focus', 'unstable',
           'visible', 'pointer', 'keyboard', 'unreachable', 'changed', 'lost_focus')
EVENTS += tuple(control+'_'+action for control in CONTROLS for action in ACTIONS)


def locate(control, window, button, showing):
    # Use actual client bounds, not screen resolution, to avoid clicking the
    # shell or a different scroll pane below a short browser window.
    left, top, width, height = window
    bx, by, bw, bh = button
    if not (0 < bw <= width and 0 < bh <= height):
        return 'no_geometry'
    x, y = bx + bw//2, by + bh//2
    xmin, ymin = max(0, left), max(0, top)
    xmax, ymax = min(1280, left+width), min(800, top+height)
    if control in ('preview', 'transfer'):
        # The frozen profile has a left sidebar below the toolbar. Never
        # click into the adjacent website or into browser chrome.
        xmax = min(xmax, left+300)
        ymin = max(ymin, top+210)
    if not (xmin+3 <= x < xmax-3 and ymin+3 <= y < ymax-3):
        return 'offscreen'
    return (x,y) if showing else 'hidden'


def accessible_text(node, api, mark):
    # Accessible and the Text interface both expose get_text in PyGObject.
    # Dispatch through the interface and use the exact bounded character count.
    # Only used on static, non-editable labels inside the synthetic review.
    name = node.get_name() or ''
    try:
        interface = node.get_text_iface()
        count = interface.get_character_count() if interface else 0
        if 0 < count <= 512:
            value = api.Text.get_text(interface, 0, count)
            if isinstance(value, str) and value:
                mark('text_interface')
                return value if not name or name == value else name+' '+value
    except TypeError:
        mark('text_type_error')
    except (AttributeError, UnicodeError, ValueError, OverflowError):
        mark('text_unavailable')
    if name:
        mark('text_name_only')
    return name


def digest(data):
    return hashlib.sha256(data).hexdigest()


def check(value):
    if not value:
        raise RuntimeError('invalid result')


def document(data, edited=False):
    check(0 < len(data) <= 350000)
    with zipfile.ZipFile(io.BytesIO(data)) as container:
        infos = container.infolist()
        check(len(infos) < 96 and len(set(container.namelist())) == len(infos)
              and sum(i.file_size for i in infos) < 8*1024**2)
        for item in infos:
            body = container.read(item)
            check(not any(word.encode() in body for word in EXCLUDED) and b'<!DOCTYPE' not in body)
        root = ElementTree.fromstring(container.read('word/document.xml'))
        lines = [''.join(t.text or '' for t in p.findall('.//{*}t')) for p in root.findall('.//{*}p')]
    check(QUOTE in lines and TITLE in lines and SOURCE in lines and '要点 · 本机原句提取' in lines
          and '1. ALPINE paths open at noon.' in lines and '选区原文' in lines
          and not any(word in ''.join(lines) for word in EXCLUDED)
          and (EDIT in ''.join(lines).lower()) == edited)


def validate(data, sha):
    check(type(data) == dict and set(data) <= {'schema', 'passed', 'source_commit', 'product', 'phase',
          'failure', 'line', 'interaction', 'events', *FLAGS, *HASHES}
          and data.get('schema') == 1 and data.get('source_commit') == sha
          and data.get('product') == 'MingQAWorkspace' and data.get('phase') in STAGES
          and type(data.get('passed')) == bool)
    check(all(key not in data or type(data[key]) == bool for key in FLAGS))
    check(all(key not in data or (type(data[key]) == str and re.fullmatch('[a-f0-9]{64}', data[key]))
              for key in HASHES))
    check(data.get('failure') in (None, *FAILURES))
    events = data.get('events', [])
    check(type(events) == list and len(events) <= len(EVENTS)
          and all(type(event) == str and event in EVENTS for event in events)
          and len(events) == len(set(events)))
    check(type(data.get('line', 0)) == int and 0 <= data.get('line', 0) < 2000)
    check(data.get('interaction') in (None, 'atspi', 'keyboard', 'pointer'))
    if data['passed']:
        check(data['phase'] == 'passed' and 'failure' not in data and 'line' not in data
              and all(key in events for key in ('preview_found', 'preview_pressed', 'transfer_found',
                  'review_verified', 'transfer_pressed', 'create_verified', 'write_verified', 'writer_saved'))
              and 'create_pointer' in events and 'write_pointer' in events
              and all(any(control+'_'+kind in events for kind in ('pointer', 'keyboard'))
                      for control in ('toolbar', 'preview', 'transfer', 'create', 'write', 'save', 'editor'))
              and data.get('interaction') and all(data.get(key) is True for key in FLAGS)
              and all(key in data for key in HASHES) and data['document'] != data['edited'])
