"""Fail-closed reading of synthetic logs; no peer/IP/offer data exported."""
import json,sys
from pathlib import Path
root=Path(sys.argv[1])
want=json.loads((root/"identity.json").read_bytes())
def rows(file):
    out=[]
    for line in (root/file).read_text().splitlines():
        try: obj=json.loads(line)
        except ValueError: continue
        if isinstance(obj,dict):out.append(obj)
    return out
def single(file,event):
    [v]=[r for r in rows(file) if r.get("event")==event]
    return v
a=single("browser-rtc.log","complete")
b=single("native-tcp.log","complete")
u=single("native-utp.log","complete")
w=single("browser-webseed.log","complete")
for r in (a,b,u,w):
    assert r["sha256"]==want["sha256"] and r["infoHash"]==want["infohash"] and r["bytes"]==want["size"],"content/hash mismatch"
assert a["byWire"]["webrtc"]>=want["size"] and a["rtcBytes"]>=want["size"] and a["udp"] and a["rtcChannels"]>=1
assert b["mode"]=="tcp" and u["mode"]=="utp"
assert w["byWire"]["webSeed"]>=want["size"] and w["rtcBytes"]==0
seed=rows("seed.log")
ready=single("seed.log","ready")
assert ready["uploadLimit"]==12582912 and ready["tcp"] and ready["utp"] and ready["webrtc"] and ready["infohash"]==want["infohash"]
snapshots=[r for r in seed if r.get("event")=="metrics"]
assert snapshots and max(r["rss"] for r in snapshots)<300*1024**2,"service memory exceeds deployment budget"
def value(r,t):
    return sum(n for kind,n in r["transport"].items() if kind.startswith(t))
primary=[]
overlap=0
for before,after in zip(snapshots,snapshots[1:]):
    rtc=value(after,"webrtc")-value(before,"webrtc")
    tcp=value(after,"tcp")-value(before,"tcp")
    if rtc>0 or tcp>0:
        primary.append((before,after,rtc+tcp))
        overlap+=int(rtc>0 and tcp>0)
assert primary and overlap>=2,"native/browser simultaneous serving not proven"
duration=(primary[-1][1]["ms"]-primary[0][0]["ms"])/1000
bytes_sent=sum(x[2] for x in primary)
rate=bytes_sent/duration
limit=ready["uploadLimit"]
assert bytes_sent>=2*want["size"] and duration>0
assert 0.50*limit<=rate<=1.12*limit, ("aggregate upload not meaningfully exercised or over cap",rate,limit)
assert value(snapshots[-1],"webrtc")>=want["size"] and value(snapshots[-1],"tcp")>=want["size"] and value(snapshots[-1],"utp")>=want["size"]
site=rows("web.log")
assert all(r.get("delivered",0)==0 for r in site if r.get("allowed") is False)
delivered=max(r.get("delivered",0) for r in site)
assert delivered>=want["size"]
assert (root/"tracker-negative.txt").read_text().find("announce rejected")>=0
qdisc=json.loads((root/"qdisc.json").read_bytes())
tbf=[x for x in qdisc if x.get("kind")=="tbf" and x.get("root")]
assert len(tbf)==1 and abs(tbf[0]["options"]["rate"]-12582912)<=4096,"wrong aggregate TBF config"
report=dict(passed=True,scope="networkless Linux namespace synthetic file only",
            version="WebTorrent 3.0.21",capacity_contract="single-file raw v1 infohash",
            identity=want,browser_rtc=a,native_tcp=b,native_utp=u,https_only_fallback=w,
            total_limit=dict(configured_Bps=limit,concurrent_bytes=bytes_sent,seconds=duration,
                average_Bps=round(rate),overlap_half_second_intervals=overlap,wire_bytes=snapshots[-1]["transport"],
                peak_rss=max(r["rss"] for r in snapshots),kernel_tbf_options=tbf[0]["options"],
                application_test_had_no_kernel_tbf=True),
            no_public_ip_or_production_service=True,public_nat_or_firewall_verified=False)
print(json.dumps(report,indent=2))
