"""No vendor execution. Recheck the exact reviewed bytes before creating read-only test media."""
import hashlib
import json
import os
import tarfile
from pathlib import Path, PurePosixPath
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
                 (os.environ.get("GITHUB_REF")=="refs/heads/codex/ming-os-27-release" or
                  (os.environ.get("GITHUB_REF")=="refs/heads/dot/2702-app-exact-validation-20270101" and app=="115life"
                   and case.request(HERE/"guest-request")["image"]==case.EXACT_RELEASE)) and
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


def alias_tree(stream,name):
    """Inspect tar metadata, never extract, resolve on the host, or run a command from it."""
    case.require(name in ("115life","115life-previous"))
    case.bind("115life")
    program=case.STATIC[name]["files"]["program"]
    parents={str(p) for path in (case.ALIAS,case.EXECUTABLE) for p in PurePosixPath(path).parents}
    forbidden={case.HELPER,"/usr/local/bin/115life","/usr/local/share/applications/"+case.DESKTOP,
               "/home/mingtester/.local/share/applications/"+case.DESKTOP,
               "/home/ming/.local/share/applications/"+case.DESKTOP}
    seen=set()
    total=0
    shape=None
    with tarfile.open(fileobj=stream,mode="r|") as archive:
        for index,item in enumerate(archive):
            p=PurePosixPath(item.name)
            path="/"+str(p) if str(p)!="." else "/"
            total+=max(item.size,256)
            case.require(index<review.shared.MAX_FILES and total<=review.shared.MAX_ARCHIVE
                         and item.size>=0 and len(item.name)<=4096 and not item.isdev()
                         and not p.is_absolute() and ".." not in p.parts, "archive-bounds")
            case.require(path!=case.HELPER,"unexpected-helper")
            case.require(path not in forbidden, "shadow")
            if path not in parents and path not in (case.ALIAS,case.EXECUTABLE):
                continue
            case.require(path not in seen, "duplicate")
            seen.add(path)
            case.require(item.uid==item.gid==0 and not item.mode&0o7000 and
                         not any(k.endswith(".security.capability") for k in item.pax_headers), "owner")
            if path in parents:
                case.require(item.isdir() and not item.mode&0o022 and item.mode&0o111==0o111,"ancestor")
            elif path==case.ALIAS:
                # Both immutable archives in 52661739440 carry mode 0755
                # on this symlink. The installed Linux link is still checked
                # as 0777, separately from the package-owned 0755 ELF.
                case.require(item.issym() and item.size==0 and item.mode&0o777==0o755,"not-direct-symlink")
                shape=next((key for key,target in case.LIFE_TARGETS.items() if item.linkname==target),None)
                case.require(shape is not None,"different-target")
            else:
                case.require(item.isfile() and item.size==program["bytes"]
                             and item.mode&0o7777==int(program["mode"],8),"program")
                case.require(hashlib.sha256(archive.extractfile(item).read()).hexdigest()==program["sha256"],
                             "program-digest")
    case.require(shape is not None,"missing-alias")
    case.require(seen==parents|{case.ALIAS,case.EXECUTABLE},"missing-parent-or-program")
    return dict(shape=shape,package_sha256=case.PINS[name]["sha256"],program_sha256=program["sha256"],
                direct=True,root_link=True,secure_parents=True,helper_absent=True,desktop_shadows_absent=True)


def inspect_aliases():
    case.require(sys.platform=="linux" and sys.flags.isolated and os.geteuid()!=0
                 and Path("/.dockerenv").is_file() and set(os.listdir("/sys/class/net"))=={"lo"}
                 and "115life" in case.request(HERE/"guest-request")["apps"],"offline")
    records={}
    for stage,suffix in case.SUFFIX.items():
        name="115life"+suffix
        file=Path("/objects")/(stage+".deb")
        review.shared.verified_bytes(file,case.PINS[name])
        print("Inspecting alias:",stage,file=sys.stderr)
        with subprocess.Popen(["timeout","150s","dpkg-deb","--fsys-tarfile",str(file)],
                              stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL) as proc:
            try:
                records[stage]=alias_tree(proc.stdout,name)
                while proc.stdout.read(65536):
                    pass
                case.require(proc.wait(timeout=10)==0,"decompression")
            finally:
                if proc.poll() is None:
                    proc.kill()
    case.life_aliases(records)
    print(json.dumps(records,sort_keys=True))


if __name__=="__main__":
    try:
        if len(sys.argv)==4 and sys.argv[1]=="pack":
            pack(sys.argv[2],Path(sys.argv[3]))
        elif sys.argv[1:]==["inspect-aliases","115life"]:
            inspect_aliases()
        elif sys.argv[1:]==["dependencies","115life"]:
            deps=runpy.run_path(str(HERE.parent/"domestic27/dependencies.py"))
            deps["TARGETS"].update(case.ROOTS)
            deps["fetch"]("115life")
        else:
            raise ValueError()
    except Exception as error:
        reason=str(error) if type(error) is ValueError and str(error) in {
            "length","hash-mismatch","source","limit","receipt","archive-pin","bad-url","scope",
            "not-deb","redirect-denied","source-changed","unverified","metadata","decompression","offline",
            "archive-bounds","unexpected-helper","shadow","duplicate","owner","ancestor","not-direct-symlink",
            "different-target","program","program-digest","missing-alias","missing-parent-or-program"} else "unverified"
        raise SystemExit("Media refused: "+reason) from None
