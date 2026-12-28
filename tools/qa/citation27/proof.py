"""Bounded shared report vocabulary. No free-form guest text or raw files."""
import hashlib
import io
import re
import zipfile
from xml.etree import ElementTree

from fixture import EXCLUDED, QUOTE, SOURCE, TITLE

# Fixed RC2 source a7f9e8b49d0be2a2066ae8d1f707f8657c6efc17. Launchers are the
# literal LAUNCH / WRAPPER heredocs of the two candidate packaging scripts.
PINNED = {
    '/usr/lib/mozilla/native-messaging-hosts/os.ming.browser.json':
        'ca66c66fd5606b1324cec06a42036b79542b483728c381b5348ef1765e94e394',
    '/usr/lib/ming-os/ming-browser-host':
        '05831aa41a7f02689180b14b9c793ccefeae019d8ababfafd97ff989280d9b0a',
    '/usr/bin/ming-tea':
        '094c82cbc0305b358ae66dc24433cfef734f35d0240957d3c782d2e6059624fa',
    '/usr/lib/ming-tea/app-chat/main.mjs':
        '5eefa439f0016080732af35b6c3764cd96ea10c72aa49c07adce1bc2dbea9602',
    '/usr/lib/ming-tea/app-chat/workflow-view.mjs':
        '3430400ab6f0dc5f7562d0b58bbad0f61d22a7208cae6c39a7a12d8328801690',
    '/usr/lib/ming-tea/lib/workflow.mjs':
        'c1fd67a9d7ffb1c6080f1809fceeb854876f9e9b01adf9d503ed51dbb56d1a06',
    '/usr/lib/ming-tea/lib/workflow-policy.py':
        'a83e7117b04c5084cdc8a75a03847311541cd6924e3b22ceccf6ff0fe3bdd58e',
    '/usr/local/lib/ming-os/ming-sentinel':
        '40f8fbc0b097fdbd487842e7ede4771cc0f0ca636c2f45128ffde52c2d1d5dea',
    '/usr/lib/systemd/user/ming-sentinel.service':
        'db8109787d0248bcc898e21b9b899a3a658d476a17d45df84aaf25b9828cfc85',
    '/usr/share/dbus-1/services/os.ming.Sentinel1.service':
        '2b5bd9522e51424edf3ea599054f90bf0d709ed43b19848cd4896172a7baf149',
    '/usr/bin/papyrus-workbench':
        '671a39f1c0554d423dcb5a9ce5eb98de6d8147776dda76ea1f36e6ea06c557d5',
    '/usr/share/ming-papyrus/workbench/__main__.py':
        'a3ef441ca1d504eac998df7fc5e450768999d31e8892b8a315d1614239a51535',
    '/usr/share/ming-papyrus/workbench/documents.py':
        'dbb4758ee84bbb04281790bd3459cf4e095647785e65606fb1251f377adbd20f',
}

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
          'digest_verified', 'copy_verified', 'installed_pins', 'empty_profiles',
          'browser_profile', 'tea_candidate', 'tea_runtime', 'tea_started', 'tea_argv', 'tea_argv_flat',
          'tea_argv_rejected', 'tea_home', 'tea_home_missing', 'tea_home_rejected', 'tea_state',
          'tea_lock', 'tea_lock_mismatch', 'tea_identity', 'tea_ocr', 'chooser_candidate',
          'chooser_native', 'chooser_portal', 'sentinel_candidate', 'sentinel_executable',
          'sentinel_bus_owner', 'writer_candidate', 'writer_runtime', 'writer_home',
          'writer_home_rejected', 'writer_profile', 'writer_identity', 'writer_copy')
EVENTS += ('writer_popup_pid','writer_popup_owner','writer_popup_shape','writer_popup_verified',
           'writer_popup_absent','writer_pointer_moved','writer_popup_type','writer_popup_client')
