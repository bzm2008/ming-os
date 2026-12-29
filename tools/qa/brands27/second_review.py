"""Secondary, static-only intake. A successful inspection never approves a VM.

Input is the exact public Linux DEB, never account, content or playback data.
No dynamic linking, installation, archive extraction, shell evaluation or
execution of packaged programs. Only fixed labels, counts and hashes leave
the isolated parser. Findings are indicators, not runtime observations.
"""
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import runpy
import struct
import subprocess
import sys
import tarfile
from urllib.parse import urlsplit

HERE = Path(__file__).resolve().parent
PINS = json.loads((HERE / "second-pins.json").read_bytes())
BRANDS = ("qwenwork", "qqmusic")
KEYS = ("Package", "Version", "Architecture", "Depends", "Pre-Depends", "Conflicts", "Breaks", "Replaces", "Installed-Size")
MAX_CONTROL = 2 * 1024**2
MAX_ARCHIVE = 7 * 1024**3
MAX_FILES = 230000
SIGNALS = {
    "repository": rb"sources[.]list|[.]sources\b|add-apt-repository|apt-config|/etc/apt/|signed-by",
    "trust_keys": rb"keyrings|trusted[.]gpg|\b(?:apt-key|gpg|gpgv)\b|BEGIN PGP|ca-certificates|/etc/ssl",
    "package_manager": rb"\b(?:apt-get|aptitude|dpkg|apt(?!-)|rpm|yum|dnf)\b",
    "downloader": rb"\b(?:curl|wget|ftp|npm|pip[0-9]?|scp|ssh|rsync)\b|https?://",
    "service": rb"systemctl|invoke-rc[.]d|/etc/init[.]d/|update-rc[.]d|deb-systemd|systemd/|[.](?:service|socket)\b",
    "autostart": rb"autostart|rc[.]local|crontab|/etc/cron|[.]timer\b|[.]bashrc|[.]profile\b",
    "background": rb"\b(?:nohup|setsid|daemon|start-stop-daemon|disown)\b|[^&]&\s*$",
    "remote_reference": rb"remote|unattended|vnc|rdp|sshd|listen(?:ing)?|port-forward",
    "process_stop": rb"\b(?:kill|pkill|killall|fuser)\b",
    "accounts": rb"\b(?:useradd|usermod|userdel|adduser|deluser|groupadd|groupdel|passwd|chpasswd)\b|/etc/(?:shadow|group)",
    "account_lookup": rb"getent|logname|whoami|\bSUDO_(?:UID|USER)\b",
    "authorization": rb"sudoers|\b(?:sudo|pkexec|polkit|setcap|su|runuser)\b|pam[.]d|org[.]freedesktop[.]PolicyKit",
    "system_policy": rb"apparmor|selinux|sysctl|iptables|firewall|ufw|nftables|modprobe|ld[.]so[.]|LD_PRELOAD",
    "chmod": rb"\bchmod\b",
    "setid_change": rb"\bchmod\b[^\n]{0,100}(?:\b[2467][0-7]{3}\b|(?:u|g|a)?[+]s)",
    "writable_change": rb"\bchmod\b[^\n]{0,100}(?:\b[0-7]?[0-7](?:[2367][0-7]|[0-7][2367])\b|(?:a|g|o)?[+]w)",
    "ownership": rb"\b(?:chown|chgrp)\b",
    "sandbox_helper": rb"chrome[-_]sandbox|CHROME_DEVEL_SANDBOX|sandbox-helper",
    "sandbox_disable": rb"--(?:no-sandbox|disable-(?:sandbox|seccomp-filter-sandbox|setuid-sandbox|gpu-sandbox))\b|DISABLE_SANDBOX",
    "desktop": rb"[.]desktop|xdg-|update-desktop-database|update-mime-database|update-icon-cache",
    "desktop_edit": rb"(?:sed|tee|echo|printf|cp|install|mv|ln|rm)\b.*(?:[.]desktop|Exec=|applications/)",
    "alternatives": rb"update-alternatives|\bln\s+-",
    "user_scope": rb"\$\{?HOME\b|/home/|/root/|[~]/|\.config/|\.local/|XDG_|user-dirs[.]dirs",
    "application_data": rb"/var/(?:lib|log|cache)/|\.cache/|user[_-]?data|preferences|profiles?|keyring|keychain",
    "remove": rb"\b(?:rm|rmdir|unlink|shred)\b|\s-delete\b",
    "recursive_remove": rb"\brm\s+(?:-[^\s]+\s+)*-(?:[^\s]*[rR]|-recursive)|\bfind\b.*-delete|rmtree",
    "state_remove": rb"(?:\brm\b|unlink|rmtree|-delete).*(?:\$\{?HOME|/home/|/var/|\.config|\.local|\.cache|profiles?|user[_-]?data)",
    "nested_shell": rb"\beval\b|(?:^|\s)(?:[.]|source)\s+|\b(?:ba)?sh\s+-c\b|\|\s*(?:ba)?sh\b",
    "delegation": rb"[.]sh\b|\b(?:node|python[23]?|perl|exec)\b|--type=deploy|/usr/libexec/",
    "product_reference": rb"qwen-work-cn|qwenwork|qqmusic|qoderclicn",
}
PROTECTED = {
    "sources": ("/etc/apt/", "/etc/yum.repos.d/"),
    "keyrings": ("/usr/share/keyrings/", "/etc/apt/keyrings/", "/etc/apt/trusted.gpg", "/etc/ssl/",
                 "/usr/local/share/ca-certificates/"),
    "accounts": ("/etc/passwd", "/etc/group", "/etc/shadow", "/etc/gshadow"),
    "policy": ("/etc/pam", "/etc/sudoers", "/etc/polkit", "/usr/share/polkit", "/etc/apparmor",
               "/etc/ld.so", "/etc/sysctl", "/etc/security/", "/etc/dbus-", "/usr/share/dbus-"),
    "services": ("/etc/systemd/", "/lib/systemd/", "/usr/lib/systemd/", "/etc/init.d/"),
    "autostart": ("/etc/xdg/autostart/", "/etc/cron", "/etc/rc", "/etc/profile", "/etc/bash"),
    "home": ("/home/", "/root/", "/etc/skel/"),
    "devices": ("/lib/udev/", "/etc/udev/", "/usr/lib/udev/", "/lib/modules/", "/boot/"),
}


