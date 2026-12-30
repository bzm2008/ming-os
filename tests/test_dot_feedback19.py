from importlib.util import spec_from_file_location,module_from_spec
from pathlib import Path
from io import BytesIO
import unittest
import zipfile
P=Path(__file__).resolve().parents[1]/'tools/qa/dot-feedback19/case.py'
spec=spec_from_file_location('dot_case',P); m=module_from_spec(spec);spec.loader.exec_module(m)
class Feedback19(unittest.TestCase):
    def test_image_identity(self):
        row=m.RUN+' '+m.SOURCE+' '+m.ISO_SHA+' '+str(m.ISO_BYTES)
        self.assertEqual(m.pin(row)[0],m.RUN)
        for bad in (row.replace(m.SOURCE,'f'*40),row.replace(m.RUN,'123456789'),row+'\nmore',row.replace(str(m.ISO_BYTES),'10'),row.replace(m.ISO_SHA,'e'*64)):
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
    def test_remaining_manifest_same_shape_for_actual_fat_device(self):
        obj=dict(tiny_archive_sha256='e'*64,tiny_archive_bytes=20672,fat_dev=2051,fixture_preinstalled=True)
        self.assertEqual(m.remaining_manifest(obj),obj)
        self.assertEqual(m.remaining_manifest(obj,home_dev=2049,fat_dev=2051,fat_mounted=True),obj)
        for bad in ({**obj,'data_dev':2050},{k:v for k,v in obj.items() if k!='fat_dev'},
                    {**obj,'fat_dev':'2051'},{**obj,'tiny_archive_bytes':64*1024},
                    {**obj,'tiny_archive_bytes':True},{**obj,'fixture_preinstalled':1},
                    {**obj,'tiny_archive_sha256':'wrong'}):
            with self.assertRaises(RuntimeError):m.remaining_manifest(bad)
        for devices in ((2049,2050,True),(2051,2051,True),(2049,2051,False)):
            with self.assertRaises(RuntimeError):m.remaining_manifest(obj,home_dev=devices[0],fat_dev=devices[1],fat_mounted=devices[2])
    def test_atomic_checkpoint_failed_write_preserves_previous_receipt(self):
        import tempfile,os,json
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp).resolve()/'partial.json';old={'stage':'desktop','state':'passed'}
            m.write_checkpoint(p,old,os.getuid())
            self.assertEqual(json.loads(p.read_text()),old)
            with patch.object(m.os,'fsync',side_effect=OSError('synthetic full')):
                with self.assertRaises(OSError):m.write_checkpoint(p,{'state':'manager-running'},os.getuid())
            self.assertEqual(json.loads(p.read_text()),old)
            self.assertFalse(p.with_suffix('.tmp').exists())
            p.with_suffix('.tmp').symlink_to(p)
            with self.assertRaises(OSError):m.write_checkpoint(p,{'state':'changed'},os.getuid())
            self.assertEqual(json.loads(p.read_text()),old)
            self.assertTrue(p.with_suffix('.tmp').is_symlink())
    def test_hotplug_is_not_implicit_pcie_root(self):
        flags=m.port_args()
        self.assertEqual(flags.count('-device'),1)
        args=m.attach_args('qa-fat','MingQAFat19')
        self.assertNotEqual(args['bus'],'pcie.0')
        self.assertTrue(any('id='+args['bus']+',' in p for p in flags))
        for args in [('physical','MingQAFat19'),('qa-data','MingQAData19'),('qa-fat','wrong')]:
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
        with self.assertRaises(RuntimeError):m.stage_receipt(phases,'fat','passed')
        m.stage_receipt(phases,'fat','running');m.stage_receipt(phases,'fat','failed')
        with self.assertRaises(RuntimeError):m.stage_receipt(phases,'fat','passed')
        m.stage_receipt(phases,'portable','running');m.stage_receipt(phases,'portable','passed')
        self.assertEqual(phases,{'fat':'failed','portable':'passed'})
        self.assertEqual(m.EVENTS,('session','fat','portable','manager','workload','done'))
        self.assertNotIn('desktop',m.EVENTS);self.assertNotIn('files',m.EVENTS)
        self.assertGreaterEqual(m.BUDGETS['portable'],100)
        self.assertGreaterEqual(m.BUDGETS['manager'],210)
        self.assertGreaterEqual(m.BUDGETS['workload'],280)
    def test_qa22_real_template_and_directory_negative(self):
        import tempfile,os
        with tempfile.TemporaryDirectory() as tmp:
            d=Path(tmp).resolve();t=d/'templates';t.mkdir(mode=0o755);target=d/'ordinary';target.mkdir(mode=0o700)
            uid=os.getuid()
            for kind,main in m.MAIN.items():
                with zipfile.ZipFile(t/('blank.'+kind),'w') as z:
                    z.writestr('[Content_Types].xml','test');z.writestr(main,'test')
            row=m.template_receipt(t,uid)
            self.assertTrue(row['root_safe'])
            self.assertTrue(all(x['safe'] for x in row['templates'].values()))
            (t/'blank.docx').chmod(0o666)
            self.assertFalse(m.template_receipt(t,uid)['templates']['docx']['safe'])
            self.assertTrue(m.probe_directory_write(target,uid));self.assertFalse((target/'.ming-qa22-write-probe').exists())
            (target/'unrelated.txt').write_text('not in report')
            (target/'新建文档.docx').write_bytes(b'synthetic damaged')
            row=m.office_snapshot(target);self.assertEqual(set(row['files']),{'新建文档.docx'})
            self.assertFalse(row['files']['新建文档.docx']['format_ok'])
            alias=d/'alias';alias.symlink_to(target)
            with self.assertRaises(RuntimeError):m.probe_directory_write(alias,uid)

    def test_qa22_xdg_real_localized_and_absent_without_hardcoded_download(self):
        import tempfile,os
        with tempfile.TemporaryDirectory() as tmp:
            home=Path(tmp).resolve();uid=os.getuid();local=home/'下载';local.mkdir()
            self.assertEqual(m.safe_download_directory(str(local),home,uid),(local,'xdg'))
            path,method=m.safe_download_directory(str(home/'absent'),home,uid)
            self.assertEqual(method,'synthetic-fallback');self.assertTrue(path.is_dir())
            self.assertEqual(m.checked_relative('下载/QA19 Portable.AppImage',home),local/'QA19 Portable.AppImage')
            for bad in ('/tmp/QA19 Portable.AppImage','../QA19 Portable.AppImage','下载/错误.AppImage','QA19 Portable.AppImage'):
                with self.assertRaises(RuntimeError):m.checked_relative(bad,home)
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
        self.assertFalse(any(isinstance(n,ast.FunctionDef) and n.name in ('install','watch') for n in (*root.body,*guest.body)))
        expected={'tiny_archive_sha256','tiny_archive_bytes','fat_dev','fixture_preinstalled'}
        for name in ('guest.py','host.py','setup.py'):
            t=ast.parse((base/name).read_text())
            keys={n.slice.value for n in ast.walk(t) if isinstance(n,ast.Subscript) and isinstance(n.value,ast.Name)
                  and n.value.id=='manifest' and isinstance(n.slice,ast.Constant)}
            self.assertLessEqual(keys,expected,name)
            self.assertNotIn('data_dev',(base/name).read_text())
        self.assertNotIn('tmpfs',{n.value for n in ast.walk(setup) if isinstance(n,ast.Constant)})
    def test_mem_metrics(self):
        row='MemTotal: 2048000 kB\nMemAvailable: 500000 kB\nSwapTotal: 1000 kB\nSwapFree: 900 kB'
        self.assertEqual(m.read_mem(row,'some avg10=0.01 avg60=0.00')['swap_used'],102400)
        with self.assertRaises(RuntimeError):m.read_mem(row.replace('500000','2050000'))
if __name__=='__main__':unittest.main()
