from pathlib import Path
import sys,json,unittest,socket
D=Path(__file__).resolve().parents[1]/'tools/qa/dot-monitor21';sys.path.insert(0,str(D))
import case as m
import semantic
import guest

DIG='f'*64

class ClockFixture:
    def __init__(self):self.t=1000;self.kind='search';self.target_visible=False;self.semantic='unavailable';self.sent=[];self.rows=[];self.partial=[]
    def clock(self):self.t+=10;return self.t
    def sleep(self,n):self.t+=round(n*1000)
    def snap(self,target,semantic_requested=False):
        now=self.clock();k=self.kind;owned=k in ('search','care','monitor')
        return dict(mono_ms=now,active=k,focus=k,same_active_focus=owned,focus_raw_is_top=owned,active_owned=owned,focus_owned=owned,
                    search_owner_generation=1,visible_search=k=='search',semantic=self.semantic if k=='search' else 'not-search',
                    window_identity={'search':'a'*64,'care':'b'*64,'monitor':'c'*64}.get(k,''),target_visible=self.target_visible)
    def press(self,key):
        self.sent.append(key)
        if key=='Return':self.kind=self.target;self.target_visible=True
        elif key=='Alt+F4':self.kind='missing';self.target_visible=False
        self.clock();return True
    def persist(self,row):self.rows.append(json.loads(json.dumps(row)))
    def checkpoint(self,phase,row):self.partial.append((phase,json.loads(json.dumps(row))))
    def action(self,seq,action,frame=DIG,snapshot=None,send=None):
        self.target=action.split('-',1)[0]
        if action.endswith('enter'):self.kind='search';self.target_visible=False
        ci=self.rows[-1]['after'][-1]['window_identity'] if action.endswith('close') else None
        return m.execute_action(seq,action,frame,snapshot or self.snap,send or self.press,self.clock,self.sleep,self.persist,self.checkpoint,ci)

def serialize(rows):return ('\n'.join(json.dumps(x) for x in rows)+'\n').encode()

