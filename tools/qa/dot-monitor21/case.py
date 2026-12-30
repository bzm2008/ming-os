"""Strict fixed synthetic focus protocol; a single guest monotonic time domain."""
import re,json,hashlib
SOURCE='e3501aef77d875a821be303857087dfcc8965f16'
RUN='52762630776'
DIGEST='6bba8009167d08dccd5dbf487a099a684f288ea7af5e168b9235628b870acfc8'
BYTES=1837950976
DMI='MingQAMonitor22'
LIB='/usr/local/lib/ming-qa-monitor22'
STATE='/home/mingtester/.cache/ming-qa-monitor22.jsonl'
PARTIAL_STATE='/home/mingtester/.cache/ming-qa-monitor22-partial.json'
PORT_NAME='org.ming.qa.focus22'
PORT='/dev/virtio-ports/'+PORT_NAME
KINDS=('search','care','monitor','other','missing')
SEMANTICS=('unavailable','ready','wrong-query','wrong-result','unselected','not-search')
KEYS=('meta_l+spc','ctrl+a','esc',*set('mingcaremonitor'))
ACTIONS=('care-enter','care-close','monitor-enter','monitor-close')*2
STATUSES=('passed','rejected','timeout','input-error')
FRAME_SHA=re.compile('[0-9a-f]{64}')

def require(ok):
    if not ok:raise RuntimeError('monitor QA guard')

def pin(raw):
    require(raw==f'{RUN} {SOURCE} {DIGEST} {BYTES}\n')
    return RUN,SOURCE,DIGEST,BYTES

def encode_request(seq,action,frame_sha):
    require(type(seq) is int and 1<=seq<=len(ACTIONS) and action==ACTIONS[seq-1] and type(frame_sha) is str and FRAME_SHA.fullmatch(frame_sha))
    return f'Q22 {seq} {action} {frame_sha}\n'.encode('ascii')

def decode_request(raw,expected):
    require(type(raw) is bytes and 0<len(raw)<=96)
    m=re.fullmatch(rb'Q22 ([1-8]) ([a-z-]{1,20}) ([0-9a-f]{64})\n',raw)
    require(m is not None)
    seq=int(m[1]);action=m[2].decode();sha=m[3].decode()
    require(seq==expected and encode_request(seq,action,sha)==raw)
    return seq,action,sha

def encode_ack(seq,status):
    require(type(seq) is int and 1<=seq<=len(ACTIONS) and status in STATUSES)
    return f'Q22 {seq} {status}\n'.encode('ascii')

def decode_ack(raw,expected):
    require(type(raw) is bytes and len(raw)<=32)
    m=re.fullmatch(rb'Q22 ([1-8]) ([a-z-]+)\n',raw);require(m)
    seq=int(m[1]);status=m[2].decode();require(seq==expected and encode_ack(seq,status)==raw)
    return status

def snapshot_valid(x):
    require(type(x) is dict and set(x)=={'mono_ms','active','focus','same_active_focus','focus_raw_is_top','active_owned','focus_owned',
              'search_owner_generation','visible_search','semantic','window_identity','target_visible'}
            and type(x['mono_ms']) is int and 0<x['mono_ms']<10**13 and x['active'] in KINDS and x['focus'] in KINDS
            and all(type(x[k]) is bool for k in ('same_active_focus','focus_raw_is_top','active_owned','focus_owned','visible_search'))
            and x['semantic'] in SEMANTICS and type(x['search_owner_generation']) is int and 0<=x['search_owner_generation']<=64
            and type(x['window_identity']) is str and (x['window_identity']=='' or FRAME_SHA.fullmatch(x['window_identity']))
            and (x['target_visible'] is None or type(x['target_visible']) is bool))
    return x

def owns(row,kind):
    return row['active']==row['focus']==kind and row['active_owned'] and row['focus_owned'] and row['same_active_focus'] and bool(row['window_identity'])

def before_ok(action,state,close_identity=None):
    target=action.split('-',1)[0]
    if action.endswith('enter'):
        return (owns(state,'search') and state['visible_search'] and state['search_owner_generation']>0
                and state['target_visible'] is False and (target!='monitor' or state['semantic'] in ('ready','unavailable')))
    return owns(state,target) and state['target_visible'] is True and (close_identity is None or state['window_identity']==close_identity)

def after_ok(action,state,before):
    target=action.split('-',1)[0]
    if action.endswith('enter'):
        return (owns(state,target) and state['target_visible'] is True and not state['visible_search']
                and state['window_identity']!=before['window_identity'])
    return state['target_visible'] is False and not owns(state,target)