def require(value, label="identity"):
    if not value:
        raise ValueError(label)


def request(path):
    require(path.is_file() and path.resolve() == path and 0 < path.stat().st_size <= 512, "scope")
    obj = json.loads(path.read_bytes())
    require(type(obj) is dict and set(obj) == {"brands","attempt"} and type(obj["attempt"]) is int
            and 1 <= obj["attempt"] <= 99 and type(obj["brands"]) is list
            and 1 <= len(obj["brands"]) <= 2 and all(a in BRANDS for a in obj["brands"])
            and len(set(obj["brands"])) == len(obj["brands"]), "scope")
    return obj


def digest(path):
    with path.open("rb") as f:
        h = hashlib.sha256()
        for chunk in iter(lambda:f.read(1024**2), b""):
            h.update(chunk)
        return h.hexdigest()


def verify_prior(name, path):
    pin = PINS[name]
    require(path.is_file() and path.resolve() == path and 0 < path.stat().st_size <= 65536
            and digest(path) == pin["report_sha256"], "prior-digest")
    row = json.loads(path.read_bytes())
    require(row["app"] == name and row["source"] == pin["source_commit"] and row["stage"] == "inspected"
            and row["metadata_read"] is row["download_verified"] is True and "failure" not in row
            and row["installed"] is row["launched"] is row["release_approved"] is False
            and row["publisher_sha256"] is None and row["publisher_digest_checked"] is False
            and row["primary_signature_verified"] is False and all(row[k] == pin[k] for k in
            ("host", "bytes", "sha256", "fields")) and
            {k:v["sha256"] for k,v in row["maintainers"].items()} == pin["maintainers"], "prior-identity")
    entry, = row["launchers"]
    require(entry["regular"] and entry["root"] and entry["sha256"] == pin["desktop_sha256"]
            and entry["name"] == pin["desktop"] and entry["fields"]["Exec"] == pin["command"]
            and entry["writable"] is pin["desktop_write_flag"], "prior-launcher")
    require(any(f["path"]==pin["program"] and f["bytes"]==pin["program_bytes"] and f["mode"]==pin["program_mode"]
                and f["root"] is True for f in row["main_files"]), "prior-program")


