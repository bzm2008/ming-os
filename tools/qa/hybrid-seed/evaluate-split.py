import json,sys
from pathlib import Path
root=Path(sys.argv[1])
report=json.loads((root/"pair-report.json").read_text())
def rows(name,event):
 return [r for line in (root/name).read_text().splitlines() if line.startswith("{") for r in [json.loads(line)] if r.get("event")==event]
[seed]=rows("seed.log","ready")
[track]=rows("tracker.log","ready")
assert seed["trackerRole"]=="external" and track["role"]=="tracker-only" and track["noMedia"]
assert seed["networkNamespace"]!=track["networkNamespace"]
assert seed["infohash"]==track["infohash"]==report["identity"]["infohash"]
metrics=rows("tracker.log","tracker-metrics")
last=metrics[-1]
assert last["httpAccepted"]>=2 and last["wsAccepted"]>=2 and last["rejected"]>=4
assert max(x["rss"] for x in metrics)<160*1024**2
assert {x["label"] for x in rows("tracker-ws-negative.log","rejected")}=={"wrong-hash","scrape","wrong-peer"}
assert len(rows("seed.log","stopped"))==len(rows("tracker.log","stopped"))==1
report["separate_tracker"]={"same_infohash":True,"separate_network_namespaces":True,
"seed_has_no_tracker_listener":True,"tracker_has_no_seed_listener":True,"no_payload_on_tracker":True,
"native_announces":last["httpAccepted"],"websocket_announces":last["wsAccepted"],"rejected":last["rejected"],
"rss_peak":max(x["rss"] for x in metrics),"both_stopped":True}
report["scope"]="isolated three-network-namespace tracker + synchronized hybrid seed; no public STUN/live NAT/production proxy"
print(json.dumps(report,indent=2))
