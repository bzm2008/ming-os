from importlib.util import spec_from_file_location,module_from_spec
from pathlib import Path
from io import BytesIO
import unittest
import zipfile
P=Path(__file__).resolve().parents[1]/'tools/qa/dot-feedback19/case.py'
spec=spec_from_file_location('dot_case',P); m=module_from_spec(spec);spec.loader.exec_module(m)
class Feedback19(unittest.TestCase):
    def test_image_identity(self):
        row=m.RUN+' '+m.SOURCE+' '+'e'*64+' 1882224640'
        self.assertEqual(m.pin(row)[0],m.RUN)
        for bad in (row.replace(m.SOURCE,'f'*40),row.replace(m.RUN,'123456789'),row+'\nmore',row.replace('1882224640','10')):
            with self.assertRaises(RuntimeError):m.pin(bad)
    def test_office_format(self):
        for kind,main in m.MAIN.items():
            buf=BytesIO()
            with zipfile.ZipFile(buf,'w') as z:
                z.writestr('[Content_Types].xml','test')
                z.writestr(main,'test')
            self.assertRegex(m.office(buf.getvalue(),kind),m.SHA)
            other=next(k for k in m.MAIN if k!=kind)
            with self.assertRaises(RuntimeError):m.office(buf.getvalue(),other)
            with zipfile.ZipFile(buf,'a') as z:z.writestr('vbaProject.bin','unexpected')
            with self.assertRaises(RuntimeError):m.office(buf.getvalue(),kind)
    def test_real_stage_necessary(self):
        good=dict(path_kind='approved-data',max_bytes=m.ARCHIVE,mount_id=35,device=1040,mode=0o600,clean=True,
                  caps={'cache':20*m.MIB,'tmp':20*m.MIB,'data':512*m.MIB},fixture_sha256='e'*64)
        self.assertEqual(m.bounded_progress(good),good)
        for change in ({'path_kind':'cache'},{'max_bytes':1024},{'clean':False},{'mode':0o644},{'caps':{**good['caps'],'data':1024}}):
            with self.assertRaises(RuntimeError):m.bounded_progress({**good,**change})
    def test_hotplug_is_not_implicit_pcie_root(self):
        flags=m.port_args()
        self.assertEqual(flags.count('-device'),2)
        self.assertEqual(len(set(flags[1::2])),2)
        for name,serial in [('qa-data','MingQAData19'),('qa-fat','MingQAFat19')]:
            args=m.attach_args(name,serial)
            self.assertNotEqual(args['bus'],'pcie.0')
            self.assertTrue(any('id='+args['bus']+',' in p for p in flags))
        for args in [('physical','MingQAData19'),('qa-data','MingQAFat19')]:
            with self.assertRaises(RuntimeError):m.attach_args(*args)
        err=RuntimeError({'class':'GenericError','desc':'Bus pcie.0 does not support hotplugging /private'})
        self.assertEqual(m.qmp_class(err),{'error_class':'GenericError','reason':'hotplug'})
        self.assertNotIn('private',str(m.qmp_class(err)))

    def test_ready_str_requires_real_unix_socket(self):
        import socket,tempfile
        with tempfile.TemporaryDirectory() as tmp:
            p=str(Path(tmp)/'relay')
            self.assertFalse(m.wire_ready(p))
            Path(p).touch();self.assertFalse(m.wire_ready(p));Path(p).unlink()
            with socket.socket(socket.AF_UNIX,socket.SOCK_DGRAM) as relay:
                relay.bind(p)
                self.assertTrue(m.wire_ready(p))
                alias=str(Path(tmp)/'alias');Path(alias).symlink_to(p)
                self.assertFalse(m.wire_ready(alias))
            Path(p).unlink();self.assertFalse(m.wire_ready(p))

    def test_fixed_diagnostic_channels(self):
        raw=(b'ignored boot text /private/path\nMING_FB_DIAG:setup:identity:ok;\n'
             b'MING_FB_DIAG:setup:devices:OSError;\nMING_FB_DIAG:relay:wire:ok;')
        self.assertEqual(m.serial_diagnostics(raw),[
            {'component':'setup','stage':'identity','result':'ok'},
            {'component':'setup','stage':'devices','result':'OSError'},
            {'component':'relay','stage':'wire','result':'ok'}])
        for forged in (b'MING_FB_DIAG:setup:private:ok;', b'MING_FB_DIAG:relay:wire:/private/path;',
                       b'MING_FB_DIAG:root:identity:ok;',b'MING_FB_DIAG:setup:identity:ok;'*30):
            with self.assertRaises(RuntimeError):m.serial_diagnostics(forged)
        self.assertEqual(m.client_diagnostics(b'identity:ok\nimports:ImportError\n'),[
            {'stage':'identity','result':'ok'},{'stage':'imports','result':'ImportError'}])
        for forged in (b'private:path\n',b'identity:ok\nidentity:ok\n',b'session:secret\n',b'x'*2049):
            with self.assertRaises(RuntimeError):m.client_diagnostics(forged)

    def test_remaining_phase_receipts_are_monotonic_and_never_fake_success(self):
        phases={}
        with self.assertRaises(RuntimeError):m.stage_receipt(phases,'desktop','passed')
        m.stage_receipt(phases,'desktop','running');m.stage_receipt(phases,'desktop','failed')
        with self.assertRaises(RuntimeError):m.stage_receipt(phases,'desktop','passed')
        m.stage_receipt(phases,'files','running');m.stage_receipt(phases,'files','passed')
        self.assertEqual(phases,{'desktop':'failed','files':'passed'})
        self.assertNotIn('installed',m.EVENTS)
        self.assertGreaterEqual(m.BUDGETS['portable'],100)
        self.assertGreaterEqual(m.BUDGETS['manager'],210)
        self.assertGreaterEqual(m.BUDGETS['workload'],280)
    def test_remaining_fixture_has_no_large_installer_or_auth_path(self):
        import ast
        base=P.parent
        guest=ast.parse((base/'guest.py').read_text())
        main=next(n for n in guest.body if isinstance(n,ast.FunctionDef) and n.name=='main')
        callnames={n.func.id for n in ast.walk(main) if isinstance(n,ast.Call) and isinstance(n.func,ast.Name)}
        self.assertNotIn('install',callnames)
        root=ast.parse((base/'setup.py').read_text())
        setup=next(n for n in root.body if isinstance(n,ast.FunctionDef) and n.name=='create')
        self.assertNotIn('ARCHIVE',{n.id for n in ast.walk(setup) if isinstance(n,ast.Name)})
        self.assertNotIn('tmpfs',{n.value for n in ast.walk(setup) if isinstance(n,ast.Constant)})
    def test_mem_metrics(self):
        row='MemTotal: 2048000 kB\nMemAvailable: 500000 kB\nSwapTotal: 1000 kB\nSwapFree: 900 kB'
        self.assertEqual(m.read_mem(row,'some avg10=0.01 avg60=0.00')['swap_used'],102400)
        with self.assertRaises(RuntimeError):m.read_mem(row.replace('500000','2050000'))
if __name__=='__main__':unittest.main()
