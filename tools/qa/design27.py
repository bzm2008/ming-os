"""Verify the approved 15 reference renders. Run from a checkout, no GUI needed."""
import hashlib
import json
from pathlib import Path
import struct
import sys

BASE = Path(__file__).resolve().parents[2] / 'docs/design/ming27/references.json'


def check(directory):
    refs = json.loads(BASE.read_text())
    if len(refs) != 15 or len({r['name'] for r in refs}) != 15:
        raise ValueError('expected 15 distinct reference views')
    for ref in refs:
        path = directory / ref['name']
        data = path.read_bytes()
        if (not data.startswith(b'\x89PNG\r\n\x1a\n') or
                struct.unpack('>II', data[16:24]) != (2160, 1350) or
                hashlib.sha256(data).hexdigest() != ref['sha256']):
            raise ValueError('reference mismatch: ' + path.name)
        print('OK', ref['name'], ref['label'])


if __name__ == '__main__':
    check(Path(sys.argv[1]))
