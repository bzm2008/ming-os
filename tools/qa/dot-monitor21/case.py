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
KEYS=('meta_l+spc','ctrl+a','ret','esc','alt+f4',*set('mingcaremonitor'))

def require(ok):
    if not ok:raise RuntimeError('monitor QA guard')

def pin(raw):
    require(raw==f'{RUN} {SOURCE} {DIGEST} {BYTES}\n')
    return RUN,SOURCE,DIGEST,BYTES

def parse(raw):
    require(0<len(raw)<=131072); rows=[]; prev=0
    for line in raw.splitlines():
        x=json.loads(line); require(type(x) is dict and set(x)=={'at_ms','active','focus','same_active_focus','focus_raw_is_top','active_owned','focus_owned','search_owner_generation','visible_search'}
            and type(x['at_ms']) is int and prev<x['at_ms']<10**13 and x['active'] in KINDS and x['focus'] in KINDS
            and all(type(x[k]) is bool for k in ('same_active_focus','focus_raw_is_top','active_owned','focus_owned','visible_search'))
            and type(x['search_owner_generation']) is int and 0<=x['search_owner_generation']<=64 and len(rows)<450)
        rows.append(x);prev=x['at_ms']
    require(bool(rows));return rows
