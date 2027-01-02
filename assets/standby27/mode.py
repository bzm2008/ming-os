#!/usr/bin/python3 -I
"""Conserve the firmware's native sleep path except on SeaBIOS/QEMU Q35."""
from pathlib import Path
import os
import subprocess

DMI=Path('/sys/class/dmi/id')
PROFILE=Path('/run/systemd/sleep.conf.d/30-ming-virtual-standby.conf')
CONTENT='[Sleep]\nMemorySleepMode=s2idle\n'


def applies(virtualization, vendor, machine, bios, efi, kernel, available):
    if efi or virtualization not in ('qemu','kvm') or vendor!='QEMU' or bios!='SeaBIOS':
        return False
    if machine!='Standard PC (Q35 + ICH9, 2009)':
        return False
    if any(item.startswith('mem_sleep_default=') for item in kernel.split()):
        return False
    return 's2idle' in {value.strip('[]') for value in available.split()}


def field(path):
    try:
        return path.read_text(encoding='utf-8',errors='replace').strip()
    except OSError:
        return ''


def install():
    if os.geteuid()!=0:
        return False
    probe=subprocess.run(['/usr/bin/systemd-detect-virt','--vm'],timeout=3,stdout=subprocess.PIPE,
                         stderr=subprocess.DEVNULL,universal_newlines=True)
    if probe.returncode or not applies(probe.stdout.strip(),field(DMI/'sys_vendor'),
            field(DMI/'product_name'),field(DMI/'bios_vendor'),Path('/sys/firmware/efi').exists(),
            field(Path('/proc/cmdline')),field(Path('/sys/power/mem_sleep'))):
        return False
    # Runtime only. Never replace the user's configuration. Explicit kernel
    # preferences and higher-priority administrator drop-ins win.
    PROFILE.parent.mkdir(mode=0o755,parents=True,exist_ok=True)
    if PROFILE.parent.resolve()!=PROFILE.parent or PROFILE.parent.stat().st_uid!=0:
        return False
    try:
        with PROFILE.open('x', encoding='ascii') as stream:
            stream.write(CONTENT)
    except FileExistsError:
        return False
    return True


if __name__=='__main__':
    install()