EVENTS += ('writer_format_visual_pair','writer_format_ambiguous','writer_format_hover_confirmed')
EVENTS += ('watch_transition','watch_unknown','watch_complete_nul')
EVENTS += ('watch_bound_input','watch_reordered','watch_complete_flat','watch_profile_pending','watch_actor_verified')
EVENTS += ('watch_ready','watch_candidate','watch_timeout','watch_error','watch_exact',
           'watch_home','watch_wrong_home','watch_missed_argv','watch_memfd','watch_pidfd',
           'watch_epoch','watch_continuity','watch_replaced','tea_title_reordered','tea_title_short',
           'tea_title_main','tea_title_blank','tea_title_unknown','tea_title_extra','tea_title_unexpected',
           'tea_title_rewrite','tea_screenshot','tea_wait_ocr','chooser_typed','chooser_gone',
           'chooser_still_open','sentinel_create_audited','sentinel_write_audited',
           'writer_save_requested','writer_format_dialog','writer_format_accepted','writer_saved_copy',
           'writer_stable_window','writer_focus_restore','writer_popup_pending','writer_popup_closed','tea_action_rechecked')
EVENTS += ('writer_ready','writer_focus','writer_selection','writer_title','writer_title_missing',
           'writer_typed','writer_marker','writer_marker_missing','writer_initial_frame',
           'writer_unmodified','writer_new_bytes','writer_partial_zip','writer_xml_incomplete',
           'writer_content_valid','writer_reopened','writer_styles','writer_original_verified',
           'writer_foreign_focus','writer_other_modal','writer_format_control','writer_same_window',
           'writer_saved_stable','writer_post_save_frame','writer_edited_frame','writer_checked_disk')
EVENTS += tuple(op+'_'+event for op in ('create','write') for event in (
    'focused', 'focus_wait', 'unmapped', 'black', 'frame', 'window_coords', 'screen_coords',
    'buttons_missing', 'buttons_visible', 'labels_drawn', 'hover', 'obscured', 'stable',
    'geometry_retry', 'identity_retry', 'content_changed', 'window_replaced', 'closed'))
EVENTS += ('writer_save_icon','writer_save_hover','writer_save_pointer','writer_save_verified',
           'writer_save_dirty','writer_save_clean','writer_save_pending','writer_save_overlay',
           'writer_format_translation','writer_format_zh','writer_format_en','writer_format_odf',
           'writer_format_exact','writer_format_multiple','writer_format_unrecognized',
           'writer_format_screen','writer_format_window','writer_format_checked','writer_format_modal_frame',
           'writer_modal_seen','writer_format_no_text','writer_format_no_geometry')
EVENTS += tuple(kind+'_'+key for kind in ('writer','writerformat') for key in
                ('unmapped','focused','focus_wait','geometry_retry','hover','obscured','black','frame'))
EVENTS += tuple(f'pin_mismatch_{i:02d}' for i in range(1,len(PINNED)+1))
CONTROLS = ('extensions', 'toolbar', 'preview', 'transfer', 'save', 'create', 'write', 'editor', 'format')
ACTIONS = ('hidden', 'offscreen', 'no_geometry', 'scroll', 'focus', 'unstable',
           'visible', 'pointer', 'keyboard', 'unreachable', 'changed', 'lost_focus')
EVENTS += tuple(control+'_'+action for control in CONTROLS for action in ACTIONS)


def session_home(raw):
    # Kernel snapshots may no longer expose HOME after runtime initialization.
    # An unexpected or duplicate HOME/XDG value always fails closed.
    home = b'/home/mingtester'
    expected = {b'HOME':home, b'XDG_CONFIG_HOME':home+b'/.config',
                b'XDG_DATA_HOME':home+b'/.local/share', b'XDG_STATE_HOME':home+b'/.local/state',
                b'XDG_CACHE_HOME':home+b'/.cache'}
    found = set()
    for item in raw.split(b'\0'):
        key, _, value = item.partition(b'=')
        if key in expected:
            if value != expected[key] or key in found:
                return 'rejected'
            found.add(key)
    return 'verified' if b'HOME' in found else 'missing'


ELECTRON_ARGV = (b'/usr/lib/ming-tea/app-editor/node_modules/electron/dist/electron',
                 b'/usr/lib/ming-tea/app-chat', b'--ming-citation-stdin')


def citation_command(raw):
    if raw == b'\0'.join(ELECTRON_ARGV)+b'\0':
        return 'tea_argv'
    if raw.rstrip(b'\0') == b' '.join(ELECTRON_ARGV):
        return 'tea_argv_flat'
    return 'tea_argv_rejected'


