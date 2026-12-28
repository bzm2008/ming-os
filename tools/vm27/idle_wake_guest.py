#!/usr/bin/python3 -IB
"""Measure a single s2idle cycle in the isolated BIOS guest, not a simulated success."""
from pathlib import Path
import json
import os
import re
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


def counts():
    base=Path('/sys/power/suspend_stats')
    return [int((base/k).read_text()) for k in ('success','fail')]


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
    if (receipt.get('profile')!='beta-candidate' or receipt.get('version')!='27.0.0-rc.3'
            or receipt.get('release_eligible') is not True or receipt.get('architecture')!='amd64'
            or not re.fullmatch('[0-9a-f]{40}',receipt.get('source_commit',''))
            or not re.fullmatch('2700-rc3-'+receipt['source_commit'][:12]+r'-[0-9]{8}T[0-9]{6}Z',
                                receipt.get('build_id',''))):
        return
    profile=Path('/run/systemd/sleep.conf.d/30-ming-virtual-standby.conf')
    if not profile.is_file() or profile.read_text()!='[Sleep]\nMemorySleepMode=s2idle\n':
        marker('NO_PROFILE')
        return
    if sys.argv[1]=='pre':
        if (BASE/'start').exists():
            marker('REPEATED')
            return
        try:
            record={'sleep_counts':counts(),'clock':observed()}
        except (OSError,ValueError):
            marker('NO_COUNTERS')
            return
        with (BASE/'start').open('x') as stream:
            json.dump(record,stream)
        if '[s2idle]' in Path('/sys/power/mem_sleep').read_text():
            marker('KERNEL_SELECTED')
        marker('ENTER')
    if sys.argv[1]=='post':
        now=observed()
        marker('POST_HOOK')
        original=json.loads((BASE/'start').read_bytes())
        before=original['clock']
        successes,failures=[a-b for a,b in zip(counts(),original['sleep_counts'])]
        delta=[(a-b)/1e9 for a,b in zip(now,before)]
        # Only the two state labels and numerical measurements are retained.
        try:
            log=subprocess.check_output(['journalctl','-k','-b','--no-pager','-o','cat'],timeout=6)
        except (OSError,subprocess.SubprocessError):
            log=b''
            marker('NO_JOURNAL')
        # Virtual clocks can advance together. Preserve their difference
        # as an observation, not as a measure of hardware residency.
        result=dict(clock_delta_s=round(delta[0]-delta[1],3),elapsed_s=round(delta[0],3),
                    successes=successes,failures=failures,
                    entry=b'PM: suspend entry (s2idle)' in log,exit=b'PM: suspend exit' in log,
                    supported='s2idle' in Path('/sys/power/mem_sleep').read_text())
        with (BASE/'observed.json').open('x') as stream:
            json.dump(result,stream)
        marker('EXIT')


if __name__=='__main__':
    main()
