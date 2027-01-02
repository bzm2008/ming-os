"""Only the confirmed target slot may acquire a graphical boot entry."""
from pathlib import Path
import runpy
import unittest

ROOT=Path(__file__).resolve().parents[1]
HELPER=ROOT/'tools/iso27/bootsplash/migrate-menu.py'
A='11111111-1111-1111-1111-111111111111'
B='22222222-2222-2222-2222-222222222222'
BOOT='33333333-3333-3333-3333-333333333333'
BUILD='2700-release-aaaaaaaaaaaa-20261230T000000Z'
OLD='quiet loglevel=3 systemd.show_status=false'


def entry(slot, uuid, flags=OLD, label=None, path=None):
    title=label or 'Ming OS slot '+slot
    kernel=path or '/ming-slots/'+slot+'/vmlinuz'
    return f"""
    menuentry '{title}' --class ming --class gnu-linux --class os {{
        search --no-floppy --fs-uuid --set=root {BOOT}
        linux {kernel} root=UUID={uuid} ro {flags}
        initrd /ming-slots/{slot}/initrd.img
    }}
""".lstrip('\n')


def old_menu():
    return ("# old root-owned configuration\nsubmenu 'Ming OS 高级启动' --class ming --class os {\n"
            +entry('A',A)+entry('B',B)+entry('A',A,OLD+' nomodeset',
                                           label='Ming OS (Safe Graphics)')+"}\n"
            "# all other entries must stay byte-identical\n")


class UpgradeSplash(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fn=staticmethod(runpy.run_path(str(HELPER))['rewrite'])

    def test_upgrade_b_does_not_edit_previous_slot_or_recovery(self):
        old=old_menu()
        new=self.fn(old,'B',{'A':A,'B':B},BOOT)
        self.assertIn(entry('A',A),new)
        self.assertIn(entry('A',A,OLD+' nomodeset',label='Ming OS (Safe Graphics)'),new)
        self.assertIn(entry('B',B,'quiet splash systemd.show_status=auto'),new)
        self.assertIn(entry('B',B,'nosplash systemd.show_status=true',
                            label='Ming OS slot B - Show startup messages'),new)
        self.assertEqual(new,self.fn(new,'B',{'A':A,'B':B},BOOT))
        self.assertEqual(old,new.replace(entry('B',B,'quiet splash systemd.show_status=auto'),entry('B',B))
                         .replace(entry('B',B,'nosplash systemd.show_status=true',
                                        label='Ming OS slot B - Show startup messages'),''))

    def test_later_upgrade_a_preserves_b_and_b_diagnostics(self):
        b=self.fn(old_menu(),'B',{'A':A,'B':B},BOOT)
        a=self.fn(b,'A',{'A':A,'B':B},BOOT)
        self.assertIn(entry('B',B,'quiet splash systemd.show_status=auto'),a)
        self.assertIn(entry('A',A,'quiet splash systemd.show_status=auto'),a)
        self.assertIn(entry('B',B,'nosplash systemd.show_status=true',
                            label='Ming OS slot B - Show startup messages'),a)

    def test_ambiguous_or_wrong_kernel_and_uuid_rejected(self):
        for menu in (old_menu().replace(entry('A',A),entry('A',B)),
                     old_menu().replace(entry('A',A),entry('A',A,path='/vmlinuz')),
                     old_menu().replace(entry('B',B),entry('B',B)*2),
                     old_menu().replace(BOOT,'44444444-4444-4444-4444-444444444444')):
            with self.subTest(menu=menu):
                with self.assertRaises(ValueError):
                    self.fn(menu,'B',{'A':A,'B':B},BOOT)

class AtomicUpgradeWitness(unittest.TestCase):
    def setUp(self):
        import os
        import tempfile
        from unittest.mock import patch
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)
        self.template=self.root/'09_ming_os'
        self.shared=self.root/'grub.cfg'
        self.paths=[self.template,self.shared]
        self.old=old_menu().encode()
        for path in self.paths:
            path.write_bytes(self.old)
            path.chmod(0o600)
        self.code=runpy.run_path(str(HELPER))
        self.migrate=self.code['migrate']
        self.env=self.migrate.__globals__
        def fake_read(path):
            return Path(path).read_bytes(),Path(path).stat().st_mode&0o777
        fixture=patch.dict(self.env, {"read_safe":fake_read,"sync_dir":lambda _path:None,
                       "verify_file":lambda path,dest:None,
                       "current":lambda:('B',{'A':A,'B':B},BOOT)})
        fixture.start()
        self.addCleanup(fixture.stop)
        self.new=self.code['rewrite'](old_menu(),'B',{'A':A,'B':B},BOOT).encode()

    def call(self):
        self.migrate('B',{'A':A,'B':B},BOOT,self.paths)

    def test_success_has_byte_exact_backups_and_retry_idempotent(self):
        import hashlib
        self.call()
        for path in self.paths:
            self.assertEqual(path.read_bytes(),self.new)
            backup=path.parent/f".ming-splash-backup-{path.name}-{hashlib.sha256(self.old).hexdigest()}"
            self.assertEqual(backup.read_bytes(),self.old)
            self.assertEqual(backup.stat().st_mode&0o777,0o600)
        self.call()
        self.assertEqual(self.template.read_bytes(),self.new)
        self.assertEqual(self.shared.read_bytes(),self.new)
        self.assertEqual(len(list(self.root.glob('.ming-splash-backup-*'))),2)
        self.assertFalse(list(self.root.glob('.ming-splash-stage-*')))

    def test_second_verification_failure_keeps_both_originals(self):
        from unittest.mock import patch
        def reject(path,dest):
            if dest==self.shared:
                raise ValueError('invalid staged syntax')
        with patch.dict(self.env, {"verify_file":reject}):
            with self.assertRaises(ValueError):
                self.call()
        self.assertEqual([p.read_bytes() for p in self.paths],[self.old,self.old])

    def test_second_replace_failure_restores_first_byte_exactly(self):
        import os
        from unittest.mock import patch
        real=os.replace
        def replace(source,dest):
            if dest==self.shared:
                raise OSError('simulated lost write')
            return real(source,dest)
        with patch.object(os,'replace',side_effect=replace):
            with self.assertRaises(OSError):
                self.call()
        self.assertEqual([p.read_bytes() for p in self.paths],[self.old,self.old])
        self.assertEqual(len(list(self.root.glob('.ming-splash-backup-*'))),2)

    def test_interrupted_partial_migration_restarts_idempotently(self):
        self.env['backup'](self.template,self.old)
        # Represents a crash after its atomic rename but before the shared
        # boot file was renamed; that file still has both old boot entries.
        self.template.write_bytes(self.new)
        self.assertEqual(self.shared.read_bytes(),self.old)
        self.call()
        self.assertEqual([p.read_bytes() for p in self.paths],[self.new,self.new])
        self.assertEqual(len(list(self.root.glob('.ming-splash-backup-*'))),2)

    def test_rollback_when_confirmed_status_changes_midway(self):
        from unittest.mock import patch
        good=('B',{'A':A,'B':B},BOOT)
        count=iter((good,good,None))
        with patch.dict(self.env, {"current":lambda:next(count)}):
            with self.assertRaises(ValueError):
                self.call()
        self.assertEqual([p.read_bytes() for p in self.paths],[self.old,self.old])


