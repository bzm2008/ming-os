from pathlib import Path
import sys,json,unittest
D=Path(__file__).resolve().parents[1]/'tools/qa/dot-monitor21';sys.path.insert(0,str(D));import case as m
import semantic
class Diagnostic(unittest.TestCase):
 def test_exact_pin(self):
  self.assertEqual(m.pin((D/'request').read_text())[0],m.RUN)
  for bad in ((D/'request').read_text().replace(m.SOURCE,'f'*40),(D/'request').read_text().replace(str(m.BYTES),'1838112769')):
   with self.assertRaises(RuntimeError):m.pin(bad)
 def test_evidence_only(self):
  good=dict(at_ms=1,active='search',focus='search',same_active_focus=True,focus_raw_is_top=True,active_owned=True,focus_owned=True,search_owner_generation=1,visible_search=True,semantic='unavailable')
  self.assertEqual(m.parse(json.dumps(good).encode()),[good])
  for bad in ({**good,'semantic':'private'},{**good,'title':'private'},{**good,'active':'private'},{**good,'search_owner_generation':'secret'},{**good,'at_ms':0}):
   with self.assertRaises(RuntimeError):m.parse(json.dumps(bad).encode())
  with self.assertRaises(RuntimeError):m.parse((json.dumps(good)+'\n'+json.dumps(good)).encode())
 def test_correlated_lifecycle_strict_search_enter_monitor(self):
  row=dict(at_ms=100,active='search',focus='search',same_active_focus=True,focus_raw_is_top=True,active_owned=True,focus_owned=True,search_owner_generation=1,visible_search=True,semantic='ready')
  attempt=dict(care_enter_at_ms=10,care_at_ms=50,care_close_at_ms=80,query_at_ms=100,confirmed_at_ms=200,enter_at_ms=300,monitor_at_ms=500)
  pre=[dict(at_ms=10,key='ret'),dict(at_ms=80,key='alt+f4')]; tap=pre+[dict(at_ms=300,key='ret')]
  care={**row,'at_ms':55,'active':'care','focus':'care','visible_search':False,'semantic':'not-search'}
  monitor={**row,'at_ms':450,'active':'monitor','focus':'monitor','visible_search':False,'semantic':'not-search'}
  self.assertTrue(m.lifecycle(attempt,[care,row,monitor],tap)['passed'])
  self.assertFalse(m.lifecycle(attempt,[row,monitor],tap)['passed'])
  self.assertEqual(m.lifecycle(attempt,[care,{**row,'semantic':'unavailable'},monitor],tap)['semantic'],'unavailable')
  for actual in ('wrong-query','wrong-result','unselected'):
   self.assertFalse(m.lifecycle(attempt,[care,{**row,'semantic':actual},monitor],tap)['passed'])
  self.assertFalse(m.lifecycle(attempt,[care,row,{**row,'at_ms':250,'active':'other','focus':'other','visible_search':False},monitor],tap)['passed'])
  self.assertFalse(m.lifecycle(attempt,[care,row,{**monitor,'at_ms':299}],tap)['passed'])
  self.assertFalse(m.lifecycle(attempt,[care,row,{**monitor,'active_owned':False}],tap)['passed'])
  self.assertFalse(m.lifecycle(attempt,[care,row],tap)['passed'])
  with self.assertRaises(RuntimeError):m.lifecycle(attempt,[care,row,monitor],pre)
  self.assertFalse(m.lifecycle({**attempt,'enter_at_ms':2700,'monitor_at_ms':3000},[care,row,{**monitor,'at_ms':2800}],pre+[dict(at_ms=2700,key='ret')])['passed'])
 def test_actual_semantic_contract_and_unavailable(self):
  self.assertEqual(semantic.classify('mingmonitor',[['铭察 · 任务管理器','应用']],1),'ready')
  self.assertEqual(semantic.classify('mingmonitor',[['铭卫 · 电脑管家']],1),'wrong-result')
  self.assertEqual(semantic.classify('mingmonitor',[['铭察 · 任务管理器'],['铭卫 · 电脑管家']],2),'wrong-result')
  self.assertEqual(semantic.classify('mingmonitor',[],1),'unselected')
  self.assertEqual(semantic.classify('mingmonito',[['铭察 · 任务管理器']],1),'wrong-query')
  self.assertEqual(semantic.classify(None,[],None),'unavailable')
 def test_unavailable_probe_does_not_invent_result(self):
  probe=semantic.Probe();self.assertEqual(probe.sample(0),'unavailable')
if __name__=='__main__':unittest.main()
