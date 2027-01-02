"""Pure decision checks. No system or firmware access."""
from pathlib import Path
import runpy


MODULE = runpy.run_path(str(Path(__file__).resolve().parents[1]/'assets/standby27/mode.py'))
applies = MODULE['applies']
MATCH = ('kvm','QEMU','Standard PC (Q35 + ICH9, 2009)','SeaBIOS',False,'quiet','s2idle [deep]')


def test_q35_legacy_only():
    assert applies(*MATCH)
    for index, value in [(0,'none'),(0,'vmware'),(1,'other'),(2,'Standard PC (i440FX + PIIX, 1996)'),
                         (3,'EDK II'),(4,True),(5,'mem_sleep_default=deep quiet'),(6,'[deep]'),
                         (3,''),(1,''),(2,''),(6,'')]:
        args=list(MATCH)
        args[index]=value
        assert not applies(*args)
    assert applies(*('qemu',*MATCH[1:]))


def test_no_persistent_firmware_change():
    assert str(MODULE['PROFILE']).startswith('/run/systemd/sleep.conf.d/')
    assert MODULE['CONTENT']=='[Sleep]\nMemorySleepMode=s2idle\n'