def verify_source(name, src):
    pin = PINS[name]
    require(src["STATIC"][name] == (pin["selector"], pin["public_object"], pin["bytes"], None)
            and urlsplit(pin["public_object"]).hostname == pin["host"]
            and pin["public_object"].startswith("https://") and pin["public_object"].endswith(".deb"), "source")


def verified_bytes(file, pin):
    require(file.is_file() and file.resolve() == file and file.stat().st_nlink == 1
            and file.stat().st_size == pin["bytes"] and digest(file) == pin["sha256"], "archive-pin")


def acquire(name, folder):
    require(sys.platform == "linux" and sys.flags.isolated and os.geteuid() != 0
            and os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted"
            and os.environ.get("GITHUB_REPOSITORY") == "bzm2008/ming-os"
            and os.environ.get("GITHUB_REF") == "refs/heads/codex/ming-os-27-release"
            and name in request(HERE/"second-request")["brands"]
            and folder.resolve() == folder and folder.is_dir() and not list(folder.iterdir())
            and folder.stat().st_uid == os.getuid() and not folder.stat().st_mode & 0o077, "environment")
    pin = PINS[name]
    verify_prior(name, folder.parent / "prior/report.json")
    src = runpy.run_path(str(HERE/"sources.py"))
    verify_source(name, src)
    # The shared resolver consumes the public selector in memory. It never
    # persists, regenerates or substitutes the vendor's short-lived redirect.
    report = {}
    file = folder / "official.deb"
    src["acquire"](name, file, report)
    require(report["download_verified"] is True and report["host"] == pin["host"]
            and report["publisher_sha256"] is None and not report["publisher_digest_checked"]
            and report["sha256"] == pin["sha256"] and report["bytes"] == pin["bytes"], "download")
    verified_bytes(file, pin)


def signals(raw):
    # Exclude full-line comments; dormant branches, help text and references
    # inside quotes can still match. Export no raw lines or variable values.
    lines = [(n, line[:8192]) for n,line in enumerate(raw.splitlines(), 1)
             if line.strip() and not line.lstrip().startswith(b"#")]
    result = {}
    for role, regex in SIGNALS.items():
        pattern = re.compile(regex, re.I)
        found = [n for n,line in lines if pattern.search(line)]
        if found:
            result[role] = dict(count=len(found), lines=found[:16])
    return result


def scripts(stream, pin):
    seen, other, total = {}, 0, 0
    with tarfile.open(fileobj=stream, mode="r|") as archive:
        for index, item in enumerate(archive):
            name = str(PurePosixPath(item.name))
            total += max(256,item.size)
            require(index < 256 and 0 <= item.size <= MAX_CONTROL and total <= MAX_CONTROL
                    and not item.isdev() and not name.startswith("/") and ".." not in PurePosixPath(name).parts,
                    "control-bounds")
            if name not in pin["maintainers"]:
                if item.isfile() and (item.mode & 0o111 or name in ("config","triggers","templates")):
                    other += 1
                continue
            require(item.isfile() and name not in seen and item.size<=524288,
                    "maintainer-identity")
            raw = archive.extractfile(item).read()
            sha = hashlib.sha256(raw).hexdigest()
            require(sha == pin["maintainers"][name], "maintainer-digest")
            seen[name] = dict(sha256=sha, mode=oct(item.mode), bytes=item.size, signals=signals(raw),
                              safe_owner_mode=item.uid == item.gid == 0 and not item.mode & 0o022,
                              long_lines=any(len(line)>8192 for line in raw.splitlines()))
    require(seen.keys() == pin["maintainers"].keys(), "missing-maintainer")
    return dict(scripts=seen, extra_review_items=other)


