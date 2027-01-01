"""Static second pass and non-bootable, read-only input. No vendor code is run."""
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import runpy
import subprocess
import sys
import tarfile

HERE = Path(__file__).resolve().parent
sys.path.insert(0,str(HERE))
import contract as case
from contract import require

FILES = {case.ENTRY:"desktop",case.EXECUTABLE:"program",case.HELPER:"helper"}
ELF = runpy.run_path(str(HERE.parent / "brands27/second_review.py"))["elf"]


def desktop(raw):
    require(hashlib.sha256(raw).hexdigest()==case.DESKTOP_SHA,"desktop-pin")
    section = None
    fields = {}
    for line in raw.decode("utf-8").splitlines():
        if not line or line.lstrip().startswith("#"):
            continue
        if line.startswith("["):
            section = line
            continue
        key,sep,value = line.partition("=")
        if section != "[Desktop Entry]":
            require(key != "Exec", "alternate-action")
            continue
        require(sep and key not in fields, "ambiguous-desktop")
        fields[key]=value
    require(fields["Type"]=="Application" and case.command_allowed(fields["Exec"])
            and not fields.get("Path") and fields.get("TryExec",case.EXECUTABLE)==case.EXECUTABLE
            and all(fields.get(k,"false").lower()=="false" for k in ("Terminal","NoDisplay","Hidden","DBusActivatable")),
            "desktop")
    return fields["Exec"]


def inventory(stream):
    seen = set()
    payload = {}
    command = None
    parents = {str(parent) for path in FILES for parent in PurePosixPath(path).parents}
    total=0
    with tarfile.open(fileobj=stream,mode="r|") as archive:
        for i,item in enumerate(archive):
            total += max(256,item.size)
            p = PurePosixPath(item.name)
            require(not p.is_absolute() and ".." not in p.parts and not item.isdev() and 0 <= item.size
                    and i < 8000 and total < 2*1024**3, "archive")
            path = "/" if str(p)=="." else "/"+str(p)
            require(path not in seen and path != case.POLICY
                    and not path.startswith(("/etc/apparmor", "/etc/apt/","/usr/share/keyrings/")), "archive-collision")
            seen.add(path)
            if path==case.ALIAS:
                require(item.issym() and item.uid==item.gid==0 and
                        os.path.normpath(os.path.join("/usr/bin",item.linkname))==case.EXECUTABLE,"archive-alias")
            if path in parents:
                require(item.isdir() and not item.mode & 0o7022 and item.uid==item.gid==0, "unsafe-parent")
            if path not in FILES:
                continue
            require(item.isfile() and item.uid==item.gid==0 and not item.mode & 0o7022 and
                    0<item.size<300*1024**2, "file")
            with archive.extractfile(item) as f:
                head=f.read(256*1024)
                h=hashlib.sha256(head)
                for chunk in iter(lambda:f.read(1024**2),b""):
                    h.update(chunk)
            row = dict(path=path, bytes=item.size, mode=oct(item.mode), regular=True, sha256=h.hexdigest())
            if path==case.ENTRY:
                command = desktop(head)
            else:
                image = ELF(head,item.size)
                require(image["amd64"] and image["executable"] and not image["writable_executable_segments"]
                        and not image["executable_stack"], "unsafe-elf")
                row["elf"]=True
            payload[FILES[path]]=row
    require(set(payload)==set(FILES.values()) and command, "missing-entry")
    return command,payload


def examine(path):
    with subprocess.Popen(["timeout","170s","dpkg-deb","--fsys-tarfile",str(path)], stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as proc:
        try:
            data=inventory(proc.stdout)
            while proc.stdout.read(65536):
                pass
            require(proc.wait(timeout=15)==0, "archive-read")
            return data
        finally:
            if proc.poll() is None:
                proc.kill()


def compare(original, fresh):
    require(original["github"]==fresh["github"] and original["license"]==fresh["license"], "metadata-drift")
    for old,new in zip(original["versions"],fresh["versions"]):
        for key in ("control_fields","control_archive","payload_archive","inspection"):
            require(old[key]==new[key], "inspection-drift")


def inspect(commit):
    require(sys.platform=="linux" and sys.flags.isolated and os.geteuid()!=0 and Path("/.dockerenv").is_file()
            and set(os.listdir("/sys/class/net"))=={"lo"} and re.fullmatch("[a-f0-9]{40}",commit),"container")
    obj=case.request(HERE/"request.json")
    _,candidate,iso,_=obj["image"].split()
    previous=case.reference(Path("/prior/report.json"))
    fresh=case.checked(case.read(Path("/audit/report.json")),commit)
    compare(previous,fresh)
    data=dict(app=case.APP,package=case.APP,desktop=case.DESKTOP,executable=case.EXECUTABLE,legacy=False,
              commit=candidate,iso_sha256=iso)
    for stage,(label,version,asset,size,sha,length) in case.PINS.items():
        path=Path("/packets")/(label+".deb")
        require(path.resolve()==path and path.is_file() and path.stat().st_size==size
                and case.digest(path)==sha,"archive-pin")
        command,files=examine(path)
        require(data.setdefault("command",command)==command,"launcher-drift")
        data[stage]=dict(version=version,size=size,sha256=sha,payload=files)
    print(json.dumps(case.valid_plan(data),sort_keys=True))


def pack(folder):
    source=HERE.parent/"daily27/pins_source.py"
    runpy.run_path(str(source))["guarded_runner"](case.APP)
    require(folder.resolve()==folder and folder.is_dir() and folder.stat().st_uid==os.getuid(),"runner")
    obj=case.request(HERE/"request.json")
    packets=folder/"packets"
    out=folder/"objects"
    plan=case.valid_plan(case.read(out/"plan.json"))
    require(obj["image"].split()[1:3]==[plan["commit"],plan["iso_sha256"]],"image")
    args=[]
    for stage,(label,_,__,size,sha,___) in case.PINS.items():
        file=packets/(label+".deb")
        require(file.resolve()==file and file.is_file() and file.stat().st_size==size and case.digest(file)==sha,"input")
        args.append(stage+".deb="+str(file))
    medium=out/"siyuan.iso"
    require(not os.path.lexists(medium),"occupied")
    subprocess.run(["genisoimage","-quiet","-r","-V","MINGDOM27","-o",str(medium),"-graft-points",*args],
                   check=True,timeout=100)
    with (out/"media.sha256").open("x") as f:
        f.write(case.digest(medium)+"\n")


if __name__=="__main__":
    try:
        if len(sys.argv)==3 and sys.argv[1]=="inspect":
            inspect(sys.argv[2])
        elif len(sys.argv)==3 and sys.argv[1]=="pack":
            pack(Path(sys.argv[2]))
        else:
            raise ValueError()
    except Exception as exc:
        print("SiYuan media refused:",type(exc).__name__,file=sys.stderr)
        raise SystemExit(1) from None
