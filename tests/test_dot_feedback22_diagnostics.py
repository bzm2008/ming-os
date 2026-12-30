"""Bounded QA diagnosis only: no product or hosted VM claim from mocked devices."""
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace as N
from unittest.mock import patch
import hashlib,json,os,pwd,sys,tempfile,unittest
BASE=Path(__file__).resolve().parents[1]/'tools/qa/dot-feedback19';sys.path.insert(0,str(BASE))
import case as c
import setup
import host
import ui_evidence as u

class DiagnosticContract(unittest.TestCase):
    def test_real_local_synthetic_files_safe_unmount_guard_and_receipt(self):
        with tempfile.TemporaryDirectory() as t, ExitStack() as e:
            base=Path(t).resolve();home=base/'home';fat=base/'fat';lab=base/'lab'
            home.mkdir();fat.mkdir();lab.mkdir();folder=fat/'qa-office';folder.mkdir();uid=os.getuid()
            original=home.stat().st_dev;device=original+123;mounted=[True];actions=[]
            st=Path.stat;real_mount=Path.is_mount
            def statfn(path,*a,**kw):
                attrs=st(path,*a,**kw)
                if mounted[0] and (path==fat or fat in path.parents):
                    vals=list(attrs);vals[2]=device;return os.stat_result(vals)
                return attrs
            lst=Path.lstat
            def lstatfn(path,*a,**kw):
                attrs=lst(path,*a,**kw)
                if mounted[0] and (path==fat or fat in path.parents):
                    vals=list(attrs);vals[2]=device;return os.stat_result(vals)
                return attrs
            e.enter_context(patch.object(Path,'stat',statfn));e.enter_context(patch.object(Path,'lstat',lstatfn));e.enter_context(patch.object(Path,'is_mount',lambda p:(mounted[0] if p==fat else real_mount(p))))
            names=[c.STEMS[k]+'.'+k for k in c.MAIN]+[c.STEMS['docx']+' (2).docx']
            for n in names:(folder/n).write_bytes(n.encode())
            ready=lab/'ready.json';ready.write_text(json.dumps({'fat_dev':device,'fixture_preinstalled':True,'tiny_archive_bytes':20672,'tiny_archive_sha256':'e'*64}))
            def cmd(*args,**kw):
                if args==('findmnt','-nro','SOURCE','-M',str(fat)):return '/dev/vdb'
                if args==('findmnt','-nro','FSTYPE','-M',str(fat)):return 'vfat'
                if args==('findmnt','-nro','OPTIONS','-M',str(fat)):return 'rw,nosuid,nodev,noexec,utf8=1'
                if args==('sync','-f',str(fat)):
                    actions.append(args);fd=os.open(folder,os.O_RDONLY);os.fsync(fd);os.close(fd);return ''
                if args==('umount',str(fat)):actions.append(args);mounted[0]=False;return ''
                raise AssertionError(args)
            opts={'HOME':home,'LAB':lab,'READY':ready,'FAT':str(fat),'guarded':lambda:N(pw_uid=uid),'safe_device':lambda u,s,n:'/dev/vdb' if (u,s,n)==(c.FAT_UUID,'MingQAFat19',64*c.MIB) else None,'cmd':cmd}
            for k,v in opts.items():e.enter_context(patch.object(setup,k,v))
            setup.teardown();r=json.loads((lab/'fat-teardown.json').read_text())
            self.assertTrue(r['synced'] and r['unmounted']);self.assertEqual(r['device_number'],device);self.assertEqual(set(r['files']),set(names));self.assertEqual([a[0] for a in actions],['sync','umount'])
            for n in names:self.assertEqual(r['files'][n]['sha256'],hashlib.sha256(n.encode()).hexdigest())
            (lab/'fat-teardown.json').unlink();mounted[0]=True;actions.clear();(folder/'unrelated').touch()
            with self.assertRaises(RuntimeError):setup.teardown()
            r=json.loads((lab/'fat-teardown.json').read_text());self.assertFalse(r['synced'] or r['unmounted']);self.assertEqual(actions,[])
    def test_directory_diagnostic_preserves_all_names_even_wrong_encoding(self):
        class G:
            def __init__(self,root):self.root=root
            def map(self,p):return self.root/Path(p).name
            def ls(self,p):return sorted(q.name for q in self.root.iterdir())
            def is_file(self,p):return self.map(p).is_file()
            def is_symlink(self,p):return self.map(p).is_symlink()
            def statns(self,p):return {'st_size':self.map(p).stat().st_size}
            def checksum(self,a,p):return c.digest(self.map(p))
        with tempfile.TemporaryDirectory() as t:
            root=Path(t);names=['新建文档.docx','????.xlsx','原文(2).pptx']
            for n in names:(root/n).write_bytes(n.encode())
            result=host.diagnostic_fat_names(G(root));self.assertEqual(set(result),set(names))
            for n in names:self.assertEqual(result[n]['sha256'],hashlib.sha256(n.encode()).hexdigest())
            self.assertNotIn('新建表格.xlsx',result)
            for i in range(12):(root/str(i)).touch()
            with self.assertRaises(RuntimeError):host.diagnostic_fat_names(G(root))
    def test_fat_strict_two_decoders_exact_names_hashes_and_raw_immutability(self):
        import copy
        guest={k:{'device':2051,'sha256':str(i+1)*64} for i,k in enumerate(c.MAIN)};names={c.STEMS[k]+'.'+k:guest[k]['sha256'] for k in c.MAIN};names[c.STEMS['docx']+' (2).docx']=guest['docx']['sha256']
        parts={n:{'bytes':128,'sha256':sha,'regular':True} for n,sha in names.items()}
        report={'fat_teardown':{'uuid':c.FAT_UUID,'serial':'MingQAFat19','bytes':64*c.MIB,'synced':True,'unmounted':True,'device_number':2051,'stage':'complete','files':{n:{**r,'device':2051} for n,r in parts.items()}},'fat_raw_diagnostics':{'raw_bytes':64*c.MIB,'retained':'fat-disposable.raw','raw_sha256':'e'*64,'immutable_after':True,'default':{'entries':{}},'utf8':{'directory_present':True,'entries':copy.deepcopy(parts)},'mtools':{'status':'read-only','actual_names':list(parts),'entries':copy.deepcopy(parts)}}}
        host.strict_fat_dual_readback(report,guest);self.assertTrue(report['fat_two_decoder_verified']);self.assertTrue(report['fat_default_translation_differed'])
        n=next(iter(parts))
        def wrong_hash(r):r['fat_raw_diagnostics']['mtools']['entries'][n]['sha256']='f'*64
        def missing_name(r):del r['fat_raw_diagnostics']['utf8']['entries'][n]
        def extra_name(r):r['fat_raw_diagnostics']['mtools']['actual_names'].append('unexpected.docx')
        def changed_raw(r):r['fat_raw_diagnostics']['immutable_after']=False
        def no_unmount(r):r['fat_teardown']['unmounted']=False
        def wrong_dev(r):r['fat_teardown']['device_number']=9
        def no_decoder(r):r['fat_raw_diagnostics']['mtools']['status']='NOT_RUN-tools-unavailable'
        for fail in (wrong_hash,missing_name,extra_name,changed_raw,no_unmount,wrong_dev,no_decoder):
            r=copy.deepcopy(report);fail(r)
            with self.assertRaises(RuntimeError):host.strict_fat_dual_readback(r,guest)
            self.assertFalse(r['fat_two_decoder_verified'])

    def test_mtools_listing_scope_and_chinese_names(self):
        names=['新建文档.docx','新建文档 (2).docx','新建表格.xlsx','新建演示文稿.pptx'];listing='\n'.join('::/qa-office/'+n for n in names)
        self.assertEqual(host.mtools_names(listing),names)
        for forged in ('::/qa-office/../other.docx','::/private.docx','::/qa-office/..','::/qa-office/x\n::/qa-office/x','::/qa-office/sub/file'):
            with self.assertRaises(RuntimeError):host.mtools_names(forged)

    def test_copy_probe_reason_fields_without_relaxing_gate(self):
        with tempfile.TemporaryDirectory() as t:
            home=Path(t).resolve();source=home/'合成中文工作稿.docx';source.write_bytes(b'synthetic only');sha=c.digest(source);uid=os.getuid();root=home/'.local/share/ming-papyrus/documents'
            self.assertEqual(u.papyrus_copy_probe(home,root,set(),source,sha,uid)['stage'],'missing')
            folder=root/('f'*32);folder.mkdir(mode=0o700,parents=True);backup=folder/'original.docx';work=folder/'合成中文工作稿 · 副本.docx';rec=folder/'record.json'
            backup.write_bytes(source.read_bytes());backup.chmod(0o400);work.write_bytes(source.read_bytes());work.chmod(0o600);rec.write_text(json.dumps([work.name,sha]))
            probe=u.papyrus_copy_probe(home,root,set(),source,sha,uid);self.assertEqual(probe['stage'],'components');self.assertTrue(probe['folders'][0]['record_digest_matches']);self.assertEqual(probe['folders'][0]['working']['sha256'],sha)
            self.assertIsNotNone(u.papyrus_copy_record(home,root,set(),source,sha,uid));work.write_bytes(b'changed')
            probe=u.papyrus_copy_probe(home,root,set(),source,sha,uid);self.assertNotEqual(probe['folders'][0]['working']['sha256'],sha);self.assertIsNone(u.papyrus_copy_record(home,root,set(),source,sha,uid))
            self.assertEqual(u.papyrus_copy_probe(home,root,{folder.name},source,sha,uid)['stage'],'new-folder-count')
            rec.write_text(json.dumps(['../../evil',sha]));self.assertFalse(u.papyrus_copy_probe(home,root,set(),source,sha,uid)['folders'][0]['record_name_matches'])
    def test_scroll_to_real_row_not_stale_focus(self):
        # Old actual screenshot focused Refresh with target below viewport.
        q=u.scroll_decision(0,0,3000,650,1800,80);self.assertFalse(q['visible']);self.assertGreater(q['value'],1000)
        r=u.scroll_decision(q['value'],0,3000,650,1800-q['value'],80);self.assertTrue(r['visible'])
        self.assertIsNone(u.scroll_decision(0,0,3000,650,1800,690))
        self.assertIsNone(u.scroll_decision(0,0,3000,650,-200,80));self.assertIsNone(u.scroll_decision(0,0,3000,650,float('nan'),80))
