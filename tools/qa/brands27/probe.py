"""Discover public package identities. Never install, start, redistribute or sign them."""
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys
import tarfile
import urllib.error

HERE=Path(__file__).resolve().parent
sys.path.insert(0,str(HERE))
import sources

LIMITS={"control":2*1024**2,"data":7*1024**3}
SAFE=re.compile(r"[a-z0-9][a-z0-9.+-]{0,127}")


def require(condition):
    if not condition:
        raise ValueError("identity")


def fields(data):
    values={}
    active=False
    for line in data.decode("utf-8","replace").splitlines():
        if line.startswith("["):
            active=line.strip()=="[Desktop Entry]"
        if active:
            key,sep,value=line.partition("=")
            if sep and key in ("Type","Exec","Hidden","NoDisplay","DBusActivatable","Name","Name[zh_CN]"):
                require(key not in values and len(value)<=512 and value.isprintable() and '://' not in value)
                values[key]=value
    return values


def archive_modes(member, p, result):
    """Count raw ownership independently of actual postinst permissions."""
    if result.get("app") not in sources.OEM_REFERENCES:
        return
    seen = result.setdefault("mode_classes", {k:0 for k in (
        "nonroot_regular", "nonroot_directories", "capability_headers", "global_write_directories",
        "group_write_directories", "executable_global_write", "executable_group_root",
        "executable_other_group", "nonroot_executable", "writable_desktop", "writable_sandbox",
        "writable_libraries", "writable_launch_tree", "symlink", "hardlink")})
    seen["capability_headers"] += int(any(k.endswith(".security.capability") for k in member.pax_headers))
    seen["symlink"] += int(member.issym())
    seen["hardlink"] += int(member.islnk())
    if member.isdir():
        seen["nonroot_directories"] += int(member.uid != 0)
        seen["global_write_directories"] += int(bool(member.mode & 0o002))
        seen["group_write_directories"] += int(bool(member.mode & 0o020))
    elif member.isfile():
        seen["nonroot_regular"] += int(member.uid != 0)
        if member.mode & 0o111:
            seen["nonroot_executable"] += int(member.uid != 0)
            if member.mode & 0o002:
                seen["executable_global_write"] += 1
            elif member.mode & 0o020:
                seen["executable_group_root" if member.gid == 0 else "executable_other_group"] += 1
        if member.mode & 0o022:
            seen["writable_desktop"] += int(p.suffix == ".desktop")
            seen["writable_sandbox"] += int(p.name in ("chrome-sandbox","chrome_sandbox"))
            seen["writable_libraries"] += int(bool(re.search(r"\.so(?:\.\d+)*$", p.name)))
            seen["writable_launch_tree"] += int(p.parts[:1] in (("opt",), ("usr",)))


