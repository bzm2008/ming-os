"""Closed candidate pin and finite evidence schema; no actual user content."""
import re,json
from pathlib import Path
SOURCE='88076bee2dadcfba1982806bf683d6c0692c1ca5'
RUN='52740452920'
DIGEST='1ebe2a28d550d6cc372dcab3c2760f5a060fc0b1cc500bc9ec6fd3a421723896'
BYTES=1838112768
DMI='MingQAMonitor21'
LIB='/usr/local/lib/ming-qa-monitor21'
STATE='/home/mingtester/.cache/ming-qa-monitor21.jsonl'
KINDS=('search','care','monitor','other','missing')
SEMANTICS=('unavailable','ready','wrong-query','wrong-result','unselected','not-search')
KEYS=('meta_l+spc','ctrl+a','ret','esc','alt+f4',*set('mingcaremonitor'))

def require(ok):
    if not ok:raise RuntimeError('monitor QA guard')

def pin(raw):
    require(raw==f'{RUN} {SOURCE} {DIGEST} {BYTES}\n')
    return RUN,SOURCE,DIGEST,BYTES

def parse(raw):
    require(0<len(raw)<=131072); rows=[]; prev=0
    for line in raw.splitlines():
        x=json.loads(line); require(type(x) is dict and set(x)=={'at_ms','active','focus','same_active_focus','focus_raw_is_top','active_owned','focus_owned','search_owner_generation','visible_search','semantic'}
            and type(x['at_ms']) is int and prev<x['at_ms']<10**13 and x['active'] in KINDS and x['focus'] in KINDS
            and all(type(x[k]) is bool for k in ('same_active_focus','focus_raw_is_top','active_owned','focus_owned','visible_search'))
            and x['semantic'] in SEMANTICS and type(x['search_owner_generation']) is int and 0<=x['search_owner_generation']<=64 and len(rows)<450)
        rows.append(x);prev=x['at_ms']
    require(bool(rows));return rows


def owns(row,kind):
    return row['active']==row['focus']==kind and row['active_owned'] and row['focus_owned'] and row['same_active_focus']


def lifecycle(attempt, rows, taps):
    # The fixed host capture times refer to real QMP frames and the fixed key
    # trace. Require correlated ordinary user witness on *each* attempt, not
    # just any monitor seen elsewhere during the session.
    start=attempt['query_at_ms'];end=attempt['enter_at_ms'];shown=attempt['monitor_at_ms']
    care_enter=attempt['care_enter_at_ms'];care_close=attempt['care_close_at_ms']
    require(care_enter<=attempt['care_at_ms']<=care_close<=start<=attempt['confirmed_at_ms']<=end<=shown)
    require(len([r for r in taps if r['key']=='ret' and r['at_ms']==care_enter])==1 and
            len([r for r in taps if r['key']=='alt+f4' and r['at_ms']==care_close])==1)
    care=any(care_enter<r['at_ms']<=care_close and owns(r,'care') for r in rows)
    enter=[r for r in taps if r['key']=='ret' and r['at_ms']==end]
    require(len(enter)==1)
    candidates=[r for r in rows if start<=r['at_ms']<=end and owns(r,'search') and r['visible_search'] and r['search_owner_generation']>0]
    if not candidates:return {'care_owned':care,'search_owned':False,'semantic':'unobserved','monitor_owned':False,'passed':False}
    latest=candidates[-1]
    # An accessibility contradiction from a real exposed result fails; if the
    # API isn't exposed the exact visual gate remains necessary and sufficient
    # for semantics. Do not use accessibility to waive any visual gate.
    semantics=[r['semantic'] for r in candidates if r['semantic'] not in ('not-search','unavailable')]
    semantic=semantics[-1] if semantics else 'unavailable'
    owner_fresh=end-latest['at_ms']<=2200 and not any(
        not owns(r,'search') or not r['visible_search']
        for r in rows if latest['at_ms']<r['at_ms']<end)
    monitor=any(end<r['at_ms']<=shown+2200 and owns(r,'monitor') for r in rows)
    return {'care_owned':care,'search_owned':owner_fresh,'semantic':semantic,'monitor_owned':monitor,
            'passed':care and owner_fresh and semantic in ('ready','unavailable') and monitor}
