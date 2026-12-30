"""Actual candidate23 screenshot replay; no QA reclassification of old CI."""
import hashlib,os,re,shutil,subprocess,sys,tempfile,unittest
from pathlib import Path
from PIL import Image,ImageDraw
ROOT=Path(__file__).resolve().parents[1]/'tools/qa/dot-feedback19'
sys.path.insert(0,str(ROOT))
import case as c
import setup
from unittest.mock import patch
import ui_evidence as v
FRAME=[0,0,1280,725]
ACTUAL=ROOT/'fixtures/actual23-writer.png'
RECHECK=ROOT/'fixtures/actual23-writer-recheck.png'
HEADING='铭 OS 27 中文日常办公验收'
BODY='本地合成文字，仅用于检验浏览器与文档同时运行。'
H1='中文日常办公验收'
def original():
    assert hashlib.sha256(ACTUAL.read_bytes()).hexdigest()=='78db94c19f46c61276427851ab5d6b1aa46dbcc9c77fa3cc5629db32ffd40640'
    return Image.open(ACTUAL).convert('RGB')
def actual_negative(which):
    im=original();d=ImageDraw.Draw(im)
    if which=='title-blank':d.rectangle((300,326,885,377),fill='white')
    elif which=='same-heading-no-body':d.rectangle((300,402,880,698),fill='white')
    elif which=='occluded':d.rectangle((250,270,950,580),fill=(180,180,180))
    elif which=='wrong-numbered-body':im.paste(im.crop((300,501,850,560)),(300,413))
    elif which=='wrong-title-body-visible':
        d.rectangle((300,326,875,377),fill='white')
        # Not a forged expected string: actual unrelated blue toolbar pixels
        # cannot satisfy heading text proof even when body remains.
        d.rectangle((315,337,740,369),fill=(24,55,81))
    return im

