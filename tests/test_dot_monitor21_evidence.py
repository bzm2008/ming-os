from pathlib import Path
import sys,json,unittest
D=Path(__file__).resolve().parents[1]/'tools/qa/dot-monitor21';sys.path.insert(0,str(D));import case as m
class Diagnostic(unittest.TestCase):
 def test_exact_pin(self):
  self.assertEqual(m.pin((D/'request').read_text())[0],m.RUN)
  for bad in ((D/'request').read_text().replace(m.SOURCE,'f'*40),(D/'request').read_text().replace(str(m.BYTES),'1838112769')):
   with self.assertRaises(RuntimeError):m.pin(bad)
 def test_evidence_only(self):
  good=dict(at_ms=1,active='search',focus='search',same_active_focus=True,focus_raw_is_top=True,active_owned=True,focus_owned=True,search_owner_generation=1,visible_search=True)
  self.assertEqual(m.parse(json.dumps(good).encode()),[good])
  for bad in ({**good,'title':'private'},{**good,'active':'private'},{**good,'search_owner_generation':'secret'},{**good,'at_ms':0}):
   with self.assertRaises(RuntimeError):m.parse(json.dumps(bad).encode())
  with self.assertRaises(RuntimeError):m.parse((json.dumps(good)+'\n'+json.dumps(good)).encode())
if __name__=='__main__':unittest.main()
