#!/usr/bin/env python3
"""Stage only entries in the checked test manifest, excluding build byproducts."""
import argparse
import hashlib
from pathlib import Path
import re
import stat

MANIFEST='SHA256SUMS'
ROW=re.compile(r'([0-9a-f]{64})  ([A-Za-z0-9][A-Za-z0-9_.-]*)')

def regular(path):
    if not stat.S_ISREG(path.lstat().st_mode):
        raise ValueError(f'not a regular fixture file: {path.name}')
    return path.read_bytes()

def stage(src, dst):
    manifest=regular(src/MANIFEST)
    contents={}
    for line in manifest.decode('ascii').splitlines():
        m=ROW.fullmatch(line)
        if not m:
            raise ValueError('malformed fixture digest row')
        expected,name=m.groups()
        if name in contents or name==MANIFEST:
            raise ValueError(f'duplicate or reserved fixture filename: {name}')
        data=regular(src/name)
        if hashlib.sha256(data).hexdigest()!=expected:
            raise ValueError(f'fixture digest mismatch: {name}')
        contents[name]=data
    if not {'run.sh','run-installed-workload.py'}<=contents.keys():
        raise ValueError('fixture entry point missing')
    dst.mkdir()
    for name,data in (contents|{MANIFEST:manifest}).items():
        with (dst/name).open('xb') as f:
            f.write(data)
    return len(contents)

if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('source',type=Path)
    p.add_argument('fresh_stage',type=Path)
    a=p.parse_args()
    try:
        print(f'Verified and staged {stage(a.source,a.fresh_stage)} allowlisted fixture entries.')
    except (ValueError,OSError) as exc:
        p.exit(1,f'Cannot prepare installed fixture: {exc}\n')