def elf(head, length):
    result = dict(amd64=False, executable=False, interpreter="unknown", executable_stack=None,
                  writable_executable_segments=0, entry_in_executable=False)
    if len(head)<64 or head[:7]!=b"\x7fELF\x02\x01\x01":
        return result
    kind,machine,version,entry,offset = struct.unpack_from("<HHIQQ",head,16)
    size,step,count = struct.unpack_from("<HHH",head,52)
    if (kind not in (2,3) or machine!=62 or version!=1 or size!=64 or step!=56 or not 0<count<=256
            or not 64 <= offset <= len(head)-count*step):
        return result
    result.update(amd64=True,interpreter="none")
    segments = 0
    for n in range(count):
        tag, flags, pos, vaddr, _, filesz, memsz, _ = struct.unpack_from("<IIQQQQQQ",head,offset+n*step)
        if pos+filesz>length:
            return result
        if tag==1:
            if filesz>memsz:
                return result
            segments+=1
            if flags & 1 and vaddr<=entry<vaddr+filesz:
                result["entry_in_executable"]=True
            if flags & 3 == 3:
                result["writable_executable_segments"]+=1
        if tag==3:
            if (result["interpreter"]!="none" or not 1<=filesz<=512 or pos+filesz>len(head)):
                return result
            valid = (b"/lib64/ld-linux-x86-64.so.2\x00",b"/lib/x86_64-linux-gnu/ld-linux-x86-64.so.2\x00")
            result["interpreter"]="standard" if head[pos:pos+filesz] in valid else "other"
        if tag==0x6474e551:
            result["executable_stack"]=bool(flags & 1)
    result["executable"]=bool(segments and entry and result["entry_in_executable"]
                              and result["interpreter"] in ("standard","none"))
    return result


