"""Comparison of two fixed public desktop installers. No package code is executed here."""
from pathlib import Path, PurePosixPath
import hashlib
import json
import os
import re
import stat
import subprocess
import sys
import tarfile
import time

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "brands27"))
import sources
import second_review
import tencentdocs_secondary as lexical

OLD = "kylin-prior-meeting"
URL = ("https://updatecdn.meeting.qq.com/cos/72e0e0023e1d1e6d4123fba28821aea1/"
       "TencentMeeting_0300000000_3.26.10.401_x86_64_default.publish.officialwebsite.deb")
ARCHIVES = {
    "old": ("3.26.10.400",197317508,"da663ae9c7cac7cf7b88b54f34a398b3a34abd36715231215b5b4062e4606ef5"),
    "new": ("3.26.10.401",197268516,"70f37b029209c0ef91be9813eebf6650c6cb9a00f7c718490158773e2fe6acaf"),
}
MAINT = ("preinst","postinst","prerm","postrm")
PRIOR = {
    "postinst":"0c7b23d409c6c74928aa4e138bab579cc6c9a087657d60094922d99939313904",
    "postrm":"4c4e8ce90df75b4fec10d87b0f3dd6456220616a45834cd3bf70079fa95133be",
    "preinst":"1d97650b611cfb0ef4f51fd31fb1bb21a27ceb97e05f9d3162b5fd959c9cab24",
}
TARGETS = {"/usr/share/applications/wemeetapp.desktop":"desktop",
           "/opt/wemeet/wemeetapp.sh":"launcher","/opt/wemeet/bin/wemeetapp":"main"}
DESKTOP="a88402593881701cb91317f3ef39fc8faa115f5afde80e7f2e2326db91528708"
CORE_DEPS = "libnss3 libx11-6 desktop-file-utils libpulse0 libgcrypt20 libdbus-1-3 libsystemd0 libudev1".split()
INDEX="aaae55420f8ffd30058e9891ff58a87d847dadc68bab3cd66cc33ee15000571a"


def check(ok, code):
    if not ok:
        raise ValueError(code)


def shasum(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream,"sha256").hexdigest()


def lock():
    prev=sources.OEM_REFERENCES[OLD]
    check((prev[0],prev[1],prev[2],prev[4])==("wemeet",*ARCHIVES["old"])
          and sources.OEM_INDEX==INDEX and sources.REVIEWED[OLD]==ARCHIVES["old"][2],"old-pin")
    catalog=HERE.parents[2]/"assets/ming-store-catalog/vendor-official.json"
    item,=[r for r in json.loads(catalog.read_bytes())["applications"] if r.get("app_id")=="tencent-meeting"]
    check(item["package_name"]=="wemeet" and item["download_url"]==URL and item["enabled"] is True
          and (item["version"],item["download_size"],item["identity"]["sha256"])==ARCHIVES["new"],"new-pin")


def retrieve():
    check(sys.platform=="linux" and os.geteuid()==os.getuid()!=0 and sys.flags.isolated and sys.dont_write_bytecode
          and os.environ.get("GITHUB_REPOSITORY")=="bzm2008/ming-os" and os.environ.get("RUNNER_ENVIRONMENT")=="github-hosted"
          and os.environ.get("GITHUB_REF")=="refs/heads/codex/ming-os-27-release"
          and os.environ.get("RUNNER_TEMP")=="/home/runner/work/_temp" and not os.environ.get("GH_TOKEN")
          and not os.environ.get("GITHUB_TOKEN"),"runner")
    lock()
    root=Path(os.environ["RUNNER_TEMP"])/"packet"
    check(root.resolve(strict=True)==root and not list(root.iterdir()) and root.stat().st_uid==os.getuid()
          and stat.S_IMODE(root.stat().st_mode)==0o700,"scratch")
    report={}
    sources.acquire(OLD,root/"official.deb",report)
    check(report["project_pin_checked"] and report["source_index_sha256"]==INDEX
          and report["download_verified"] and not report["store_direct_install"],"identity")
    _,length,expected=ARCHIVES["new"]
    sources.fetch_bound(URL,URL,length,expected,root/"current.deb",{},time.monotonic())
    for stage,name in (("old","official.deb"),("new","current.deb")):
        f=root/name
        check(f.resolve(strict=True)==f and f.is_file() and f.stat().st_nlink==1
              and f.stat().st_size==ARCHIVES[stage][1] and shasum(f)==ARCHIVES[stage][2],"download")