class ConfirmedOnlyTests(unittest.TestCase):
    def test_pending_does_not_read_boot_controls(self):
        from unittest.mock import patch
        mod=runpy.run_path(str(HELPER))
        current=mod['current']
        def read(path):
            if path==Path('/home/.ming-ota/ab-transaction.json'):
                return b'{"status":"pending"}',0o600
            self.fail('unexpected read for pending transaction')
        with patch.dict(current.__globals__,{'read_safe':read,'command':self.fail}):
            self.assertIsNone(current())

    def test_successful_but_rollback_target_cannot_be_promoted(self):
        import json
        from unittest.mock import patch
        current=runpy.run_path(str(HELPER))['current']
        transaction={"status":"confirmed","target_slot":"B","boot_target":"B",
                     "previous_slot":"A","version":"27.0.0","build_id":BUILD}
        status={"ready":True,"active_slot":"A","inactive_slot":"B"}
        build={"version":"27.0.0","build_id":BUILD,"profile":"release-candidate"}
        def read(path):
            return json.dumps(transaction if '.ming-ota' in str(path) else build).encode(),0o600
        with patch.dict(current.__globals__,{'read_safe':read,'command':lambda *_:json.dumps(status).encode()}):
            self.assertIsNone(current())

    def test_failure_cannot_change_health_service_exit_status(self):
        deploy=(ROOT/'tools/iso27/upgrade-services').read_text()
        self.assertIn('ExecStartPost=-/usr/bin/systemctl --no-block start ming-boot-splash-migrate.service',deploy)
        self.assertIn('After=ming-ota-ab-health.service',deploy)
        self.assertIn('TimeoutStartSec=25s',deploy)
        self.assertNotIn('ExecStartPost=/usr/libexec/ming-boot-splash-migrate',deploy)
        script=HELPER.read_text()
        self.assertNotIn('grub-set-default',script)
        self.assertNotIn('grub-reboot',script)

    def test_confirmed_target_saved_entry_and_no_next_entry(self):
        import json
        from unittest.mock import patch
        current=runpy.run_path(str(HELPER))['current']
        transaction={"status":"confirmed","target_slot":"B","boot_target":"B",
                     "target_entry":"Ming OS 高级启动>Ming OS slot B",
                     "previous_slot":"A","version":"27.0.0","build_id":BUILD}
        status={"ready":True,"active_slot":"B","inactive_slot":"A",
                "active":{"uuid":B},"inactive":{"uuid":A},"boot":{"uuid":BOOT}}
        build={"version":"27.0.0","build_id":BUILD,"profile":"release-candidate"}
        def read(path):
            if 'plymouthd.conf' in str(path):
                return b'Theme=ming-os\n',0o644
            return json.dumps(transaction if '.ming-ota' in str(path) else build).encode(),0o600
        for next_entry,expected in (("",('B',{'B':B,'A':A},BOOT)),
                                    ("next_entry=Ming OS 高级启动>Ming OS slot A\n",None)):
            with self.subTest(next_entry=next_entry):
                def command(*args):
                    if 'status' in args:
                        return json.dumps(status).encode()
                    return ('saved_entry=Ming OS 高级启动>Ming OS slot B\n'+next_entry).encode()
                with patch.dict(current.__globals__,{'read_safe':read,'command':command}):
                    self.assertEqual(current(),expected)
