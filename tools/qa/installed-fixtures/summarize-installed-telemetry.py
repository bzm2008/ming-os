"""Summarize only real, complete 4 GiB guest memory samples for one test scenario."""
import argparse
import json
import math
from pathlib import Path

def summarize(rows, scenario, minimum_seconds=300, max_gap=8):
    if len(rows) < 3:
        raise ValueError('missing observation series')
    mem, ticks, times, counters, used = [], [], [], [], []
    totals=set()
    for row in rows:
        if row.get('mode')!='observed' or row.get('scenario')!=scenario:
            raise ValueError('wrong scenario or simulated samples')
        ts=float(row['elapsed_s'])
        boot=float(row['guest_uptime_s'])
        m=row['mem_kib']; c=row['vmstat']
        values=(m['MemTotal'],m['MemAvailable'],m['SwapTotal'],m['SwapFree'],
                c['oom_kill'],c['pswpin'],c['pswpout'])
        if not all(type(x) is int and x>=0 for x in values):
            raise ValueError('incomplete guest counters')
        total, available, sw, sw_free, oom, swap_in, swap_out=values
        if not (3*1024*1024<=total<=4*1024*1024 and available<=total and sw_free<=sw):
            raise ValueError('unexpected guest capacity or invalid counters')
        if not all(math.isfinite(x) and x>=0 for x in (ts,boot)):
            raise ValueError('invalid timestamps')
        totals.add(total);mem.append(available);times.append(ts);ticks.append(boot)
        counters.append((oom,swap_in,swap_out));used.append(sw-sw_free)
    if len(totals)!=1 or times[-1]-times[0]<minimum_seconds-0.25 or times[0]>3:
        raise ValueError('test duration or capacity not fixed')
    for i in range(1,len(rows)):
        if not 0<times[i]-times[i-1]<=max_gap or ticks[i]<ticks[i-1]:
            raise ValueError('recording gap, duplicate timestamp, or guest reboot')
        if any(a>b for a,b in zip(counters[i-1],counters[i])):
            raise ValueError('cumulative counters reset')
    return {'scenario':scenario,'guest_mem_total_kib':next(iter(totals)),
            'samples':len(mem),'observed_seconds':round(times[-1]-times[0],3),
            'minimum_available_kib':min(mem),'maximum_swap_used_kib':max(used),
            'new_oom_kills':counters[-1][0]-counters[0][0],
            'swap_in_pages':counters[-1][1]-counters[0][1],
            'swap_out_pages':counters[-1][2]-counters[0][2],
            'guest_config_note':'4096 MiB must also be proven from the independent host QMP receipt'}

if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('series',type=Path)
    p.add_argument('scenario')
    a=p.parse_args()
    try:
        print(json.dumps(summarize([json.loads(line) for line in a.series.read_text().splitlines()],
                                   a.scenario), indent=2))
    except (TypeError,KeyError,ValueError) as exc:
        p.exit(1,f'Invalid guest evidence: {exc}\n')
