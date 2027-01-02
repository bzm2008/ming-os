#!/usr/bin/python3 -IB
"""Serve only prebuilt synthetic replies to the isolated reader. Zero network connections."""
import json
import os
from pathlib import Path
import shutil
import sys

HOME=Path("/home/discovery")
FIXED=Path("/exercise")
OBJECT=Path("/payload/target.iso")
CHUNK=8*1024**2


def check(condition):
    if not condition:
        raise ValueError("offline discovery transport")


def main(args):
    check(__debug__ and sys.flags.isolated and sys.dont_write_bytecode and os.getuid()==os.geteuid()==19481
          and Path("/.dockerenv").is_file() and set(os.listdir("/sys/class/net"))=={"lo"}
          and Path.home() == HOME and os.statvfs(OBJECT).f_flag & os.ST_RDONLY)
    kind = os.environ["EXERCISE_CASE"]
    check(kind in ("changed","wrong-comment","rc","stable","preview","mismatch","bad-object","interrupt","resume"))
    tool = Path(sys.argv[0])
    check(tool in (FIXED/"curl",FIXED/"wget") and tool.resolve()==tool)
    version=Path("/etc/ming-version").read_text().strip()
    pin=json.loads((FIXED/"receipt.json").read_bytes())
    url=args[-1]
    if tool.name=="curl":
        check(args[:2]==["--disable","-fsSL"] and "--tlsv1.2" in args
              and args[args.index("--proto")+1]=="=https" and args[args.index("--proto-redir")+1]=="=https")
        if url in ("https://gitee.com/bai-sca/ming-os-updates/raw/main/stable.json",
                    "https://github.com/bzm2008/ming-os/releases/download/ming-os-ota-stable/stable.json"):
            return 22
        channel="stable" if kind in ("rc","stable") else "preview"
        check(url=="https://ming.sca-hub.cn/api/onion-update/check?version="+version+"&channel="+channel)
        doc="stable" if kind=="mismatch" else kind
        check(doc in ("changed","wrong-comment","rc","stable","preview"))
        sys.stdout.buffer.write((FIXED/(doc+".json")).read_bytes())
        return 0
    check(version=="27.0.0-rc.3" and kind in ("bad-object","interrupt","resume"))
    check(args[:-2]==["--no-config","-c","--https-only","--secure-protocol=TLSv1_2","--max-redirect=0",
                      "--tries=1","--timeout=30","--read-timeout=30","--show-progress","-O"])
    target=HOME/".cache/ming-update"/("ming-os-27.0.0-amd64.iso."+pin["iso_sha256"]+".tmp")
    check(Path(args[-2])==target and target.resolve()==target and
          url=="https://downloads.sca-hub.cn/ota/"+pin["iso_sha256"]+".iso")
    with OBJECT.open("rb") as source:
        if kind=="bad-object":
            # Wrong content at the correct logical length. Never a usable ISO.
            with target.open("xb") as output:
                output.truncate(pin["iso_size"])
        elif kind=="interrupt":
            with target.open("xb") as output:
                output.write(source.read(CHUNK))
        else:
            check(target.is_file() and target.stat().st_nlink==1 and target.stat().st_size==CHUNK)
            with target.open("rb") as partial:
                check(partial.read()==source.read(CHUNK))
            with target.open("ab") as output:
                shutil.copyfileobj(source,output,length=1024**2)
        size=target.stat().st_size
        check(size==(CHUNK if kind=="interrupt" else pin["iso_size"]))
    with (HOME/(kind+".event")).open("x") as event:
        event.write(str(size))
    return 1 if kind=="interrupt" else 0


if __name__=="__main__":
    sys.exit(main(sys.argv[1:]))
