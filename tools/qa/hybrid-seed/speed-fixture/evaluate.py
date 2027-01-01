import sys,json,re
from pathlib import Path
w=Path(sys.argv[1])
def rows(path,event):
 return [r for line in path.read_text().splitlines() if line.startswith("{") for r in [json.loads(line)] if r.get("event")==event]
[r]=rows(w/"browser.log","complete");s=rows(w/"seed.log","metrics")
exp=json.loads((w/"identity.json").read_text())
assert r["bytes"]==exp["size"] and r["sha256"]==exp["sha256"] and r["udp"] and r["channels"]==1
assert s and s[-1]["transport"]["webrtc"]==exp["size"] and all(k=="webrtc" or n==0 for k,n in s[-1]["transport"].items())
assert len(r["opfsWriteMs"])==4 and len(rows(w/"seed.log","stopped"))==1
ping=(w/"ping.log").read_text();m=re.search(r"= [\d.]+/([\d.]+)/",ping)
q=json.loads((w/"qdisc.json").read_text())
browser_rss=[int(v) for v in (w/"browser-rss.log").read_text().splitlines() if v.isdigit()]
assert browser_rss and max(browser_rss)>0
block=int(sys.argv[4])*1024
assert r["maxPayloadBlock"]==block and r["messages"]==r["bytes"]//block, (r["maxPayloadBlock"],r["messages"],block)
r.update({"event":"report","test_rtt_target_ms":int(sys.argv[2]),"sender_buffer_threshold_kib":int(sys.argv[3]),"request_block_kib":int(sys.argv[4]),"repeat":int(sys.argv[5]),"variant":sys.argv[6],"peak_browser_namespace_sum_rss_kib":max(browser_rss),"ping_rtt_avg_ms":float(m.group(1)),"peak_seed_rss":max(x["rss"] for x in s),"seed_metrics":len(s),"qdisc":q})
dynamic=sys.argv[7]=='1'
assert exp['dynamic']==dynamic
if sys.argv[6]=='adaptive':
 assert r['adaptiveSamples']>0
 if dynamic:
  assert (w/'phase.log').read_text().splitlines()==['low-on','high-off','low-reenabled','unknown-off','low-reacquired']
 elif int(sys.argv[2])==20:
  assert r['enabledSamples']>0
 else:
  assert r['enabledSamples']==0 and r['adaptiveFloorUses']==0
else:
 assert r['adaptiveSamples']==0 and r['enabledSamples']==0 and r['adaptiveFloorUses']==0
r['dynamic']=dynamic
print(json.dumps(r,indent=2))
