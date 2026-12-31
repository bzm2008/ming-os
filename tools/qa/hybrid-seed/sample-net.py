"""Actual interface egress bytes, independent of application/wire queue counters."""
import json,os,subprocess,sys,time
from pathlib import Path
root=Path(sys.argv[1])
assert os.environ.get("MING_HYBRID_PAIR")=="1" and root.name.startswith("ming-hybrid-")
while not (root/"stop-sampling").exists():
    start=time.time_ns()
    links=json.loads(subprocess.check_output(["ip","-j","-s","link","show","dev","seed0"],timeout=2))
    end=time.time_ns()
    assert len(links)==1 and links[0]["ifname"]=="seed0"
    stats=links[0].get("stats64",links[0].get("stats"))
    print(json.dumps({"event":"tx","ms":(start+end)//2000000,"bytes":stats["tx"]["bytes"]}),flush=True)
    time.sleep(.18)
