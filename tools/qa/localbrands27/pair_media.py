"""No vendor execution. Recheck the exact reviewed bytes before creating read-only test media."""
import os
from pathlib import Path
import runpy
import subprocess
import sys
import time

HERE=Path(__file__).resolve().parent
sys.path.insert(0,str(HERE))
import pair_contract as case
import review


def pack(app, folder):
    case.require(sys.platform=="linux" and sys.flags.isolated and os.geteuid()!=0 and
                 os.environ.get("RUNNER_ENVIRONMENT")=="github-hosted" and
                 os.environ.get("GITHUB_REPOSITORY")=="bzm2008/ming-os" and
                 os.environ.get("GITHUB_REF")=="refs/heads/codex/ming-os-27-release" and
                 app in case.request(HERE/"guest-request")["apps"] and folder.is_dir()
                 and folder.resolve()==folder and folder.stat().st_uid==os.getuid()
                 and not any(os.environ.get(k) for k in ("GH_TOKEN","GITHUB_TOKEN")))
    objects=folder/"objects"
    objects.mkdir(mode=0o700)
    files=[]
    for stage,suffix in case.SUFFIX.items():
        name=app+suffix
        case.check_static(name, folder/stage/"static.json")
        pin=case.PINS[name]
        url=review.origin(name)
        file=objects/(stage+".deb")
        review.sources.fetch_bound(url,url,pin["bytes"],pin["sha256"],file,{},time.monotonic())
        review.shared.verified_bytes(file,pin)
        files.append(stage+".deb="+str(file))
    iso=objects/"pair.iso"
    subprocess.run(["genisoimage","-quiet","-r","-V","MINGDOM27","-o",str(iso),"-graft-points",*files],
                   check=True,timeout=100,stderr=subprocess.DEVNULL)
    with (objects/"media.sha256").open("x") as f:
        f.write(case.digest(iso)+"\n")


if __name__=="__main__":
    try:
        if len(sys.argv)==4 and sys.argv[1]=="pack":
            pack(sys.argv[2],Path(sys.argv[3]))
        elif sys.argv[1:]==["dependencies","115life"]:
            deps=runpy.run_path(str(HERE.parent/"domestic27/dependencies.py"))
            deps["TARGETS"].update(case.ROOTS)
            deps["fetch"]("115life")
        else:
            raise ValueError()
    except Exception as error:
        reason=str(error) if type(error) is ValueError and str(error) in {
            "length","hash-mismatch","source","limit","receipt","archive-pin","bad-url","scope",
            "not-deb","redirect-denied","source-changed","unverified","metadata"} else "unverified"
        raise SystemExit("Media refused: "+reason) from None