def classify(raw):
    report=lexical.script_evidence(raw)
    code=[s.strip() for s in raw.splitlines() if s.strip() and not s.lstrip().startswith(b"#")]
    extra={
        "desktop":rb"desktop|xdg-|/applications/",
        "unaudited_substitution":rb'\$\(|\x60|\beval\b|\bsource\b',
        "housekeeping":rb"\b(rm|rmdir|unlink|find|truncate|kill|pkill|killall)\b",
        "process_or_service":rb"\bsystemctl\b|autostart|crontab|/etc/init[.]d/",
        "personal":rb"/home/|/root/|\bHOME\b|XDG_|getent|/etc/passwd|\.config/",
        "network":rb"\b(?:curl|wget|ftp|npm|pip|ssh|rsync|git)\b|https?://",
        "elevated":rb"sudo|setcap|pkexec|chmod\s+(?:[4567][0-7]{3}|[ugo]+[+]s)|polkit",
        "disabled_sandbox":second_review.SIGNALS["sandbox_disable"],
        "interpreter":rb"\b(?:bash|sh|python[0-9]?|perl|node)\b",
        "product":rb"wemeet",
    }
    report["static_lines"]={key:[n for n,line in enumerate(raw.splitlines(),1) if line.strip()
        and not line.lstrip().startswith(b"#") and re.search(pattern,line,re.I)][:64] for key,pattern in extra.items()}
    report["noncomment_count"]=len(code)
    return report


def member(src, ent, limit):
    check(ent.isfile() and ent.uid==ent.gid==0 and not ent.mode&0o7022 and 0<ent.size<=limit,"entry")
    with src.extractfile(ent) as stream:
        head=stream.read(min(512*1024,ent.size))
        h=hashlib.sha256(head)
        count=len(head)
        for b in iter(lambda:stream.read(1024**2),b""):
            count+=len(b)
            h.update(b)
    check(count==ent.size,"short-member")
    return dict(mode=ent.mode,size=ent.size,sha256=h.hexdigest()),head


def read_tree(stream,kind,meta):
    parents={str(p) for f in TARGETS for p in PurePosixPath(f).parents}
    names=set()
    size=0
    total=0
    with tarfile.open(fileobj=stream,mode="r|") as archive:
        for ent in archive:
            total+=1
            size+=max(ent.size,256)
            rel=PurePosixPath(ent.name)
            check(not rel.is_absolute() and ".." not in rel.parts and not ent.isdev() and
                  0<=ent.size and size<=(2*1024**2 if kind=="control" else 5*1024**3)
                  and len(ent.name)<=1024 and total<=110000,"archive")
            key="/"+str(rel)
            check(key not in names,"duplicate")
            names.add(key)
            if kind=="control":
                if str(rel) in MAINT:
                    info,raw=member(archive,ent,524288)
                    meta["pair"]["scripts"][str(rel)]=info
                    meta["review"][str(rel)]=classify(raw)
                elif ent.isfile() and str(rel) not in ("md5sums","control","conffiles"):
                    meta["other_control_entries"]+=1
                continue
            if key in parents:
                meta["parent_checks"]+=1
                check(ent.isdir() and not ent.mode&0o7022 and ent.uid==ent.gid==0,"parent")
            counts=meta["counts"]
            if ent.isfile() or ent.isdir():
                counts["nonroot"]+=int(bool(ent.uid or ent.gid))
                counts["special_mode"]+=int(bool(ent.mode&0o6000))
                counts["writable_code_dirs"]+=int((ent.isdir() or ent.mode&0o111) and bool(ent.mode&0o022))
                counts["capabilities"]+=int(any("security.capability" in k for k in ent.pax_headers))
            if not ent.isdir():
                counts["protected_location"]+=int(any(key==prefix.rstrip("/") or key.startswith(prefix)
                    for group in second_review.PROTECTED.values() for prefix in group))
                counts["unusual"]+=int(not key.startswith(("/opt/wemeet/","/usr/share/","/usr/bin/")))
                counts["desktops"]+=int(key.endswith(".desktop"))
            if ent.issym() or ent.islnk():
                counts["links"]+=1
                counts["outside_links"]+=int(ent.linkname.startswith("/") or ".." in PurePosixPath(ent.linkname).parts)
            if key not in TARGETS:
                continue
            label=TARGETS[key]
            info,head=member(archive,ent,512*1024**2 if label=="main" else 524288)
            meta["pair"][label]=info
            if label=="main":
                meta["elf"]=second_review.elf(head,ent.size)
            if label=="launcher":
                meta["review"][label]=classify(head)
            if label=="desktop":
                check(info["sha256"]==DESKTOP,"desktop")
    meta[kind+"_files"]=total
    meta[kind+"_expanded"]=size