def check_tree(path, kind, result):
    args=["dpkg-deb","--ctrl-tarfile" if kind=="control" else "--fsys-tarfile",str(path)]
    count=total=0
    with subprocess.Popen(["timeout","180s",*args],stdout=subprocess.PIPE,stderr=subprocess.DEVNULL) as proc:
        try:
            with tarfile.open(fileobj=proc.stdout,mode="r|") as tar:
                for member in tar:
                    count+=1
                    total+=max(member.size,256)
                    p=PurePosixPath(member.name)
                    require(0<=member.size and total<=LIMITS[kind] and count<230000 and
                            not p.is_absolute() and ".." not in p.parts and not member.isdev())
                    if kind=="control" and p.name in ("postinst","prerm","preinst","postrm"):
                        require(member.isfile() and member.size<=512*1024)
                        content=tar.extractfile(member).read()
                        result["maintainers"][p.name]=dict(sha256=hashlib.sha256(content).hexdigest(),
                            features=[name for name,regex in {
                                "services":rb"systemctl|update-rc\.d|invoke-rc\.d|dbus-send",
                                "acquisition":rb"\b(?:curl|wget|apt|apt-get|dpkg|pip|npm)\b",
                                "authorizations":rb"pkexec|sudoers|polkit|setcap|chmod\s+[246][0-7]{3}",
                                "desktop":rb"xdg-|update-desktop-database|update-mime-database",
                                "autostart":rb"autostart|cron",
                                "remote":rb"ssh|remote|unattended",
                                "distribution":rb"ubuntu|os-release|DISTRIB_ID",
                                "source":rb"sources\.list|signed-by|apt-key",
                                "network":rb"firewall|ufw|iptables|nftables"}.items()
                                      if re.search(regex,content,re.I)])
                    if kind!="data":
                        continue
                    archive_modes(member,p,result)
                    if member.isfile() and member.mode & 0o6000:
                        result["special_modes"]+=1
                    if member.isfile() and member.uid!=0:
                        result["nonroot_files"]+=1
                    if p.suffix in (".service",".socket") and "systemd" in p.parts:
                        if len(result["units"])<20 and re.fullmatch("[a-zA-Z0-9_+@.-]{1,128}",p.name):
                            result["units"].append(p.name)
                    if member.isfile() and member.mode & 0o111 and member.mode & 0o022:
                        result["writable_executables"]=result.get("writable_executables",0)+1
                    if result.get("app")=="dingtalk" and p.suffix==".desktop":
                        # Classify resource copies separately from XDG launchers.
                        paths=result.setdefault("desktop_layout", [])
                        require(len(paths)<20 and re.fullmatch(r"[a-zA-Z0-9_./+ -]{1,240}",str(p)))
                        paths.append(dict(path="/"+str(p),regular=member.isfile(),uid=member.uid,
                                          gid=member.gid,mode=oct(member.mode),size=member.size))
                    if ((p.parts[:3]==("usr","share","applications") or "applications" in p.parts
                            and p.parts[:2]==("opt","apps")) and p.suffix==".desktop"):
                        require(len(result["launchers"])<60 and p.name.isprintable() and len(p.name)<150)
                        descriptor=dict(name=p.name,regular=member.isfile(),root=member.uid==0 and member.gid==0,
                                        writable=bool(member.mode & 0o022))
                        if member.isfile():
                            require(member.size<=256*1024)
                            raw=tar.extractfile(member).read()
                            descriptor.update(fields=fields(raw),sha256=hashlib.sha256(raw).hexdigest())
                        result["launchers"].append(descriptor)
                    if member.isfile() and member.mode & 0o111 and member.size>=16384 and (
                            len(p.parts)<=4 or p.parent.name=="bin") and len(result["main_files"])<100:
                        if re.fullmatch("[a-zA-Z0-9_./+ -]{1,230}",str(p)) and not re.search(r"[.]so[.0-9]*$",p.name):
                            result["main_files"].append(dict(path="/"+str(p),root=member.uid==0 and member.gid==0,
                                mode=oct(member.mode),bytes=member.size))
            require(proc.wait(timeout=10)==0)
        finally:
            if proc.poll() is None:
                proc.kill()
    return total


