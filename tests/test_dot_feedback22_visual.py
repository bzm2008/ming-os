"""Local deterministic QA protocol regressions, not actual GUI acceptance."""
import importlib.util,json,hashlib,os,sys,tempfile,unittest
from pathlib import Path
from unittest.mock import patch
from PIL import Image,ImageDraw
BASE=Path(__file__).resolve().parents[1]/'tools/qa/dot-feedback19'
sys.path.insert(0,str(BASE))
import ui_evidence as u
import guest as guest

class VisualContract(unittest.TestCase):
    def test_popup_unique_visible_frame_and_closed_negative(self):
        before=Image.new('RGB',(1280,800),'white');opened=before.copy()
        ImageDraw.Draw(opened).rectangle((200,220,450,470),fill='#666666')
        f=u.menu_frame(before,opened);self.assertTrue(f);self.assertIsNone(u.menu_frame(before,before))
        second=opened.copy();ImageDraw.Draw(second).rectangle((720,350,980,600),fill='#666666')
        self.assertIsNone(u.menu_frame(before,second))
        shifted=before.copy();ImageDraw.Draw(shifted).rectangle((440,220,690,470),fill='#666666')
        self.assertNotEqual(f,u.menu_frame(before,shifted))
        with tempfile.TemporaryDirectory() as t:
            p=Path(t);before.save(p/'before.png');opened.save(p/'shown.png');shifted.save(p/'moved.png')
            self.assertTrue(u.stable_menu(p/'before.png',p/'shown.png',p/'shown.png',f))
            self.assertFalse(u.stable_menu(p/'before.png',p/'shown.png',p/'moved.png',f))
            self.assertFalse(u.stable_menu(p/'before.png',p/'shown.png',p/'before.png',f))
    def test_dual_exact_format_roles_vs_relative_coordinates(self):
        f=(200,220,450,470);a=[(u.norm(u.TEXT[k]),(250,255+i*38,350,270+i*38)) for i,k in enumerate(u.FORMATS)]
        b=[(n,(r[0]+1,r[1]+1,r[2]+1,r[3]+1)) for n,r in a]
        for k in u.FORMATS:
            sem=[{'name':u.TEXT[k],'point':[98,17]}];r=u.dual_menu_target(k,f,a,b,sem)
            self.assertTrue(r);self.assertFalse(r['raw_atspi_inside_row']);self.assertEqual(r['semantic_name'],u.TEXT[k]);self.assertGreater(r['point'][0],200)
            self.assertIsNone(u.dual_menu_target(k,f,a,b,[{'name':'错误格式','point':[98,17]}]))
            self.assertIsNone(u.dual_menu_target(k,f,a,b,sem*2));self.assertIsNone(u.dual_menu_target(k,f,a+a,b,sem))
            self.assertIsNone(u.dual_menu_target(k,None,a,b,sem));self.assertIsNone(u.dual_menu_target(k,f,a[:2],b,sem))
            wrong=[(n,(r[0]+10,r[1],r[2]+10,r[3])) for n,r in b];self.assertIsNone(u.dual_menu_target(k,f,a,wrong,sem))
    def test_papyrus_actual_copy_safe_signed_hash_and_writer_identity(self):
        with tempfile.TemporaryDirectory() as t:
            home=Path(t).resolve();source=home/'合成中文工作稿.docx';source.write_bytes(b'private synthetic document');sha=hashlib.sha256(source.read_bytes()).hexdigest();uid=os.getuid()
            root=home/'.local/share/ming-papyrus/documents';folder=root/('a'*32);folder.mkdir(parents=True,mode=0o700)
            work=folder/'合成中文工作稿 · 副本.docx';backup=folder/'original.docx';rec=folder/'record.json';
            work.write_bytes(source.read_bytes());work.chmod(0o600);backup.write_bytes(source.read_bytes());backup.chmod(0o400);rec.write_text(json.dumps([work.name,sha]))
            r=u.papyrus_copy_record(home,root,set(),source,sha,uid);self.assertTrue(r['distinct_inodes'])
            self.assertEqual(u.papyrus_safe_path(r['working_relative'],home,'working_relative'),work)
            for invalid in ('../evil.docx','/tmp/合成中文工作稿 · 副本.docx',r['working_relative'].replace('documents','other'),r['working_relative'].replace('副本','其他')):
                self.assertIsNone(u.papyrus_safe_path(invalid,home,'working_relative'))
            profile=home/'.local/share/ming-papyrus/office-profile';args=[b'/usr/lib/libreoffice/program/soffice.bin',('-env:UserInstallation='+profile.as_uri()).encode(),str(work).encode()]
            self.assertTrue(u.writer_match(work.name+' — LibreOffice Writer',args,work,profile))
            self.assertFalse(u.writer_match('Papyrus · 文档工作台',args,work,profile));self.assertFalse(u.writer_match(work.name+' — LibreOffice Writer',args[:-1]+[str(source).encode()],work,profile));self.assertFalse(u.writer_match(work.name+' — LibreOffice Writer',args,work,home/'other'))
            self.assertIsNone(u.papyrus_copy_record(home,root,{folder.name},source,sha,uid))
            (root/('b'*32)).mkdir();self.assertIsNone(u.papyrus_copy_record(home,root,set(),source,sha,uid));(root/('b'*32)).rmdir()
            work.write_bytes(b'wrong');self.assertIsNone(u.papyrus_copy_record(home,root,set(),source,sha,uid));work.unlink();work.symlink_to(source)
            self.assertIsNone(u.papyrus_copy_record(home,root,set(),source,sha,uid))
    def test_exact_management_process_arbitrary_or_other_app_rejected(self):
        sha='e'*64;good=[b'/usr/bin/python3',b'/usr/local/bin/ming-open-package',b'--manage-appimage',sha.encode()]
        self.assertTrue(guest.package_args(good,sha));self.assertTrue(guest.package_args([b'/usr/bin/python3',b'/usr/local/lib/ming-os/ming-compat/center.py',*good[2:]],sha))
        for wrong in ([*good[:-1],b'f'*64],[*good[:2],b'--manage-flatpak',sha.encode()],[b'/usr/bin/python3',b'/tmp/ming-open-package',*good[2:]],good[:2]):
            self.assertFalse(guest.package_args(wrong,sha))
        self.assertFalse(guest.package_args(good,'not-a-hash'))
