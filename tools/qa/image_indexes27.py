"""Confirm the exact Debian security index and installed versions in unpacked ISO."""
from email.utils import parsedate_to_datetime
import hashlib
import json
from pathlib import Path
import re
import subprocess
import time


def get_releases(folder, now):
    file_map={}
    for path in sorted(folder.glob('*_InRelease')):
        raw=path.read_bytes()
        if b'Origin: Debian\n' not in raw:
            continue
        fields=dict(re.findall('^(Date|Valid-Until|Suite|Codename|Architectures): (.+)$',
                               raw.decode('utf-8'),re.M))
        name=fields['Codename']
        if name not in ('trixie','trixie-updates','trixie-security'):
            continue
        if name in file_map or 'amd64' not in fields['Architectures'].split():
            raise ValueError('unexpected Debian index set')
        subprocess.run(['gpgv','--keyring','/usr/share/keyrings/debian-archive-keyring.gpg',path],
                       stdout=subprocess.DEVNULL,check=True,timeout=15)
        date=int(parsedate_to_datetime(fields['Date']).timestamp())
        expires=int(parsedate_to_datetime(fields['Valid-Until']).timestamp()) if fields.get('Valid-Until') else None
        if date>now+600 or (name!='trixie' and (not expires or expires<=now)):
            raise ValueError('unexpected or expired release date for '+name)
        file_map[name]=dict(date=date,valid_until=expires,filename=path.name,
                            sha256=hashlib.sha256(raw).hexdigest(),verified=True)
    if set(file_map)!={'trixie','trixie-updates','trixie-security'}:
        raise ValueError('incomplete Debian indexes')
    return file_map


def report():
    import apt
    now=int(time.time())
    releases=get_releases(Path('/var/lib/apt/lists'),now)
    cache=apt.Cache(memonly=True)
    try:
        pending=[]
        count=0
        for pkg in cache:
            if not pkg.is_installed:
                continue
            count+=1
            if not pkg.is_upgradable or not pkg.candidate:
                continue
            security=any(origin.trusted and (origin.archive or '').endswith('-security')
                         for origin in pkg.candidate.origins)
            pending.append(dict(package=pkg.name,installed=pkg.installed.version,
                                candidate=pkg.candidate.version,security=security))
        return dict(scope="unpacked-squashfs",checked_at=now,installed=count,indexes=releases,
                    upgradable=pending,security_candidates=sum(1 for entry in pending if entry['security']))
    finally:
        cache.close()


if __name__=='__main__':
    print(json.dumps(report(),sort_keys=True,indent=2))