class Diagnostic(unittest.TestCase):
 def test_exact_pin(self):
  self.assertEqual(m.pin((D/'request').read_text())[0],m.RUN)
  for bad in ((D/'request').read_text().replace(m.SOURCE,'f'*40),(D/'request').read_text().replace(str(m.BYTES),str(m.BYTES+1))):
   with self.assertRaises(RuntimeError):m.pin(bad)

 def test_protocol_fixed_eight_only_and_actual_socketpair_io(self):
  a,b=socket.socketpair()
  try:
   for seq,action in enumerate(m.ACTIONS,1):
    a.sendall(m.encode_request(seq,action,DIG))
    self.assertEqual(m.decode_request(guest.read_request(b.fileno()),seq),(seq,action,DIG))
    guest.write_ack(b.fileno(),m.encode_ack(seq,'passed'))
    self.assertEqual(a.recv(32),m.encode_ack(seq,'passed'))
   self.assertEqual(len(m.ACTIONS),8)
  finally:a.close();b.close()
  for raw in (b'Q22 1 shell '+DIG.encode()+b'\n',b'Q22 1 care-close '+DIG.encode()+b'\n',
              b'Q22 2 care-close '+DIG.encode()+b'\n',b'Q22 1 care-enter /tmp/secret\n',b'Q22 1 care-enter '+DIG.encode()+b'\nextra'):
   with self.assertRaises(RuntimeError):m.decode_request(raw,1)
  for raw in (b'Q22 1 arbitrary\n',b'Q22 2 passed\n',b'Q22 1 passed\nextra'):
   with self.assertRaises(RuntimeError):m.decode_ack(raw,1)

 def test_guest_monotonic_eight_real_protocol_intents_two_lifecycles(self):
  f=ClockFixture()
  for seq,action in enumerate(m.ACTIONS,1):
   row=f.action(seq,action)
   self.assertEqual(row['status'],'passed')
   self.assertLessEqual(row['before']['mono_ms'],row['input_at_ms'])
   self.assertLessEqual(row['input_done_ms'],row['after'][-1]['mono_ms'])
  self.assertEqual(f.sent,['Return','Alt+F4','Return','Alt+F4']*2)
  self.assertTrue(any(x[0]=='after-input' for x in f.partial))
  rows=m.parse(serialize(f.rows));acks=[{k:r[k] for k in ('seq','action','frame_sha','status')} for r in rows]
  for n in (1,2):
   result=m.lifecycle({'attempt':n},rows,acks);self.assertTrue(result['passed']);self.assertEqual(result['semantic'],'unavailable')
  self.assertFalse(m.lifecycle({'attempt':2},rows,acks[:5])['passed'])
  with self.assertRaises(RuntimeError):m.lifecycle({'attempt':1},rows,[{**acks[0],'frame_sha':'0'*64},*acks[1:]])
  # A missing or wrong window is not a completed lifecycle.
  bad=json.loads(json.dumps(rows));bad[2]['after'][-1]['active']='other'
  with self.assertRaises(RuntimeError):m.parse(serialize(bad))

 def test_reject_wrong_search_owner_selection_target_and_first_loss(self):
  for change in ({'active':'other'}, {'focus':'other'}, {'active_owned':False},{'same_active_focus':False},
                 {'visible_search':False},{'target_visible':True},{'search_owner_generation':0}):
   f=ClockFixture()
   row=f.action(1,'care-enter',snapshot=lambda t,s:{**f.snap(t,s),**change})
   self.assertEqual(row['status'],'rejected');self.assertEqual(f.sent,[]);self.assertEqual(m.parse(serialize(f.rows))[0]['status'],'rejected')
  for semantic_state in ('wrong-query','wrong-result','unselected'):
   f=ClockFixture();f.action(1,'care-enter');f.action(2,'care-close')
   f.semantic=semantic_state;row=f.action(3,'monitor-enter')
   self.assertEqual(row['status'],'rejected');self.assertEqual(len(f.sent),2)
   self.assertEqual(m.parse(serialize(f.rows))[-1]['status'],'rejected')
  # A first loss is not silently repaired merely because a second snapshot
  # would show a search window.
  f=ClockFixture()
  def wrong_first(t,s):return {**f.snap(t,s),'same_active_focus':False}
  self.assertEqual(f.action(1,'care-enter',snapshot=wrong_first)['status'],'rejected')
  self.assertEqual(f.sent,[])
  # Don't close an unexpected different same-role window.
  f=ClockFixture();f.action(1,'care-enter')
  row=f.action(2,'care-close',snapshot=lambda t,s:{**f.snap(t,s),'window_identity':'d'*64})
  self.assertEqual(row['status'],'rejected');self.assertEqual(f.sent,['Return'])
  self.assertEqual(m.parse(serialize(f.rows))[-1]['status'],'rejected')

 def test_actual_send_failure_and_missing_target_never_pass(self):
  f=ClockFixture();r=f.action(1,'care-enter',send=lambda key:False)
  self.assertEqual(r['status'],'input-error');self.assertEqual(m.parse(serialize(f.rows))[-1]['status'],'input-error')
  f=ClockFixture()
  def no_window(key):
   f.sent.append(key);f.kind='missing';f.target_visible=False;return True
  r=f.action(1,'care-enter',send=no_window)
  self.assertEqual(r['status'],'timeout');self.assertEqual(m.parse(serialize(f.rows))[-1]['status'],'timeout')
  self.assertEqual(f.sent,['Return'])
  r['status']='passed'
  with self.assertRaises(RuntimeError):m.parse(serialize([r]))

 def test_guest_clock_not_cross_vm_walltime(self):
  f=ClockFixture();r=f.action(1,'care-enter')
  # Absolute host clock values do not participate. A tampered monotonic
  # observation before the guest key is rejected, not accepted by tolerance.
  raw=json.loads(json.dumps(r));raw['after'][0]['mono_ms']=raw['input_at_ms']-1
  with self.assertRaises(RuntimeError):m.parse(serialize([raw]))
  self.assertTrue(m.parse(serialize([r]))[0]['status']=='passed')

 def test_actual_semantic_contract_and_unavailable(self):
  self.assertEqual(semantic.classify('mingmonitor',[['铭察 · 任务管理器','应用']],1),'ready')
  self.assertEqual(semantic.classify('mingmonitor',[['铭卫 · 电脑管家']],1),'wrong-result')
  self.assertEqual(semantic.classify('mingmonitor',[['铭察 · 任务管理器'],['铭卫 · 电脑管家']],2),'wrong-result')
  self.assertEqual(semantic.classify('mingmonitor',[],1),'unselected')
  self.assertEqual(semantic.classify('mingmonito',[['铭察 · 任务管理器']],1),'wrong-query')
  self.assertEqual(semantic.classify(None,[],None),'unavailable')
  probe=semantic.Probe();self.assertEqual(probe.sample(0),'unavailable')
if __name__=='__main__':unittest.main()