def runtime_title(raw):
    # A display title is never proof of launch. These forms are considered
    # only AFTER the exact exec vector and the original pidfd were captured.
    exe, app, flag = ELECTRON_ARGV
    title = raw.rstrip(b'\0')
    if title in (b' '.join((exe,flag,app)), b'\0'.join((exe,flag,app))):
        return 'tea_title_reordered'
    if title in (b'electron '+flag+b' '+app, b'electron '+app+b' '+flag):
        return 'tea_title_short'
    if title in (exe, b'electron', b'Ming Tea', b'ming-agent-chat'):
        return 'tea_title_main'
    if not title:
        return 'tea_title_blank'
    if app in title and flag in title:
        return 'tea_title_extra'
    if exe in title:
        return 'tea_title_unexpected'
    return 'tea_title_unknown'


def observed_start(raw,home,private_input):
    # The installed process can normalize its display vector before a VM
    # timeslice. Require exact absolute paths, one flag, and the freshly
    # opened, same-UID anonymous input channel for this distinct observation.
    # An application title (even an allowed later title) is never enough.
    if home == 'rejected':
        return ()
    command = citation_command(raw)
    if command == 'tea_argv' and home == 'verified':
        return ('watch_exact','tea_argv','watch_home')
    if not private_input or home not in ('verified','missing'):
        return ()
    if runtime_title(raw) == 'tea_title_reordered':
        form = 'watch_reordered'
    elif command == 'tea_argv_flat':
        form = 'watch_complete_flat'
    elif command == 'tea_argv' and home == 'missing':
        # All three original arguments were read. The next kernel read
        # saw a cleared HOME block. Require the anonymous input and a
        # later same-UID SingletonLock like the two normalized variants.
        form = 'watch_complete_nul'
    else:
        return ()
    return ('watch_bound_input',form,'watch_home' if home=='verified' else 'watch_profile_pending')


def launch_proven(events):
    seq=set(events)
    if 'watch_complete_nul' in seq and 'watch_profile_pending' not in seq:
        return False
    if 'watch_exact' in seq or 'tea_argv' in seq:
        return {'watch_exact','tea_argv','watch_home'}<=seq and not seq.intersection(
            {'watch_reordered','watch_bound_input','watch_complete_flat','watch_complete_nul','watch_profile_pending'})
    return ({'watch_bound_input','watch_memfd','watch_actor_verified','tea_lock','tea_state'}<=seq
            and len(seq.intersection({'watch_reordered','watch_complete_flat','watch_complete_nul'}))==1
            and len(seq.intersection({'watch_home','watch_profile_pending'}))==1
            and not seq.intersection({'tea_home_rejected','watch_wrong_home','watch_missed_argv'}))


def permitted_title(raw):
    return (citation_command(raw) != 'tea_argv_rejected'
            or runtime_title(raw) in ('tea_title_reordered', 'tea_title_short', 'tea_title_main'))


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


def painted(image):
    gray = image.convert('L')
    lo, hi = gray.getextrema()
    return hi-lo >= 48 and sum(gray.histogram()[lo+24:hi+1]) >= 80


