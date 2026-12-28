"""Select a conservative renderer before graphics initialization on AMD Family 15h.

Only the greeter and the already authorized installer use this selector.
An actual render node, unknown hardware or a mixed CPU set leaves normal
driver selection intact. No test identity, login or PAM state is consulted.
"""
import os
from pathlib import Path
import re
import sys


def needs_software(cpuinfo, drm_entries):
    if any(re.fullmatch(r'renderD[0-9]+', name) for name in drm_entries):
        return False
    if not any(re.fullmatch(r'card[0-9]+', name) for name in drm_entries):
        return False
    seen = set()
    for block in cpuinfo.strip().split('\n\n'):
        data = {}
        for line in block.splitlines():
            name, sep, value = line.partition(':')
            key = name.strip()
            if sep and key in ('processor', 'vendor_id', 'cpu family', 'flags'):
                if key in data:
                    return False
                data[key] = value.strip()
        if not data:
            continue
        processor = data.get('processor', '')
        flags = set(data.get('flags', '').split())
        if (not processor.isdecimal() or processor in seen or
                data.get('vendor_id') != 'AuthenticAMD' or data.get('cpu family') != '21' or
                not {'sse4a', 'avx'} <= flags or 'avx2' in flags):
            return False
        seen.add(processor)
    return bool(seen)


def slow_path():
    try:
        # Presence of a device is enough to stay out of the way. It can be
        # temporarily inaccessible until the display manager takes its seat.
        devices = os.listdir('/sys/class/drm')
        if Path('/dev/dri').is_dir():
            devices.extend(os.listdir('/dev/dri'))
        return needs_software(Path('/proc/cpuinfo').read_text(encoding='ascii', errors='replace'), devices)
    except OSError:
        return False


def before_gtk():
    if slow_path():
        os.environ['GSK_RENDERER'] = 'cairo'
        os.environ['GALLIUM_DRIVER'] = 'softpipe'
        os.environ['LIBGL_ALWAYS_SOFTWARE'] = '1'


if __name__ == '__main__':
    raise SystemExit(0 if len(sys.argv) == 1 and slow_path() else 1)
