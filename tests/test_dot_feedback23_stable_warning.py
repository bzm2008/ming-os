"""Exact23 real delayed macro warning: only same-position fresh document pairs."""
import hashlib,shutil,subprocess,sys,tempfile,unittest
from pathlib import Path
from unittest.mock import patch
from PIL import Image,ImageDraw
ROOT=Path(__file__).resolve().parents[1]/'tools/qa/dot-feedback19'
sys.path.insert(0,str(ROOT))
import guest
import ui_evidence as v
FRAME=[1,28,1279,723]
BEFORE=ROOT/'fixtures/actual23-warning-before.png'
AFTER=ROOT/'fixtures/actual23-warning-after.png'
RECHECK=ROOT/'fixtures/actual23-warning-recheck.png'
HEADING='中文日常办公验收'
BODY='本地合成文字，仅用于检验浏览器与文档同时运行。'
WARNING='已禁用宏 已经按照 宏安全性 设置禁用宏。'
WRITER={'wid':'34','pid':'100','identity':'a'*64}
def original(p=AFTER):return Image.open(p).convert('RGB')

class StableWarning(unittest.TestCase):
    def test_actual_three_images_warning_transition_and_stable_pair(self):
        self.assertEqual([hashlib.sha256(p.read_bytes()).hexdigest() for p in (BEFORE,AFTER,RECHECK)],[
            '0a4c90431a9a17a40d5ae6d716113059a8feec1fb2796ad68345fc266fce32ef',
            'd11bde16c18ee48de954a64905c96e1d35afc2ebcf802f19fbc1b3f6b3df4c01',
            '3396012b170a29ee9ea07aa56ca4fc12f4be702156b06d5628a0d25ff04a5213'])
        a,b,c=[v.writer_warning_region(p,FRAME) for p in (BEFORE,AFTER,RECHECK)]
        self.assertIsNone(a['warning_band']);self.assertEqual(b['warning_band'],[2,135,1219,171]);self.assertEqual(b['warning_band'],c['warning_band'])
        self.assertEqual([y-x for x,y in zip(a['body'],b['body'])],[0,38,0,38]);self.assertFalse(v.writer_warned_stable(BEFORE,AFTER,FRAME))
        self.assertEqual(b['page'],c['page']);self.assertEqual(b['body'],c['body']);self.assertEqual(b['body_rows'],c['body_rows'])
        self.assertEqual(abs(b['heading'][0]-c['heading'][0]),2);self.assertTrue(v.writer_warned_stable(AFTER,RECHECK,FRAME))
    def test_no_warning_and_wrong_or_occluded_content_rejected(self):
        self.assertFalse(v.writer_warned_stable(BEFORE,BEFORE,FRAME))
        for edit in ('occluded','wrong-body','missing-body','warning-removed','wrong-title'):
            im=original();draw=ImageDraw.Draw(im)
            if edit=='occluded':draw.rectangle((250,270,950,580),fill=(180,180,180))
            elif edit=='wrong-body':im.paste(im.crop((300,501,850,560)),(300,413))
            elif edit=='missing-body':draw.rectangle((300,402,880,698),fill='white')
            elif edit=='warning-removed':draw.rectangle((2,134,1219,171),fill=(246,245,244))
            else:draw.rectangle((300,326,875,377),fill='white')
            with self.subTest(edit=edit):self.assertFalse(v.writer_warned_stable(AFTER,im,FRAME))
    def test_exact_warning_text_important(self):
        self.assertTrue(v.writer_warning_text_exact(WARNING))
        for s in ('已启用宏 宏安全性','已禁用宏','宏安全性','文档恢复提示'):
            self.assertFalse(v.writer_warning_text_exact(s))
    @unittest.skipUnless(shutil.which('tesseract'),'Mac preflight lacks Tesseract; actual independent Linux OCR already replayed')
    def test_real_after_pair_exact_warning_title_body_and_wrong_content_reject(self):
        langs=subprocess.check_output(['tesseract','--list-langs'],text=True);self.assertIn('chi_sim',langs);self.assertIn('eng',langs)
        def run(png,lang,psm):
            cp=subprocess.run(['tesseract','stdin','stdout','-l',lang,'--psm',str(psm)],input=png,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,timeout=25)
            self.assertEqual(cp.returncode,0);return cp.stdout.decode()
        for p in (AFTER,RECHECK):
            q=v.writer_warned_content_proof(p,FRAME,run);self.assertTrue(q and q['warning_exact'] and q['heading_exact_twice'] and q['body_exact_numbered']==[1,2])
        im=original();im.paste(im.crop((300,501,850,560)),(300,413));self.assertIsNone(v.writer_warned_content_proof(im,FRAME,run))
        im=original();ImageDraw.Draw(im).rectangle((34,135,341,170),fill=(254,239,179));self.assertIsNone(v.writer_warned_content_proof(im,FRAME,run))