def approval_target(image, deny, allow):
    # These are two independently named controls from the focused Sentinel.
    # Reject wrong transforms, missing glyphs, clipping, overlap or reversal.
    width, height = image.size
    dx, dy, dw, dh = deny
    ax, ay, aw, ah = allow
    if not (abs(dy+dh//2-ay-ah//2) <= 5 and dx+dw <= ax and ax-dx-dw <= 48):
        return None
    for x,y,w,h in (deny, allow):
        if not (32 <= w <= 160 and 18 <= h <= 72 and 0 <= x and x+w <= width
                and height*.68 < y+h/2 and y+h <= height):
            return None
        # Ignore button edges and any focus ring. Both glyph interiors
        # must actually be rendered at the measured coordinates.
        text = image.crop((x+w//6,y+h//5,x+w-w//6,y+h-h//5)).convert('L')
        lo, hi = text.getextrema()
        mid = (lo+hi)//2
        hist = text.histogram()
        if hi-lo < 45 or min(sum(hist[:mid]),sum(hist[mid:])) < 14:
            return None
    return ax+aw//2, ay+ah//2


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
    expected = [TITLE, '要点 · 本机原句提取', '1. ALPINE paths open at noon.',
                '2. Preserve this quotation.', '选区原文', QUOTE, '来源', TITLE, SOURCE]
    check(not any(word in ''.join(lines) for word in EXCLUDED))
    # Compare complete paragraph text across arbitrary run boundaries. An
    # edit is permitted only at the start of the first title, exactly once.
    if edited:
        check(len(lines) == len(expected) and lines[0][:len(EDIT)].casefold() == EDIT)
        lines[0] = lines[0][len(EDIT):]
    check(lines == expected)
    return lines


def reopen_work(raw,mark):
    from docx import Document
    # Parse the persisted package again with a distinct OOXML reader.
    # Preserve title and level-one heading roles, even after run splitting.
    expected = document(raw, edited=True)
    package = Document(io.BytesIO(raw))
    paras = package.paragraphs
    text = [p.text for p in paras]
    check(text and text[0][:len(EDIT)].casefold() == EDIT)
    text[0] = text[0][len(EDIT):]
    check(text == expected)
    mark('writer_reopened')
    for number in (0,1,4,6):
        style = paras[number].style
        check(style is not None)
        allowed = {'title','标题'} if number == 0 else {'heading1','标题1'}
        check(any(value.replace(' ','').casefold() in allowed for value in (style.style_id,style.name)))
    mark('writer_styles')


def writer_save_icon(image):
    # Identify the real, modified-document Save control. The D04 theme's
    # floppy is a 20-pixel purple outline with a white top recess, a solid
    # middle band, and a red changed-state badge on its lower right.
    if image.width < 480 or image.height < 200:
        return None
    source = image.convert('RGB').crop((65,24,164,80))
    def purple(x,y):
        r,g,b = source.getpixel((x,y))
        return r > g+35 and b > g+45 and abs(r-b) < 23
    def red(x,y):
        r,g,b = source.getpixel((x,y))
        return r > g+65 and r > b+65 and r > 180
    found = []
    for y in range(34):
        for x in range(77):
            if not purple(x,y) or purple(x-1,y) or purple(x,y-1):
                continue
            if (all(purple(x+i,y) and purple(x+i,y+9) for i in range(20))
                    and all(purple(x+1,y+j) and purple(x+18,y+j) for j in range(1,8))
                    and not any(purple(x+i,y+4) for i in range(5,15))
                    and sum(red(x+i,y+j) for j in range(13,22) for i in range(13,22)) >= 34):
                found.append((65+x+9,24+y+9))
    return found[0] if len(found) == 1 else None


def format_caption(caption):
    return re.sub(r'[(（][A-Za-z][)）]$', '',
                  re.sub(r'[ _~&\u200e\u200f\u2066-\u2069]', '', caption)).replace('–','-').replace('—','-')


def word_format_button(caption, translated=()):
    # The zh-CN Writer dialog on the RC2 media names the format itself
    # “Word 2010–365 文档”. Only accept a full, affirmative label. The ODF
    # action and the checkbox in the same dialog are never input targets.
    text = format_caption(caption)
    if text in {format_caption(t) for t in translated}:
        return True
    return bool(re.fullmatch(r'(?:使用(?:Microsoft)?Word(?:2007|2010)-365(?:文档)?格式|'
                             r'Use(?:Microsoft)?Word(?:2007|2010)-365(?:Document)?Format)', text))


def writer_popup_rect(pointer, rect):
    # Geometry is expressed relative to the verified Editor, independent
    # of its desktop origin. The title and both captions still have to be
    # re-observed on the pixels *after* the pointer reaches this client.
    x,y=pointer
    ox,oy,width,height=rect
    return (530<=width<=540 and 220<=height<=256
            and abs(x-ox-311)<=4 and abs(oy+height-y-31)<=4
            and ox>=0 and oy>=0)


def writer_format_pair(image, centers=(), previous=None):
    """Disambiguate a dialog drawn *inside* Writer, never a system approval.

    The WINDOW origin reported by AT-SPI can belong to the embedded modal
    while SCREEN belongs to the full Writer client. In the RC2 zh-CN
    fixture the header and both labels have the following monochrome
    signatures, independently confirmed in runs 52151036482/52193939779.
    Require one translated button pair, never assume the default response.
    """
    from PIL import ImageChops
    if not (520 <= image.width <= 1280 and 220 <= image.height <= 800):
        return None
    gray=image.convert('L')
    mask=gray.point([255 if i < 145 else 0 for i in range(256)])
    # The native warning is horizontally centered in its own top-level
    # client or inside the editor. Search y rather than assuming a desktop
    # position. Hover feedback may change only the affirmative button fill.
    matches=[]
    for x in range(image.width//2-99,image.width//2-90):
        for y in range(image.height-195):
            if mask.getpixel((x+5,y+5))==0 and mask.getpixel((x+12,y+11))==0:
                continue
            if digest(mask.crop((x,y,x+102,y+24)).tobytes())!='5520723a5efd63226a92a15d224e6b26b52394759bd2d6f09ada96c79dcf2f12':
                continue
            if digest(mask.crop((x+13,y+166,x+107,y+187)).tobytes())!='d0a411ad1aecb8142b5ea8aa916a3780b562dc2706fb616a737598818c762b5d':
                continue
            rect=(x+145,y+166,x+331,y+187)
            word=mask.crop(rect)
            # Inside the button, left of the characters. The cursor cannot
            # cover a glyph when we check the same two labels after hover.
            point=(x+139,y+176)
            if not any(abs(cx-(x+237))<=8 and abs(cy-(y+176))<=8 for cx,cy in centers):
                continue
            if previous is None:
                if digest(word.tobytes())!='0bd90c1476592642b23ee537b57a58fea051f5f76a846dff29f76133663f6a72':
                    continue
            else:
                if point!=previous[0] or word.size!=previous[1].size:
                    continue
                changed=ImageChops.difference(word,previous[1]).histogram()[255]
                if changed>42 or not 560<=word.histogram()[255]<=652:
                    continue
            matches.append((point,word))
    return matches[0] if len(matches)==1 else None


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
        if 'writer_popup_verified' in events:
            check({'writer_popup_pid','writer_popup_owner','writer_popup_shape',
                   'writer_format_visual_pair','writer_format_hover_confirmed',
                   'writer_format_checked','writer_format_accepted'}<=set(events))
        if 'writer_format_ambiguous' in events:
            check({'writer_format_visual_pair','writer_format_hover_confirmed'}<=set(events))
        if 'writer_modal_seen' in events and 'writer_format_odf' in events:
            check({'writer_format_exact','writer_format_control',
                   'writer_format_checked','writer_format_accepted'} <= set(events))
        check(data['phase'] == 'passed' and 'failure' not in data and 'line' not in data
              and all(key in events for key in ('preview_found', 'preview_pressed', 'transfer_found',
                  'review_verified', 'transfer_pressed', 'create_verified', 'write_verified', 'writer_saved'))
              and all(key in events for key in ('writer_focus','writer_title','writer_typed',
                  'writer_marker','writer_save_requested','writer_new_bytes','writer_content_valid',
                  'writer_reopened','writer_styles','writer_original_verified','writer_saved_stable',
                  'writer_post_save_frame','writer_stable_window','writer_popup_closed','writer_checked_disk','writer_save_icon',
                  'writer_save_hover','writer_save_verified','writer_save_pointer'))
              and not any(evt.startswith('pin_mismatch_') for evt in events)
              and all(op+'_'+tag in events for op in ('create','write') for tag in
                      ('identity','focused','frame','scope','deny','allow','verified','buttons_visible',
                       'labels_drawn','hover','stable','pointer','pressed','closed'))
              and all(op+'_window_coords' in events or op+'_screen_coords' in events for op in ('create','write'))
              and all(k in events for k in ('installed_pins','empty_profiles','browser_profile',
                  'tea_identity','tea_started','tea_runtime','tea_state','tea_ocr',
                  'sentinel_bus_owner','writer_home','writer_identity','writer_copy'))
              and launch_proven(events)
              and all(tag in events for tag in ('watch_ready','watch_pidfd',
                  'watch_epoch','watch_continuity','tea_lock','tea_action_rechecked'))
              and not set(events).intersection({'watch_replaced','watch_wrong_home','watch_error',
                  'watch_timeout','watch_missed_argv','tea_title_unknown','tea_title_blank',
                  'tea_title_extra','tea_title_unexpected'})
              and ('tea_home' in events or ('tea_home_missing' in events and 'tea_lock' in events))
              and not set(events).intersection({'tea_argv_rejected','tea_home_rejected',
                                               'tea_lock_mismatch','writer_home_rejected'})
              and all(any(control+'_'+kind in events for kind in ('pointer', 'keyboard'))
                      for control in ('toolbar', 'preview', 'transfer', 'create', 'write', 'save', 'editor'))
              and data.get('interaction') and all(data.get(key) is True for key in FLAGS)
              and all(key in data for key in HASHES) and data['document'] != data['edited'])
