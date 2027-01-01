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
assert last["completeOffersSuppressed"]>0,"complete RTC seed passive-offer guard not exercised"
assert max(x["rss"] for x in metrics)<160*1024**2
assert {x["label"] for x in rows("tracker-ws-negative.log","rejected")}=={"wrong-hash","scrape","wrong-peer"}
assert len(rows("seed.log","stopped"))==len(rows("tracker.log","stopped"))==1
[iface]=json.loads((root/"tracker-interface.json").read_text())
assert iface["ifname"]=="tracker0"
stats=iface.get("stats64",iface.get("stats"))
rx,tx=stats["rx"]["bytes"],stats["tx"]["bytes"]
assert 0<rx<2*1024**2 and 0<tx<2*1024**2,("tracker must only pass small signaling",rx,tx)
[utp]=rows("native-utp.log","complete")
assert utp["mode"]=="utp" and utp["sha256"]==report["identity"]["sha256"] and utp["infoHash"]==report["identity"]["infohash"] and utp["payload_download"]==report["identity"]["size"]
assert rows("seed.log","metrics")[-1]["transport"]["utpIncoming"]>=report["identity"]["size"]
report["native_utp_split"]=utp
report["separate_tracker"]={"same_infohash":True,"separate_network_namespaces":True,
"seed_has_no_tracker_listener":True,"tracker_has_no_seed_listener":True,"no_payload_on_tracker":True,
"native_announces":last["httpAccepted"],"websocket_announces":last["wsAccepted"],"rejected":last["rejected"],
"complete_seed_offers_suppressed":last["completeOffersSuppressed"],
"rss_peak":max(x["rss"] for x in metrics),"tracker_interface_rx_bytes":rx,"tracker_interface_tx_bytes":tx,"both_stopped":True}
report["scope"]="isolated three-network-namespace tracker + synchronized hybrid seed; no public STUN/live NAT/production proxy"
print(json.dumps(report,indent=2))
