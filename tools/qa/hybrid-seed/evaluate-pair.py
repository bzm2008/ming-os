"""Only simultaneous pair and dedicated-wire cap. No fake fallback/uTP result."""
import json,sys
from pathlib import Path
root=Path(sys.argv[1])
want=json.loads((root/"identity.json").read_bytes())
def rows(name,event=None):
    out=[]
    for line in (root/name).read_text().splitlines():
        try: v=json.loads(line)
        except ValueError:continue
        if isinstance(v,dict) and (event is None or v.get("event")==event):out.append(v)
    return out
def one(name,event):
    [v]=rows(name,event);return v
a=one("browser-rtc.log","complete");b=one("native-tcp.log","complete")
for r in (a,b):
    assert r["sha256"]==want["sha256"] and r["infoHash"]==want["infohash"] and r["bytes"]==want["size"]
assert a["byWire"]=={"webrtc":want["size"]} and a["rtcBytes"]>=want["size"] and a["udp"] and a["rtcChannels"]>=1
assert b["mode"]=="tcp" and b["payload_download"]==want["size"]
ready=one("browser-rtc.log","rtc-ready");release=one("browser-rtc.log","released")
assert ready["downloaded"]==0 and release["ms"]>=ready["ms"]
ap=rows("browser-rtc.log","progress");bp=rows("native-tcp.log","progress")
assert ap and bp and bp[0]["ms"]>=ready["ms"]
def active(rows,key):
    return [(a["ms"],b["ms"]) for a,b in zip(rows,rows[1:]) if b[key]>a[key] and b["ms"]>a["ms"]]
ra=active(ap,"rtcBytes");rb=active(bp,"received")
intersections=[(max(a[0],b[0]),min(a[1],b[1])) for a in ra for b in rb if min(a[1],b[1])>max(a[0],b[0])]
overlap=sum(b-a for a,b in intersections)
assert overlap>=1000,("no sustained overlap in *actual client receive* counters",overlap)
seed=rows("seed.log","metrics")
assert seed and max(m["rss"] for m in seed)<300*1024**2
assert seed[-1]["transport"]["webrtc"]>=want["size"] and seed[-1]["transport"]["tcpIncoming"]>=want["size"]
assert all(r.get("delivered",0)==0 for r in rows("web.log","webseed"))
rate=12582912;budget=262144
q1=next(x for x in json.loads((root/"qdisc.json").read_text()) if x["kind"]=="tbf")
q2=next(x for x in json.loads((root/"qdisc-after.json").read_text()) if x["kind"]=="tbf")
assert q1["root"] and q2["root"] and q1["options"]["rate"]==q2["options"]["rate"]==rate
assert q2["overlimits"]>q1["overlimits"],"wire ceiling was not exercised"
tx=rows("tx.log","tx")
assert len(tx)>10 and tx[-1]["bytes"]-tx[0]["bytes"]>=2*want["size"]
# All-traffic kernel bytes, not application queued bytes. For each measured
# window, allow the known 256KiB token burst plus 5% sampling tolerance.
windows=[]
for i,x in enumerate(tx):
    for y in tx[i+1:]:
        ms=y["ms"]-x["ms"]
        if ms>2000:break
        if ms>=500:
            n=y["bytes"]-x["bytes"]
            assert n>=0
            assert n<=rate*ms/1000*1.05+budget,("wire cap exceeded",ms,n)
            windows.append(n*1000/ms)
assert windows and max(windows)>=rate*.75
print(json.dumps({"passed":True,"scope":"isolated synchronized native TCP + actual Chromium RTC, veth-only cap",
 "identity":want,"native_tcp":b,"browser_rtc":a,"overlap_actual_receives_ms":overlap,
 "aggregate_wire":{"configured_Bps":rate,"peak_sampled_half_to_two_second_Bps":round(max(windows)),
 "total_tx_bytes":tx[-1]["bytes"]-tx[0]["bytes"],"windows":len(windows),
 "qdisc_before":q1,"qdisc_after":q2,"peak_service_rss":max(m["rss"] for m in seed)},
 "http_webseed_excluded":True,"native_utp_and_solo_rtc_verified_in_prior_run":53000429026,
 "builtin_browser_webseed_fallback_unverified":True,"no_public_access":True},indent=2))
