#!/usr/bin/python3 -IB
"""Measure a single s2idle cycle in the isolated BIOS guest, not a simulated success."""
from pathlib import Path
import json
import os
import subprocess
import sys
import time


BASE=Path('/var/lib/ming-qa-idle')
DMI=Path('/sys/class/dmi/id')


def marker(label):
    with Path('/dev/ttyS0').open('w') as stream:
        stream.write('MING_IDLE_'+label+'\n')


def observed():
    return [time.clock_gettime_ns(time.CLOCK_BOOTTIME),time.monotonic_ns()]


def main():
    if (os.geteuid()!=0 or not sys.flags.isolated or os.getenv('SYSTEMD_SLEEP_ACTION','suspend')!='suspend'
            or Path('/sys/firmware/efi').exists() or not BASE.is_dir() or set(os.listdir('/sys/class/net'))!={'lo'}
            or (DMI/'sys_vendor').read_text().strip()!='QEMU' or (DMI/'bios_vendor').read_text().strip()!='SeaBIOS'
            or (DMI/'product_name').read_text().strip()!='Standard PC (Q35 + ICH9, 2009)'
            or 'boot=live' in Path('/proc/cmdline').read_text().split()
            or Path('/etc/ming-ota-slot').read_text().strip()!='A'
            or sys.argv[1:] not in (['pre','suspend'],['post','suspend'])):
        return
    receipt=json.loads(Path('/etc/ming-os-build.json').read_bytes())
    if receipt.get('profile')!='vm-test' or receipt.get('version')!='27.0.0-beta.2' or receipt.get('release_eligible') is not False:
        return
    profile=Path('/run/systemd/sleep.conf.d/30-ming-virtual-standby.conf')
    if not profile.is_file() or profile.read_text()!='[Sleep]\nMemorySleepMode=s2idle\n':
        marker('NO_PROFILE')
        return
    rtc=Path('/sys/class/rtc/rtc0/wakealarm')
    if sys.argv[1]=='pre':
        if not rtc.is_file() or rtc.read_text().strip() or (BASE/'start').exists():
            marker('ALARM_UNAVAILABLE')
            return
        with (BASE/'start').open('x') as stream:
            json.dump(observed(),stream)
        if '[s2idle]' in Path('/sys/power/mem_sleep').read_text():
            marker('KERNEL_SELECTED')
        rtc.write_text('+14\n')
        marker('ENTER')
    if sys.argv[1]=='post':
        now=observed()
        marker('POST_HOOK')
        before=json.loads((BASE/'start').read_bytes())
        delta=[(a-b)/1e9 for a,b in zip(now,before)]
        # Only the two state labels and numerical measurements are retained.
        try:
            log=subprocess.check_output(['journalctl','-k','-b','--no-pager','-o','cat'],timeout=6)
        except (OSError,subprocess.SubprocessError):
            log=b''
            marker('NO_JOURNAL')
        result=dict(slept_s=round(delta[0]-delta[1],3),elapsed_s=round(delta[0],3),
                    entry=b'PM: suspend entry (s2idle)' in log,exit=b'PM: suspend exit' in log,
                    supported='s2idle' in Path('/sys/power/mem_sleep').read_text())
        with (BASE/'observed.json').open('x') as stream:
            json.dump(result,stream)
        marker('EXIT')


if __name__=='__main__':
    main()
