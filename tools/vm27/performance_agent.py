"""Numeric counters for a single offline, installed RC3 QA session only."""
import json
import os
from pathlib import Path
import pwd
import re
import sys
import time


HOME = Path('/home/mingtester')
DMI = Path('/sys/class/dmi/id')
LOG = HOME / '.cache/ming-qa-performance.jsonl'


def permitted(*, candidate_latency=False):
    uid = os.getuid()
    if (sys.platform != 'linux' or not sys.flags.isolated or uid < 1000 or os.geteuid() != uid
            or os.environ.get('HOME') != str(HOME) or pwd.getpwuid(uid).pw_name != 'mingtester'
            or (DMI / 'sys_vendor').read_text().strip() != 'QEMU'
            or (DMI / 'product_name').read_text().strip() != 'MingQAPerformance'
            or set(os.listdir('/sys/class/net')) != {'lo'} or Path('/run/live/medium').exists()
            or Path('/etc/ming-ota-slot').read_text().strip() != 'A'
            or os.getenv('XDG_CURRENT_DESKTOP') != 'Ming'
            or os.getenv('XDG_RUNTIME_DIR') != f'/run/user/{uid}'
            or not re.fullmatch(r':[0-9]+(?:[.][0-9]+)?', os.getenv('DISPLAY', ''))
            or LOG.parent.resolve(strict=True) != LOG.parent or LOG.parent.stat().st_uid != uid):
        return False
    build = json.loads(Path('/etc/ming-os-build.json').read_bytes())
    return (build.get('profile') == 'beta-candidate' and build.get('release_eligible') is True
            and build.get('architecture') == 'amd64' and build.get('version') == '27.0.0-rc.3'
            and re.fullmatch('[0-9a-f]{40}', build.get('source_commit',''))
            and re.fullmatch('2700-rc3-'+build['source_commit'][:12]+r'-[0-9]{8}T[0-9]{6}Z',
                             build.get('build_id','')) is not None)


def counters():
    cpu = list(map(int, Path('/proc/stat').read_text().splitlines()[0].split()[1:9]))
    mem = {line.split(':')[0]: int(line.split()[1])
           for line in Path('/proc/meminfo').read_text().splitlines()
           if line.startswith(('MemTotal:', 'MemAvailable:', 'SwapTotal:', 'SwapFree:'))}
    processes = rss = fds = skipped = 0
    wm = set()
    for entry in Path('/proc').iterdir():
        if not entry.name.isdecimal():
            continue
        try:
            if entry.stat().st_uid != os.getuid():
                continue
            pages = int((entry / 'statm').read_text().split()[1])
            if (entry / 'comm').read_bytes().strip() == b'ming-wm':
                wm.add(entry.name)
            # Count descriptors only. Never follow links or read their targets.
            try:
                fds += len(os.listdir(entry / 'fd'))
            except PermissionError:
                skipped += 1
            processes += 1
            rss += pages
        except (OSError, IndexError, ValueError):
            continue  # A short-lived task may exit during enumeration.
    session = Path(os.environ['XDG_RUNTIME_DIR']) / 'ming'
    try:
        ids = tuple((session / name).stat().st_ino for name in ('session.sock', 'shell.sock'))
    except OSError:
        ids = ()
    # Never persist process names, XIDs, inode numbers or PIDs.
    generation = (wm, ids) if len(wm) == 1 and len(ids) == 2 else None
    return generation, [mem['MemTotal'], mem['MemAvailable'], mem['SwapTotal'] - mem['SwapFree'],
                        sum(cpu), sum(cpu) - cpu[3] - cpu[4], processes,
                        rss * os.sysconf('SC_PAGE_SIZE') // 1024, fds, skipped]


def main():
    if not permitted():
        return
    os.umask(0o077)
    start = time.monotonic()
    initial = None
    with LOG.open('x', encoding='ascii') as output:
        for index in range(1501):
            time.sleep(max(0, start + index * 3 - time.monotonic()))
            current, sample = counters()
            if initial is None and current:
                initial = current
            intact = int(current is not None and current == initial)
            row = [round((time.monotonic() - start) * 1000), *sample, intact]
            output.write(json.dumps(row, separators=(',', ':')) + '\n')
            output.flush()


if __name__ == '__main__':
    main()