def inspect(path, report):
    require(path.is_file() and not path.is_symlink() and report["download_verified"])
    with path.open("rb") as stream:
        require(hashlib.file_digest(stream,"sha256").hexdigest()==report["sha256"])
    report.update(stage="control",launchers=[],units=[],main_files=[],maintainers={},special_modes=0,nonroot_files=0)
    names=("Package","Version","Architecture","Depends","Pre-Depends","Conflicts","Breaks","Replaces","Installed-Size")
    fmt="\t".join("$"+"{"+key+"}" for key in names)
    out=subprocess.check_output(["dpkg-deb","--showformat="+fmt,"--show",str(path)],
                                stderr=subprocess.DEVNULL,timeout=25)
    require(len(out)<16384)
    data=out.decode().split("\t")
    require(len(data)==len(names))
    info=dict(zip(names,data))
    # Two ToDesk control files use mixed case. Preserve that fact for
    # diagnosis, never silently change it into a valid Store/dpkg ID.
    raw_todesk = (report["app"] in {"todesk","todesk-previous"} and info["Package"] == "ToDesk"
                  and report.get("project_pin_checked") is True)
    if raw_todesk:
        report["mixed_case_package"] = True
    require((SAFE.fullmatch(info["Package"]) or raw_todesk) and re.fullmatch("[a-zA-Z0-9:~+.-]{1,120}",info["Version"])
            and info["Architecture"]=="amd64" and all("://" not in value for value in data))
    if report["app"] in sources.OEM_REFERENCES:
        pkg,version,length,_,checksum=sources.OEM_REFERENCES[report["app"]]
        require(report.get("static_only") is True and report.get("release_hold") is True
                and report.get("project_pin_checked") is True and report.get("store_direct_install") is False
                and report.get("new_application_count")==0 and report.get("source_index_sha256")==sources.OEM_INDEX
                and (info["Package"],info["Version"],report["bytes"],report["sha256"])==(pkg,version,length,checksum))
    if report["app"] in ("tencent-docs","mailmaster"):
        require(report["static_only"] is True and report["release_hold"] is True
                and report["store_direct_install"] is False and report["new_application_count"]==0
                and report["bytes"]==sources.STATIC[report["app"]][2])
    if report["app"] in sources.MEITU_OBJECTS:
        require(report["static_only"] is True and report["release_hold"] is True
                and report["new_application_count"] == 0 and report["brand"]=="meitu"
                and report["store_direct_install"] is False
                and report["bytes"] == sources.MEITU_OBJECTS[report["app"]][1])
        report["version_matches_selector"] = info["Version"] == "2.0.4"
    if report["app"] == "baidunetdisk":
        require(report["static_only"] is True and report["release_hold"] is True
                and report["store_direct_install"] is False and report["bytes"] == 265624332
                and info["Package"] == "baidunetdisk" and info["Version"] == "8.11.2")
    report["fields"]=info
    check_tree(path,"control",report)
    report["stage"]="payload"
    report["expanded_estimate"]=check_tree(path,"data",report)
    if report["app"] in sources.OEM_REFERENCES:
        modes=report["mode_classes"]
        require(modes["nonroot_regular"] == report["nonroot_files"]
                and sum(modes[k] for k in ("executable_global_write", "executable_group_root",
                                          "executable_other_group")) == report.get("writable_executables",0))
    report.update(stage="inspected",metadata_read=True)


def main(mode, name, folder):
    require(name in sources.STATIC and mode in ("retrieve","inspect") and os.getuid()!=0)
    out=folder/"report.json"
    path=folder/"official.deb"
    if mode=="retrieve":
        require(os.environ.get("RUNNER_ENVIRONMENT")=="github-hosted" and not out.exists())
        report=dict(app=name,sha256=None,metadata_read=False,installed=False,launched=False,release_approved=False,
                    source=os.environ["GITHUB_SHA"],download_verified=False)
    else:
        require(Path("/.dockerenv").is_file() and set(os.listdir('/sys/class/net'))=={'lo'})
        report=json.loads(out.read_text())
        require(report["app"]==name and report["download_verified"] is True)
    try:
        if mode=="retrieve":
            sources.acquire(name,path,report)
        else:
            inspect(path,report)
    except Exception as error:
        report["failure"]=type(error).__name__
        if isinstance(error,urllib.error.HTTPError):
            report["http_status"]=error.code
        elif isinstance(error,ValueError) and str(error) in (
                "source-changed","release-changed","not-deb","identity","length","limit","redirect-denied",
                "metadata","site-download","hash-mismatch","bad-url"):
            report["reason"]=str(error)
    print(name,report["stage"],report.get("failure","ok"),report.get("reason",""),report.get("http_status",""))
    out.write_text(json.dumps(report,indent=2,ensure_ascii=False)+"\n")
    return int("failure" in report)


if __name__=="__main__":
    raise SystemExit(main(sys.argv[1],sys.argv[2],Path(sys.argv[3])))
