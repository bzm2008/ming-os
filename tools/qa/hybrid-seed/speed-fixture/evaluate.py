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
r.update({"event":"report","test_rtt_target_ms":int(sys.argv[2]),"sender_buffer_threshold_kib":int(sys.argv[3]),"ping_rtt_avg_ms":float(m.group(1)),"peak_seed_rss":max(x["rss"] for x in s),"seed_metrics":len(s),"qdisc":q})
print(json.dumps(r,indent=2))