def execute_action(seq,action,frame_sha,snapshot,send_key,clock,sleep,persist,checkpoint=lambda *_:None,close_identity=None):
    """Run only the fixed real XTest key through an ordinary user.

    The before/press/done/after timestamps are guest monotonic milliseconds,
    with no cross-clock event comparison. Refuse wrong focus or an existing
    target before issuing Enter; never execute an application directly.
    """
    encode_request(seq,action,frame_sha)
    target=action.split('-',1)[0]
    require((action.endswith('enter') and close_identity is None) or
            (action.endswith('close') and isinstance(close_identity,str) and FRAME_SHA.fullmatch(close_identity)))
    before=snapshot(target,action.endswith('enter') and target=='monitor')
    snapshot_valid(before)
    row={'seq':seq,'action':action,'frame_sha':frame_sha,'first_before':before,'before':before,'expected_close_identity':close_identity,'input_at_ms':None,
         'input_done_ms':None,'after':[],'status':'rejected'}
    checkpoint('preflight',row)
    if not before_ok(action,before,close_identity):
        persist(row);return row
    # The partial record can take disk time. Re-observe synchronously after
    # writing it and immediately before the real key, never reuse stale focus.
    before=snapshot(target,action.endswith('enter') and target=='monitor')
    snapshot_valid(before);row['before']=before
    initial=row['first_before']
    if not before_ok(action,before,close_identity) or before['window_identity']!=initial['window_identity'] or (
            action.endswith('enter') and before['search_owner_generation']!=initial['search_owner_generation']):
        persist(row);return row
    row['input_at_ms']=clock()
    try:
        sent=send_key('Return' if action.endswith('enter') else 'Alt+F4')
    except Exception:sent=False
    row['input_done_ms']=clock()
    checkpoint('after-input',row)
    if not sent:
        row['status']='input-error';persist(row);return row
    row['status']='timeout'
    deadline=clock()+13000
    while clock()<=deadline and len(row['after'])<80:
        state=snapshot(target,False);snapshot_valid(state)
        if state['mono_ms']>deadline:break
        # Record only finite actual state transitions/heartbeats.
        row['after'].append(state);checkpoint('observation',row)
        if after_ok(action,state,before):
            row['status']='passed';break
        sleep(.2)
    persist(row);return row

def parse(raw):
    require(type(raw) is bytes and 0<len(raw)<=512*1024)
    rows=[];prev=0
    for line in raw.splitlines():
        x=json.loads(line)
        require(type(x) is dict and set(x)=={'seq','action','frame_sha','first_before','before','expected_close_identity','input_at_ms','input_done_ms','after','status'}
                and x['seq']==len(rows)+1 and x['status'] in STATUSES and type(x['after']) is list and len(x['after'])<=80)
        encode_request(x['seq'],x['action'],x['frame_sha'])
        first=snapshot_valid(x['first_before']);b=snapshot_valid(x['before'])
        require(prev<first['mono_ms']<=b['mono_ms'])
        ci=x['expected_close_identity']
        if x['action'].endswith('close'):
            require(bool(rows) and rows[-1]['status']=='passed' and rows[-1]['action']==x['action'].replace('-close','-enter')
                    and ci==rows[-1]['after'][-1]['window_identity'] and bool(FRAME_SHA.fullmatch(ci)))
        else:require(ci is None)
        expected=before_ok(x['action'],first,ci) and before_ok(x['action'],b,ci) and b['window_identity']==first['window_identity'] and (
            not x['action'].endswith('enter') or b['search_owner_generation']==first['search_owner_generation'])
        if x['status']=='rejected':
            require(not expected and x['input_at_ms'] is None and x['input_done_ms'] is None and not x['after']);prev=b['mono_ms']
        else:
            require(expected and type(x['input_at_ms']) is int and type(x['input_done_ms']) is int and
                    b['mono_ms']<=x['input_at_ms']<=x['input_done_ms']<=b['mono_ms']+2200)
            prev=x['input_done_ms']
            for a in x['after']:
                snapshot_valid(a);require(prev<=a['mono_ms']<=x['input_done_ms']+14000);prev=a['mono_ms']
            if x['status']=='passed':require(bool(x['after']) and after_ok(x['action'],x['after'][-1],b))
            elif x['status']=='timeout':require(not any(after_ok(x['action'],a,b) for a in x['after']))
            else:require(x['status']=='input-error' and not x['after'])
        rows.append(x)
        if x['status']!='passed':break
    require(len(rows)==len(raw.splitlines()) and 0<len(rows)<=len(ACTIONS))
    return rows

def lifecycle(attempt,rows,acks):
    # Match actual visual-host frame digests to the *same guest* monotonic
    # command receipt. No subtraction of host and guest wall clocks.
    first=(attempt['attempt']-1)*4
    intended=('care-enter','care-close','monitor-enter','monitor-close')
    witness=rows[first:first+4];received=acks[first:first+4]
    if len(witness)!=4 or len(received)!=4:return {'care_owned':False,'search_owned':False,'monitor_owned':False,'semantic':'unobserved','passed':False}
    for i,(r,a,name) in enumerate(zip(witness,received,intended),first+1):
        require(r['seq']==a['seq']==i and r['action']==a['action']==name
                and r['frame_sha']==a['frame_sha'] and r['status']==a['status'])
    care=all(r['status']=='passed' for r in witness[:2])
    enter=witness[2];closed=witness[3]
    search=before_ok('monitor-enter',enter['before'])
    monitor=enter['status']=='passed' and closed['status']=='passed' and bool(enter['after']) and closed['before']['window_identity']==enter['after'][-1]['window_identity']
    semantic=enter['before']['semantic']
    return {'care_owned':care,'search_owned':search,'monitor_owned':monitor,'semantic':semantic,
            'passed':care and search and monitor and semantic in ('ready','unavailable')}
