"""Independent ordinary libtorrent client, no WebTorrent JS nor browser."""
import hashlib,json,os,sys,time
from pathlib import Path
import libtorrent as lt
root=Path(sys.argv[1])
mode=sys.argv[2]
assert os.environ.get("MING_HYBRID_ARM")=="reviewed" and root.name.startswith("ming-hybrid-") and mode in ("tcp","utp")
exp=json.loads((root/"identity.json").read_bytes())
raw=(root/"probe.torrent").read_bytes()
assert hashlib.sha256(raw).hexdigest()==exp["torrentSha256"]
dest=root/("native-"+mode)
dest.mkdir()
s=lt.session({"listen_interfaces":"10.206.23.2:0","outgoing_interfaces":"10.206.23.2",
    "enable_dht":False,"enable_lsd":False,"enable_upnp":False,"enable_natpmp":False,
    "enable_incoming_tcp":False,"enable_incoming_utp":False,
    "enable_outgoing_tcp":mode=="tcp","enable_outgoing_utp":mode=="utp",
    "connections_limit":4,"allow_multiple_connections_per_ip":False,
    "announce_to_all_trackers":False,"announce_to_all_tiers":False,
    "ignore_limits_on_local_network":False})
p=lt.add_torrent_params()
p.ti=lt.torrent_info(str(root/"probe.torrent"))
assert str(p.ti.info_hash())==exp["infohash"]
p.save_path=str(dest)
p.flags &= ~lt.torrent_flags.auto_managed
p.flags |= lt.torrent_flags.paused|lt.torrent_flags.disable_dht|lt.torrent_flags.disable_lsd|lt.torrent_flags.disable_pex|lt.torrent_flags.override_web_seeds
p.url_seeds=[]
h=s.add_torrent(p)
for url in h.url_seeds():h.remove_url_seed(url)
assert not h.url_seeds()
# Standard HTTPS tracker only. No manual peer injection: native discovery must work.
tracker_host="10.206.23.3" if os.environ.get("MING_HYBRID_SPLIT")=="1" else "10.206.23.1"
assert any(t.get("url")=="https://"+tracker_host+":18081/announce" for t in h.trackers())
h.set_max_connections(4)
h.resume()
started=time.monotonic()
while time.monotonic()-started<120:
    st=h.status()
    if os.environ.get("MING_HYBRID_PAIR")=="1":print(json.dumps({"event":"progress","ms":time.time_ns()//1000000,"received":st.total_payload_download}),flush=True)
    for alert in s.pop_alerts():
        if isinstance(alert,lt.tracker_error_alert):print(json.dumps({"event":"tracker-error","message":alert.message()[:160]}),flush=True)
    if st.is_seeding:
        digest=hashlib.sha256((dest/exp["filename"]).read_bytes()).hexdigest()
        assert digest==exp["sha256"] and (dest/exp["filename"]).stat().st_size==exp["size"] and not h.url_seeds()
        h.pause()
        print(json.dumps({"event":"complete","mode":mode,"sha256":digest,"infoHash":str(p.ti.info_hash()),
                          "bytes":exp["size"],"payload_download":st.total_payload_download,
                          "elapsed":round(time.monotonic()-started,3),"libtorrent":lt.__version__}),flush=True)
        sys.exit(0)
    if st.errc.value()!=0:raise RuntimeError(str(st.errc))
    time.sleep(.20)
raise RuntimeError("native transfer timeout")