def inspect(stage, path):
    version,size,digest=ARCHIVES[stage]
    check(path.is_file() and path.resolve(strict=True)==path and path.stat().st_size==size
          and path.stat().st_nlink==1 and shasum(path)==digest,"identity")
    fields=["Package","Version","Architecture","Depends","Pre-Depends","Conflicts","Replaces","Breaks"]
    fmt="\t".join("$"+"{"+k+"}" for k in fields)
    raw=subprocess.check_output(["dpkg-deb","--show","--showformat="+fmt,str(path)],
        stdin=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=30)
    check(len(raw)<16384,"length")
    identity=raw.decode().split("\t")
    check(len(identity)==len(fields) and identity[:3]==["wemeet",version,"amd64"] and not any(identity[4:])
          and sorted(x.strip() for x in identity[3].split(","))==sorted(CORE_DEPS),"control")
    pair=dict(package="wemeet",version=version,architecture="amd64",size=size,sha256=digest,scripts={})
    meta=dict(pair=pair,review={},other_control_entries=0,parent_checks=0,counts=dict.fromkeys(
        ("nonroot","special_mode","writable_code_dirs","capabilities","protected_location","unusual",
         "desktops","links","outside_links"),0))
    for kind,flag in (("control","--ctrl-tarfile"),("payload","--fsys-tarfile")):
        with subprocess.Popen(["timeout","175s","dpkg-deb",flag,str(path)],stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE,stderr=subprocess.DEVNULL) as proc:
            try:
                read_tree(proc.stdout,kind,meta)
                check(proc.wait(timeout=12)==0,"decompression")
            finally:
                if proc.poll() is None:
                    proc.kill()
    check(set(TARGETS.values())<=pair.keys() and set(PRIOR)<=pair["scripts"].keys(),"required-files")
    if stage=="old":
        check({k:v["sha256"]for k,v in pair["scripts"].items()}==PRIOR,"prior-controls")
    return meta


def offline():
    check(sys.flags.isolated and sys.dont_write_bytecode and os.geteuid()==os.getuid()!=0 and
          Path("/.dockerenv").is_file() and os.listdir("/sys/class/net")==["lo"]
          and os.statvfs("/packet").f_flag & os.ST_RDONLY,"isolation")
    records={}
    for label,file in (("old","official.deb"),("new","current.deb")):
        records[label]=inspect(label,Path("/packet")/file)
    pair={k:v["pair"] for k,v in records.items()}
    digest=hashlib.sha256(json.dumps(pair,sort_keys=True,separators=(",",":")).encode()).hexdigest()
    print(json.dumps(dict(schema="ming.meeting.prior-supplement.v1",fixed_index=INDEX,from_qa_run=52717609201,
          actual_vendor_examined=52712638119,records=records,pair_sha256=digest,
          outer_metadata_only=True,installed=False,launched=False,signed_software_confirmed=False,
          store_upgrade_verified=False,permission_to_redistribute=False,release_hold=True,vm_admitted=False,
          new_application_count=0),sort_keys=True))


if __name__=="__main__":
    if sys.argv[1:]==["retrieve"]:
        retrieve()
    elif sys.argv[1:]==["inspect"]:
        offline()
    else:
        raise ValueError("unexpected operation")
