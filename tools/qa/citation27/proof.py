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
          'failure', 'line', 'interaction', *FLAGS, *HASHES}
          and data.get('schema') == 1 and data.get('source_commit') == sha
          and data.get('product') == 'MingQAWorkspace' and data.get('phase') in STAGES
          and type(data.get('passed')) == bool)
    check(all(key not in data or type(data[key]) == bool for key in FLAGS))
    check(all(key not in data or (type(data[key]) == str and re.fullmatch('[a-f0-9]{64}', data[key]))
              for key in HASHES))
    check(data.get('failure') in (None, 'TimeoutError', 'RuntimeError', 'CalledProcessError', 'Error',
          'TimeoutExpired', 'FileNotFoundError', 'AssertionError', 'AttributeError', 'DBusException', 'other'))
    check(type(data.get('line', 0)) == int and 0 <= data.get('line', 0) < 2000)
    check(data.get('interaction') in (None, 'atspi', 'keyboard'))
    if data['passed']:
        check(data['phase'] == 'passed' and 'failure' not in data and 'line' not in data
              and data.get('interaction') and all(data.get(key) is True for key in FLAGS)
              and all(key in data for key in HASHES) and data['document'] != data['edited'])