class NativeWriter(unittest.TestCase):
    def test_actual_visible_page_geometry_and_second_actual_frame(self):
        self.assertEqual(hashlib.sha256(RECHECK.read_bytes()).hexdigest(),'a0a3512d29ba54319bb2ad3adb33b2df31f5382c8365f377deaaeb5558776a02')
        r=v.writer_page_regions(ACTUAL,FRAME)
        self.assertEqual(r['page'],[195,217,1011,696]);self.assertEqual(r['heading'],[295,322,873,391]);self.assertEqual(r['body'],[301,397,869,570])
        self.assertTrue(v.stable_writer_content(ACTUAL,RECHECK,dict(r,heading_exact_twice=True,body_exact_numbered=[1,2])))
    def test_actual_negative_blank_obscured_missing_body(self):
        for name in ('title-blank','same-heading-no-body','occluded'):
            with self.subTest(name=name):self.assertIsNone(v.writer_page_regions(actual_negative(name),FRAME))
        self.assertIsNone(v.writer_page_regions(Image.new('RGB',(1280,800),'white'),FRAME))
    def test_exact_text_twice_and_two_exact_full_numbered_sentences(self):
        good='第1段: '+BODY+'\n第2段：'+BODY
        self.assertTrue(v.writer_text_exact(HEADING,H1,good))
        for a,b,z in ((H1,'中文日常办公验由',good),(H1,H1,'第3段: '+BODY+'\n第4段: '+BODY),(H1,H1,'第1段: 本地合成文宝，仅用于检验浏览器与文档同时运行。\n第2段:'+BODY),(H1,H1,'第1段:'+BODY),(H1,H1,good+'\n第1段:'+BODY),('工作稿.docx',H1,good)):
            self.assertFalse(v.writer_text_exact(a,b,z))
    def test_marks_are_not_document_text_and_real_image_immutable(self):
        im=Image.new('RGB',(3,1));im.putdata([(255,0,0),(15,38,84),(40,40,40)])
        self.assertEqual(list(v.writer_without_red_marks(im).getdata()),[(255,255,255),(15,38,84),(40,40,40)])
        self.assertEqual(list(im.getdata()),[(255,0,0),(15,38,84),(40,40,40)])
        self.assertEqual(hashlib.sha256(ACTUAL.read_bytes()).hexdigest(),'78db94c19f46c61276427851ab5d6b1aa46dbcc9c77fa3cc5629db32ffd40640')
    def test_screen_identity_geometry_changed_negative(self):
        r=v.writer_page_regions(ACTUAL,FRAME)
        self.assertFalse(v.stable_writer_content(ACTUAL,actual_negative('wrong-numbered-body'),dict(r,heading_exact_twice=True,body_exact_numbered=[1,2])))
        raw='  Absolute upper-left X:  0\n  Absolute upper-left Y:  0\n  Width: 1280\n  Height: 725\n  Map State: IsViewable\n'
        self.assertEqual(v.writer_frame_from_xwininfo(raw),FRAME)
        self.assertIsNone(v.writer_frame_from_xwininfo(raw.replace('IsViewable','IsUnMapped')))
        self.assertIsNone(v.writer_frame_from_xwininfo(raw.replace('Width: 1280','Width: 200')))
    def test_structural_probe_with_simulated_ocr_calls(self):
        calls=[]
        def fake(png,lang,psm):
            calls.append((lang,psm,len(png)))
            return HEADING if len(calls)<3 else '第1段:'+BODY+'\n第2段:'+BODY
        q=v.writer_content_proof(ACTUAL,FRAME,fake)
        self.assertTrue(q['heading_exact_twice']);self.assertEqual(q['body_exact_numbered'],[1,2])
        self.assertEqual([(k,p) for k,p,_ in calls],[('chi_sim+eng',6),('chi_sim',6),('chi_sim+eng',6)])
    @unittest.skipUnless(shutil.which('tesseract'),'Tesseract not installed on local preflight; separately replayed on Cloud')
    def test_actual_original_and_wrong_numbered_body_with_real_ocr(self):
        langs=subprocess.check_output(['tesseract','--list-langs'],text=True)
        self.assertIn('chi_sim',langs);self.assertIn('eng',langs)
        def run(png,lang,psm):
            cp=subprocess.run(['tesseract','stdin','stdout','-l',lang,'--psm',str(psm)],input=png,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,timeout=25)
            self.assertEqual(cp.returncode,0);return cp.stdout.decode('utf-8')
        self.assertTrue(v.writer_content_proof(ACTUAL,FRAME,run))
        self.assertIsNone(v.writer_content_proof(actual_negative('wrong-numbered-body'),FRAME,run))
        self.assertIsNone(v.writer_content_proof(actual_negative('wrong-title-body-visible'),FRAME,run))
    def test_root_setup_only_writes_identity_marker_without_packages(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp).resolve();lab=root/'lab';ready=lab/'ready.json';calls=[]
            with patch.object(setup,'LAB',lab),patch.object(setup,'READY',ready),patch.object(setup,'FAT',str(root/'missing-fat')),patch.object(setup,'guarded',lambda:None),patch.object(setup,'pkgstate',lambda:'absent'),patch.object(setup,'setup_phase',lambda *x:calls.append(x)):
                setup.create()
            self.assertEqual(set(x.name for x in lab.iterdir()),{'ready.json'})
            self.assertEqual(c.load_remaining_ready(ready,root,os.getuid()),{'workload_fixture':True,'source_commit':c.SOURCE})
            self.assertEqual(calls,[('identity','ready'),('ready',)])
    def test_only_workload_manifest_pin_and_events(self):
        self.assertEqual(c.EVENTS,('session','workload','done'))
        expected={'workload_fixture':True,'source_commit':c.SOURCE}
        self.assertEqual(c.remaining_manifest(expected),expected)
        for bad in (dict(expected,fixture_preinstalled=True),dict(expected,source_commit='a'*40),dict(expected,workload_fixture=False)):
            with self.assertRaises(RuntimeError):c.remaining_manifest(bad)
        with tempfile.TemporaryDirectory() as tmp:
            home=Path(tmp).resolve();p=home/'ready.json';p.write_text(__import__('json').dumps(expected));p.chmod(0o644)
            self.assertEqual(c.load_remaining_ready(p,home,os.getuid()),expected)
        self.assertEqual(c.pin((ROOT/'request').read_text()),(c.RUN,c.SOURCE,c.ISO_SHA,str(c.ISO_BYTES)))
        self.assertEqual(c.REMAIN_STAGES,('workload',))
        self.assertGreaterEqual(c.BUDGETS['workload'],300)

if __name__=='__main__':unittest.main()
