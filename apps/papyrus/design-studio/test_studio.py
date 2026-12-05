import json, os
from pathlib import Path
import tempfile
import unittest
from io import BytesIO
from engine import Studio, import_design, model_fields, graphic, render
from serve import dispatch, OpenDesignCatalog, plan
from pptx import Presentation

class StudioTests(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
  self.s=Studio(Path(self.tmp.name)/'store')
 def test_snapshot_copy_and_revision(self):
  p=self.s.create({'kind':'brand','title':'品牌纸'})
  a=self.s.copy(p['id'],'asset')
  r=self.s.revise(p['id'],p['rev'],{'title':'新版'})
  self.assertEqual(self.s.get(a['id'])['title'],'品牌纸')
  self.assertEqual(self.s.copy(a['id'],'project')['title'],'品牌纸 · 副本')
  self.assertEqual(Studio(self.s.root).get(r['id'])['title'],'新版')
  with self.assertRaisesRegex(ValueError,'别处更新'):self.s.revise(p['id'],1,{'title':'旧值'})
 def test_import_genuine_format(self):
  self.assertEqual(import_design(Path(__file__).with_name('DESIGN.md').read_text(encoding='utf-8'))['primary'],'#285f47')
  p=os.environ.get('OD_DESIGN_FIXTURE')
  if p:
   result=import_design(Path(p).read_text())
   self.assertIn('accent',result)
 def test_output_payload_never_executes(self):
  p=self.s.create({'kind':'poster','title':'<script>1</script>'})
  self.assertIn('&lt;script&gt;',graphic(p))
  self.assertNotIn('<script>',render(p,'html')[0].decode())
  with self.assertRaises(ValueError):model_fields({'kind':'poster','primary':'url(http://test)'})
  with self.assertRaises(ValueError):OpenDesignCatalog('http://example.com:3333')
 def test_pptx_contains_editable_text_and_shapes(self):
  p=self.s.create({'kind':'slide','title':'可编辑发布会','sub':'颜色与文字分开'})
  b,_=render(p,'pptx')
  slide=Presentation(BytesIO(b)).slides[0]
  self.assertEqual(len(slide.shapes),4)
  self.assertEqual(slide.shapes[2].text,'可编辑发布会')
 def test_proposal_not_write_and_context_is_opt_in(self):
  requests=[]
  def mock(method,route,payload):
   requests.append(json.loads(payload['messages'][-1]['content']))
   return {'choices':[{'message':{'content':json.dumps({'reply':'一个方向','proposal':{'kind':'poster','title':'概念海报'}})}}]}
  local=self.s.create({'kind':'poster','title':'敏感标题'})
  p=dispatch(self.s,'chat',{'message':'生成一个','id':local['id'],'attach':False},transport=mock)
  self.assertEqual(p['proposal']['title'],'概念海报');self.assertNotIn('敏感标题',str(requests))
  self.assertEqual(len(self.s.list('project')),1)
 def test_create_all_office_formats_and_reopen_same_copy(self):
  seen=[]
  opener=lambda path,kind:seen.append((path,kind))
  docs=[dispatch(self.s,'office',{'kind':kind},open_office=opener) for kind in ('docx','xlsx','pptx','pdf')]
  self.assertEqual([kind for _,kind in seen],['docx','xlsx','pptx','pdf'])
  self.assertTrue(all(p.exists() and p.suffix=='.'+kind for p,kind in seen))
  original=seen[0][0]
  dispatch(self.s,'office-open',{'id':docs[0]['id']},open_office=opener)
  self.assertEqual(seen[-1][0],original)
  self.assertEqual(len(dispatch(self.s,'state',{})['office']),4)
 def test_new_does_not_allow_external_or_executable_fields(self):
  with self.assertRaises(ValueError):self.s.create({'kind':'poster','html':'<script/>'})
  with self.assertRaises(ValueError):self.s.get('../../etc/passwd')

if __name__=='__main__':unittest.main()
