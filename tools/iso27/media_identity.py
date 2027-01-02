"""Remove exclusively Debian's generated bootstrap pair in a disposable image tree."""
import os
from pathlib import Path
import re
import stat

KEY = 'etc/ssl/private/ssl-cert-snakeoil.key'
CERT = 'etc/ssl/certs/ssl-cert-snakeoil.pem'
UNIT = 'ming-local-certificate.service'


def check(condition):
    if not condition:
        raise ValueError('unexpected SSL bootstrap or image directories')


def generated(root):
    """Return path names only. Never open, output or fingerprint a private key."""
    check(root.is_absolute() and root.resolve(strict=True) == root)
    key, cert = root/KEY, root/CERT
    for folder in (key.parent, cert.parent):
        check(folder.resolve(strict=True) == folder and folder.is_dir())
        check(not folder.stat().st_mode & 0o022)
    present = [os.path.lexists(path) for path in (key, cert)]
    check(present[0] == present[1])
    if not present[0]:
        return []
    for path in (key, cert):
        info = path.lstat()
        check(stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid()
              and info.st_nlink == 1 and info.st_size > 0)
    check(stat.S_IMODE(key.lstat().st_mode) in (0o600, 0o640))
    names = []
    for path in cert.parent.iterdir():
        if path.is_symlink() and os.readlink(path) == cert.name:
            check(re.fullmatch(r'[a-f0-9]{8}\.[0-9]+', path.name))
            names.append(path)
    return names + [key, cert]


def sanitize():
    # Do not accept CLI or environment paths, nor an installed system.
    base = Path('/target')
    check(Path('/.dockerenv').is_file() and Path.cwd() == Path('/src') and os.geteuid()==0)
    check(os.environ.get('MING_ISO_PROFILE') in ('beta-candidate', 'release-candidate')
          and (base/'tmp/ming-build/iso27/.building').is_file()
          and (base/'usr/sbin/policy-rc.d').is_file()
          and not (base/'etc/ming-os-build.json').exists()
          and not (base/'etc/ming-ota-slot').exists())
    check((base/'usr/lib/systemd/system'/UNIT).read_bytes() == (Path('tools/iso27')/UNIT).read_bytes())
    paths = generated(base)
    for name in paths:
        name.unlink()
    check(not generated(base) and not any((base/KEY).parent.iterdir()))
    print('Disposable TLS pair removed:', bool(paths), 'remaining private entries: 0')


if __name__ == '__main__':
    sanitize()