def visible(raw, pin):
    fields = {}
    primary = False
    seen = False
    for line in raw.decode("utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("["):
            primary = line == "[Desktop Entry]"
            if primary and seen:
                return False
            seen |= primary
            continue
        key,sep,value=line.partition("=")
        if key=="Exec" and not primary:
            return False
        if primary:
            if not sep or key in fields or key.strip()!=key:
                return False
            fields[key]=value
    return (seen and fields.get("Type")=="Application" and fields.get("Exec")==pin["command"]
            and fields["Exec"].split()[0]==pin["program"] and not fields.get("Path")
            and fields.get("TryExec",pin["program"])==pin["program"] and bool(fields.get("Name"))
            and all(fields.get(k,"false").lower()=="false" for k in
                    ("Hidden","NoDisplay","Terminal","DBusActivatable"))
            and not re.search(SIGNALS["sandbox_disable"],raw,re.I))


def details(item):
    return dict(mode=oct(item.mode & 0o7777), uid_root=item.uid==0, gid_root=item.gid==0,
                group_writable=bool(item.mode & 0o020), world_writable=bool(item.mode & 0o002),
                special=bool(item.mode & 0o6000))


def payload(stream, pin):
    program, desktop = pin["program"], pin["desktop"]
    targets = {program:"program", str(PurePosixPath(program).parent / "chrome-sandbox"):"sandbox",
               "/usr/share/applications/"+desktop:"desktop",
               str(PurePosixPath(program).parent/"entries/applications"/desktop):"desktop"}
    parent_paths = {str(p) for target in targets for p in PurePosixPath(target).parents}
    selected, parents, protected = {}, {}, {}
    archive_flags = dict(group_writable_files=0, world_writable_files=0, writable_directories=0,
                         writable_executables=0, setid_files=0, non_root_files=0, desktop_entries=0,
                         capabilities=0, shell_helpers=0, protected_links=0, unexpected_locations=0)
    total = 0
    with tarfile.open(fileobj=stream, mode="r|") as archive:
        for index,item in enumerate(archive):
            total += max(item.size,256)
            path = PurePosixPath(item.name)
            require(not path.is_absolute() and ".." not in path.parts and len(item.name)<=4096
                    and not item.isdev() and item.size>=0 and index<MAX_FILES and total<=MAX_ARCHIVE, "archive-bounds")
            name = "/" if str(path)=="." else "/"+str(path)
            if name in parent_paths:
                require(name not in parents, "duplicate-parent")
                parents[name]=dict(details(item),directory=item.isdir())
            if item.isdir():
                archive_flags["writable_directories"]+=int(bool(item.mode & 0o022))
                continue
            for group, prefixes in PROTECTED.items():
                if name.startswith(prefixes):
                    protected[group] = protected.get(group,0)+1
            if item.issym() or item.islnk():
                link = os.path.normpath(os.path.join(os.path.dirname(name) if item.issym() else "/", item.linkname))
                archive_flags["protected_links"]+=int(any(link.startswith(paths) for paths in PROTECTED.values()))
            if item.isfile():
                archive_flags["group_writable_files"]+=int(bool(item.mode & 0o020))
                archive_flags["world_writable_files"]+=int(bool(item.mode & 0o002))
                archive_flags["writable_executables"]+=int(bool(item.mode & 0o111 and item.mode & 0o022))
                archive_flags["setid_files"]+=int(bool(item.mode & 0o6000))
                archive_flags["non_root_files"]+=int(item.uid!=0)
                archive_flags["capabilities"]+=int(any(k.endswith(".security.capability") for k in item.pax_headers))
                archive_flags["desktop_entries"]+=int(name.endswith(".desktop"))
                archive_flags["shell_helpers"]+=int(name.endswith(".sh") and bool(item.mode & 0o111))
                if not name.startswith(("/opt/","/usr/share/","/usr/bin/","/usr/lib/")):
                    archive_flags["unexpected_locations"]+=1
            if name not in targets:
                continue
            role = targets[name]
            require(role not in selected and item.isfile() and 0<item.size<=512*1024**2
                    and (role!="desktop" or item.size<=256*1024), "entry-identity")
            with archive.extractfile(item) as f:
                head = f.read(256*1024)
                sha = hashlib.sha256(head)
                for chunk in iter(lambda:f.read(1024**2),b""):
                    sha.update(chunk)
            row = selected[role] = dict(details(item),path=name,sha256=sha.hexdigest(),bytes=item.size)
            if role == "desktop":
                require(row["sha256"] == pin["desktop_sha256"] and bool(item.mode & 0o022)==pin["desktop_write_flag"],
                        "launcher-pin")
                row.update(exact_visible_entry=visible(head,pin),
                           standard_location=name.startswith("/usr/share/applications/"))
            else:
                row["elf"]=elf(head,item.size)
                row["executable_by_user"]=item.mode & 0o111 == 0o111
                if role=="program":
                    require(item.size==pin["program_bytes"] and row["mode"]==pin["program_mode"],"program-pin")
    require("desktop" in selected and "program" in selected, "entry-missing")
    for row in selected.values():
        found = [parents.get(str(p)) for p in PurePosixPath(row["path"]).parents]
        row["parents_unlisted"] = sum(p is None for p in found)
        row["unsafe_parents"] = sum(p is not None and (not p["directory"] or not p["uid_root"]
                                    or not p["gid_root"] or p["group_writable"] or p["world_writable"]
                                    or p["special"]) for p in found)
    return dict(selected=selected, parents=parents, protected_entries=protected, counts=archive_flags)


def findings(control, tree):
    review = set()
    if control["extra_review_items"]:
        review.add("extra-control-files")
    for stage,item in control["scripts"].items():
        if item["long_lines"] or not item["safe_owner_mode"]:
            review.add("maintainer-structure")
        flags = set(item["signals"])
        if flags & {"repository","trust_keys"}:
            review.add("apt-or-key-reference")
        if flags & {"authorization","ownership","setid_change","writable_change","system_policy"}:
            review.add("privileged-change-reference")
        if flags & {"autostart","service","background","remote_reference","downloader"}:
            review.add("background-or-network-reference")
        if flags & {"state_remove","accounts","user_scope","account_lookup"}:
            review.add("account-or-profile-reference")
        if stage in ("prerm","postrm") and flags & {"remove","recursive_remove","state_remove","delegation"}:
            review.add("uninstall-cleanup")
        if flags & {"sandbox_disable","sandbox_helper","setid_change"}:
            review.add("sandbox-change-reference")
        if flags & {"nested_shell","delegation","desktop_edit"}:
            review.add("indirect-execution-or-desktop-edit")
    if tree["protected_entries"] or tree["counts"]["protected_links"]:
        review.add("system-files")
    if tree["counts"]["setid_files"] or tree["counts"]["capabilities"]:
        review.add("special-privileges")
    if tree["counts"]["writable_executables"] or tree["counts"]["writable_directories"]:
        review.add("writable-code-or-directory")
    for role,row in tree["selected"].items():
        if row["unsafe_parents"] or row["special"] or not row["uid_root"] or not row["gid_root"]:
            review.add(role+"-path-or-owner")
        if row["world_writable"] or row["group_writable"]:
            review.add(role+"-writable")
        if role=="desktop":
            if not row["exact_visible_entry"] or not row["standard_location"]:
                review.add("launcher-review")
        else:
            image = row["elf"]
            if (not row["executable_by_user"] or not image["executable"] or image["executable_stack"]
                    or image["writable_executable_segments"]):
                review.add(role+"-elf-review")
    return sorted(review)


def read_archive(file, kind, pin):
    option = "--ctrl-tarfile" if kind=="control" else "--fsys-tarfile"
    parser = scripts if kind=="control" else payload
    with subprocess.Popen(["timeout","190s","dpkg-deb",option,str(file)],stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE,stderr=subprocess.DEVNULL) as process:
        try:
            result = parser(process.stdout,pin)
            while process.stdout.read(65536):
                pass
            require(process.wait(timeout=15)==0, "decompression")
            return result
        finally:
            if process.poll() is None:
                process.kill()


def inspect(name):
    require(sys.platform=="linux" and sys.flags.isolated and os.geteuid()!=0 and Path("/.dockerenv").is_file()
            and set(os.listdir("/sys/class/net"))=={"lo"} and name in request(HERE/"second-request")["brands"],
            "offline-only")
    file = Path("/packet/official.deb")
    pin = PINS[name]
    verified_bytes(file,pin)
    fmt = "\\t".join("${"+k+"}" for k in KEYS)
    fields = subprocess.check_output(["dpkg-deb","--show","--showformat="+fmt,str(file)],stdin=subprocess.DEVNULL,
                                     stderr=subprocess.DEVNULL,timeout=20)
    require(fields.decode().split("\t")==[pin["fields"][k] for k in KEYS],"control-metadata")
    control = read_archive(file,"control",pin)
    tree = read_archive(file,"data",pin)
    return dict(app=name,stage="inspected",static_only=True,prior_run=pin["run"],
                prior_report_sha256=pin["report_sha256"],source_host=pin["host"],
                project_pin_checked=True,archive_sha256=pin["sha256"],bytes=pin["bytes"],
                fields=pin["fields"],command=pin["command"],publisher_sha256=None,publisher_signature_verified=False,
                control=control,payload=tree,review_items=findings(control,tree),manual_review_required=True,
                vm_admitted=False,installed=False,executed=False,release_approved=False,
                dependencies_resolved=False,sandbox_verified=False)


def main():
    if sys.argv[1:]==["select"]:
        obj=request(HERE/"second-request")
        print("brands="+json.dumps(obj["brands"]))
        return
    require(len(sys.argv)>=3 and sys.argv[2] in BRANDS, "scope")
    mode,name=sys.argv[1:3]
    if mode=="retrieve" and len(sys.argv)==4:
        acquire(name,Path(sys.argv[3]))
    elif mode=="inspect" and len(sys.argv)==3:
        print(json.dumps(inspect(name),indent=2,ensure_ascii=False))
    else:
        raise ValueError("scope")


if __name__=="__main__":
    try:
        main()
    except Exception as error:
        allowed = {"prior-digest","prior-identity","prior-launcher","prior-program","source","download","archive-pin",
                   "scope","environment","offline-only","control-bounds","maintainer-identity","maintainer-digest",
                   "missing-maintainer","archive-bounds","duplicate-parent","entry-identity","launcher-pin",
                   "program-pin","entry-missing","control-metadata","decompression","source-changed","hash-mismatch",
                   "release-changed","length","bad-url","redirect-denied","metadata","not-deb","limit"}
        reason = str(error) if type(error) is ValueError and str(error) in allowed else "unverified"
        print("Static package review refused:",reason,file=sys.stderr)
        raise SystemExit(1) from None