class RuntimeWait(unittest.TestCase):
    def run_probe(self,sequence,wrong_owner=False,wrong_hash=False,expect_success=True):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);work=root/'synthetic.docx';work.write_bytes(b'only synthetic fixture');sha=hashlib.sha256(work.read_bytes()).hexdigest()
            calls=[];screens=[];count=[0]
            def cmd(*args,**kw):
                calls.append(args[0])
                if args[0]=='xwininfo':
                    return '  Absolute upper-left X:  1\n  Absolute upper-left Y:  28\n  Width: 1278\n  Height: 695\n  Map State: IsViewable\n'
                if args[0]=='scrot':
                    i=min(count[0],len(sequence)-1);count[0]+=1;shutil.copyfile(sequence[i],args[1]);return ''
                self.fail('unexpected GUI action '+args[0])
            def owned():
                return dict(WRITER,identity='b'*64) if wrong_owner and count[0]>=1 else WRITER
            def mocked_ocr(image,frame,run):
                q=v.writer_warning_region(image,frame)
                return dict(q,warning_exact=True,heading_exact_twice=True,body_exact_numbered=[1,2]) if q and q['warning_band'] else None
            with patch.object(guest,'CACHE',root),patch.object(guest,'active_window',lambda:WRITER['wid']),patch.object(guest,'command',cmd),patch.object(guest,'ready',lambda:None),patch.object(guest,'saved_screen',lambda name,p:screens.append(name)),patch.object(guest,'workload_phase',lambda *a,**k:None),patch.object(guest.time,'sleep',lambda _:None),patch.object(v,'writer_warned_content_proof',mocked_ocr):
                if expect_success:
                    self.assertEqual(guest.observe_native_writer(WRITER,owned,work,sha),'owned-writer-warning-body-dual-exact')
                else:
                    with self.assertRaises(RuntimeError):guest.observe_native_writer(WRITER,owned,work,('f'*64 if wrong_hash else sha))
            self.assertTrue(all(x in ('xwininfo','scrot') for x in calls))
            return screens
    def test_waits_for_warning_then_two_stable_and_final_no_click(self):
        shots=self.run_probe([BEFORE,AFTER,RECHECK,RECHECK])
        self.assertEqual(shots,['workload-doc-before-warning','workload-doc-preflight','workload-doc-preflight-recheck','workload-doc-preflight-final'])
    def test_reject_wrong_owner_or_path_hash(self):
        self.assertEqual(self.run_probe([BEFORE,AFTER],wrong_owner=True,expect_success=False),['workload-doc-before-warning'])
        self.assertEqual(self.run_probe([AFTER],wrong_hash=True,expect_success=False),[])
    def test_never_accept_no_warning_or_disappearing_warning(self):
        self.assertEqual(self.run_probe([BEFORE],expect_success=False),['workload-doc-before-warning'])
        self.assertEqual(self.run_probe([AFTER,BEFORE],expect_success=False),[])

if __name__=='__main__':unittest.main()
