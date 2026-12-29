"""Networkless DEB inspection only. Never extract files or invoke a package program."""
import hashlib
import io
import os
from pathlib import Path, PurePosixPath
import re
import runpy
import shlex
import subprocess
import sys
from types import SimpleNamespace

HERE=Path(__file__).resolve().parent
sys.path[:0]=[str(HERE),str(HERE.parent/"daily27")]
import catalog as policy
from catalog import require

SECOND=runpy.run_path(str(HERE.parent/"brands27/second_review.py"))
PRIMARY_PATH=re.compile(r"(?:usr/(?:bin|lib|libexec|share)|bin|opt)/[A-Za-z0-9_./+ -]{1,205}")
DESKTOP=re.compile(r"[A-Za-z0-9][A-Za-z0-9_.+ -]{0,150}[.]desktop")
PROGRAM_LIMIT=512*1024**2
SHELL_LIMIT=512*1024
DANGER={"repo","repository","trust_keys","sandbox_disable","state_remove","setid_change","system_policy",
        "authorization","accounts","service","autostart","downloader","writable_change","remote_reference"}
BANNED_OPTIONS=re.compile(rb"--(?:no-sandbox|disable-(?:sandbox|seccomp-filter-sandbox|setuid-sandbox|gpu-sandbox))(?:[\s=]|$)"
                          rb"|(?:QTWEBENGINE_DISABLE_SANDBOX|WEBKIT_DISABLE_SANDBOX_THIS_IS_DANGEROUS)\s*=\s*1",re.I)


def safe_path(value):
    return bool(PRIMARY_PATH.fullmatch(value) and str(PurePosixPath(value))==value
                and ".." not in PurePosixPath(value).parts and " --" not in value)


def script_review(raw):
    # These are syntax hints, not proof that commands execute. Never return
    # literal commands, variables, paths, arguments or script fragments.
    lines = raw.splitlines()
    comments = [line.lstrip()[1:].lstrip() for line in lines if line.lstrip().startswith(b"#")]
    active = SECOND["signals"](raw)
    comment_only=sorted(set(SECOND["signals"](b"\n".join(comments)))-set(active))
    structural=set()
    depth=0
    for number,line in enumerate(lines,1):
        clean=line.strip()[:8192]
        if clean.startswith(b"#"):
            continue
        if re.match(rb"(?:fi|esac|done)\b",clean):
            depth=max(0,depth-1)
        if re.match(rb"(?:if|case|while|until|for|elif)\b",clean) and not clean.startswith(b"elif"):
            depth+=1
        if depth or b"&&" in clean or b"||" in clean:
            structural.add(number)
        if re.search(rb";\s*(?:fi|esac|done)\b",clean):
            depth=max(0,depth-1)
    for entry in active.values():
        entry["possibly_guarded"]=[n for n in entry["lines"] if n in structural]
    return dict(signals=active,comment_only=comment_only,manual_scope_review=True,
                long_line=any(len(line)>8192 for line in lines),
                sandbox_option=any(BANNED_OPTIONS.search(line) for line in lines if not line.lstrip().startswith(b"#")))


def desktop_shape(raw):
    section=None
    seen=set()
    ambiguous=False
    alternate=0
    for line in raw.decode("utf-8").splitlines():
        if not line or line.lstrip().startswith("#"):
            continue
        if line.startswith("["):
            section=line.strip()
            continue
        k,sep,v=line.partition("=")
        if section!="[Desktop Entry]":
            alternate+=int(k=="Exec")
            continue
        if k in seen or not sep or k!=k.strip() or (k=="Path" and v) or (k=="Terminal" and v.lower()!="false"):
            ambiguous=True
        seen.add(k)
    return dict(ambiguous=ambiguous,alternate_commands=alternate)


def new_audit(api):
    class Review(api.ArchiveReview):
        def __init__(self):
            super().__init__({"launchers":()})
            self.executables={}
            self.shapes={}
            self.extra_paths={}
            self.links_to_system=0
            self.unsafe_directories=0
            self.unsafe_scripts=0
            self.capabilities=0
            self.wrapper_bytes=0
            self.unclassified_wrappers=0

        def review_control(self, member, path, tar):
            if path not in api.SCRIPT_NAMES:
                return super().review_control(member,path,tar)
            raw=api.read_member(tar,member,api.SCRIPT_LIMIT,"maintainer-size")
            super().review_control(member,path,SimpleNamespace(extractfile=lambda _:io.BytesIO(raw)))
            review=script_review(raw)
            if set(review["signals"]) & DANGER:
                self.unsafe_scripts+=1
            row=self.maintainers[path]
            row.update(review, owner_mode_ok=member.uid==member.gid==0 and not member.mode&0o022)

        def review_data(self, member, path, tar):
            super().review_data(member,path,tar)
            node=self.nodes[path]
            if member.isdir() and (not node["root_owned"] or node["writable_by_nonroot"]):
                self.unsafe_directories+=1
            if any(k.endswith(".security.capability") for k in member.pax_headers):
                self.capabilities+=1
            for key,prefixes in SECOND["PROTECTED"].items():
                if not member.isdir() and ("/"+path).startswith(prefixes):
                    self.extra_paths[key]=self.extra_paths.get(key,0)+1
                if node.get("target") and ("/"+node["target"]).startswith(prefixes):
                    self.links_to_system+=1

        def review_desktop(self, member, path, tar, node):
            if not member.isfile():
                return super().review_desktop(member,path,tar,node)
            raw=api.read_member(tar,member,api.DESKTOP_LIMIT,"desktop-size")
            self.shapes[path]=desktop_shape(raw)
            super().review_desktop(member,path,SimpleNamespace(extractfile=lambda _:io.BytesIO(raw)),node)

        def review_small_executable(self, tar, member, node):
            path=api.member_path(member.name)
            if member.isfile() and re.fullmatch(r"opt/apps/[^/]+/entries/applications/[^/]+[.]desktop",path):
                require(len(self.launchers)<64,"desktop-limit")
                raw=api.read_member(tar,member,api.DESKTOP_LIMIT,"desktop-size")
                self.shapes[path]=desktop_shape(raw)
                self.launchers[path]=dict(entry=PurePosixPath(path).name,path=path,regular=True,
                    root_owned=node["root_owned"],writable_by_nonroot=node["writable_by_nonroot"],
                    sha256=hashlib.sha256(raw).hexdigest(),fields=api.desktop_fields(raw))
                return
            if not member.isfile() or not node["executable"]:
                return
            require(len(self.executables)<12000 and 0<=member.size<=PROGRAM_LIMIT,"program-bound")
            with tar.extractfile(member) as stream:
                head=stream.read(SHELL_LIMIT)
                h=hashlib.sha256(head)
                size=len(head)
                for chunk in iter(lambda:stream.read(1024**2),b""):
                    h.update(chunk)
                    size+=len(chunk)
            require(size==member.size,"truncated-program")
            row=self.executables[path]=dict(bytes=size,sha256=h.hexdigest(),mode=node["mode"],kind="unknown")
            if head.startswith(b"#!"):
                row["kind"]="script"
                if size>SHELL_LIMIT or self.wrapper_bytes+size>8*1024**2 or self.small_script_scan_count>=256:
                    self.unclassified_wrappers+=1
                    return
                self.wrapper_bytes+=size
                super().review_small_executable(SimpleNamespace(extractfile=lambda _:io.BytesIO(head)),member,node)
                row["audit"]=script_review(head)
            else:
                node["wrapper_checked"]=True
                if head.startswith(b"\x7fELF"):
                    row.update(kind="elf",elf=SECOND["elf"](head,size))
    return Review()


def parent_info(nodes,path):
    result=dict(unlisted=0, unsafe=0, root_entry_unlisted=False, nonroot_ancestors_unlisted=0)
    for parent in PurePosixPath(path).parents:
        item=nodes.get(str(parent))
        if item is None:
            result["unlisted"]+=1
            if str(parent)==".":
                result["root_entry_unlisted"]=True
            else:
                result["nonroot_ancestors_unlisted"]+=1
        elif (not item["directory"] or not item["root_owned"] or item["writable_by_nonroot"]
              or int(item["mode"],8)&0o7000):
            result["unsafe"]+=1
    return result


def chain(audit,path):
    rows=[]
    seen=set()
    while path in audit.nodes and path not in seen and len(rows)<20:
        seen.add(path)
        node=audit.nodes[path]
        row=dict(mode=node["mode"],root=node["root_owned"],link=bool(node.get("target")),
                 writable=node["writable_by_nonroot"],parents=parent_info(audit.nodes,path))
        if safe_path(path):
            row["path"]="/"+path
        rows.append(row)
        if not row["link"]:
            break
        path=node["target"]
    return rows


def launchers(api,audit):
    live=[]
    # Select visible main entries without trusting a package-provided brand
    # name or treating a hidden URL handler as the primary launcher.
    for item in audit.launchers.values():
        fields=item.get("fields",{})
        if (fields.get("Type")=="Application" and fields.get("Hidden","false").lower()!="true"
                and fields.get("NoDisplay","false").lower()!="true"):
            live.append(item["entry"])
    audit.policy["launchers"]=tuple(live)
    base=audit.result()
    entries=[]
    for info in base["launchers"]:
        name=info["entry"]
        if name not in live or info["hidden"] or info["no_display"] or not info["regular"]:
            continue
        path=info["path"]
        require(path and path in audit.launchers and DESKTOP.fullmatch(name) and safe_path(path),"launcher-name")
        raw=audit.launchers[path]
        fields=raw["fields"]
        parent=parent_info(audit.nodes,path)
        shape=audit.shapes[path]
        entry=dict(desktop=name,desktop_path="/"+path,desktop_sha256=info["sha256"],desktop_mode=audit.nodes[path]["mode"],
                   root_owned=info["root_owned"],writable=info["writable_by_nonroot"],parents=parent,
                   dbus_activation=fields.get("DBusActivatable","false").lower()!="false",**shape)
        command=fields.get("Exec","")
        entry["sandbox_disable"]=bool(info["sandbox_disable_in_exec"] or BANNED_OPTIONS.search(command.encode()))
        entry["command_sha256"]=hashlib.sha256(command.encode()).hexdigest()
        try:
            parts=shlex.split(command)
        except ValueError:
            parts=[]
        entry["arguments_review_needed"]=(not parts or any(arg not in ("%f","%u","%U","%F") for arg in parts[1:]))
        entry["try_exec_differs"]=bool(parts and fields.get("TryExec",parts[0])!=parts[0])
        entry["verified_elf"]=False
        entries.append(entry)
        if not parts:
            entry["failure"]="unparsed"
            continue
        try:
            options=api.desktop_command(fields)
        except (api.AuditError,ValueError):
            entry["failure"]="desktop-command"
            continue
        found=[candidate for candidate in options if candidate in audit.nodes]
        entry["package_path_hits"]=len(found)
        entry["absolute_exec"]=parts[0].startswith("/")
        if len(found)!=1:
            entry["failure"]="ambiguous-or-external-command"
            continue
        hops=chain(audit,found[0])
        entry["hops"]=hops
        if not hops or any("path" not in hop for hop in hops):
            entry["failure"]="unverified-path"
            continue
        resolved=hops[-1]["path"][1:]
        candidate=audit.executables.get(resolved)
        if not candidate or hops[-1]["link"]:
            entry["failure"]="unresolved-executable"
            continue
        entry["target"]=candidate
        if "target" not in info or info["target"]["resolved_path"]!="/"+resolved:
            entry["failure"]="shared-launcher-check"
            continue
        entry["verified_elf"]=bool(path.startswith("usr/share/applications/") and not entry["sandbox_disable"] and not entry["dbus_activation"]
            and not entry["try_exec_differs"] and not shape["ambiguous"] and not shape["alternate_commands"]
            and not parent["unsafe"] and not int(entry["desktop_mode"],8)&0o7022
            and all(h["root"] and not h["parents"]["unsafe"] for h in hops) and not int(candidate["mode"],8)&0o7022
            and candidate["kind"]=="elf" and candidate["elf"]["executable"] and not candidate["elf"]["executable_stack"]
            and not candidate["elf"]["writable_executable_segments"])
    return entries,base


def version_matches(value,tag):
    expected=".".join(str(n) for n in policy.numeric(tag))
    return bool(re.fullmatch(re.escape(expected)+r"(?:-[0-9A-Za-z+.~]+)?",value)
                and not re.search(r"(?:alpha|beta|rc[0-9]|dev|nightly|preview)",value,re.I))


def package_identity(api,path):
    try:
        fields=api.package_fields(path)
    except api.AuditError as exc:
        # Retain the actual spelling of invalid mixed-case package names
        # as a hard hold. Do not rewrite them into installable identities.
        if str(exc)!="control-fields":
            raise
        raw=subprocess.check_output(["dpkg-deb","--showformat=${Package}\\t${Version}\\t${Architecture}",
                                     "--show",str(path)],stderr=subprocess.DEVNULL,timeout=20)
        values=raw.decode("ascii").split("\t")
        require(len(values)==3 and re.fullmatch("[a-zA-Z0-9][a-zA-Z0-9+.-]{1,100}", values[0])
                and api.VERSION.fullmatch(values[1]) and values[2] in ("amd64","all","arm64"),"control-identity")
        fields=dict(zip(("Package","Version","Architecture"),values))
        fields["limited"]=True
    return fields


def inspect_archive(api,path,pin):
    require(path.is_file() and path.resolve()==path and path.stat().st_nlink==1
            and path.stat().st_size==pin["bytes"] and api.file_sha256(path)==pin["sha256"],"packet-integrity")
    fields=package_identity(api,path)
    audit=new_audit(api)
    control=api.inspect_archive(path,audit,"control")
    data=api.inspect_archive(path,audit,"data")
    entries,base=launchers(api,audit)
    evidence=base["license_evidence"]
    def diagnostic(path, item):
        return dict(path="/"+path,root_owned=audit.nodes[path]["root_owned"],
                    writable=audit.nodes[path]["writable_by_nonroot"],parents=parent_info(audit.nodes,path), **item)
    helper=[diagnostic(p,row) for p,row in audit.executables.items()
            if p.endswith("/chrome-sandbox") and safe_path(p)][:4]
    # A launcher wrapper cannot prove which binary ultimately runs. Expose
    # only bounded ELF candidates for manual comparison instead.
    candidates=[]
    if len(entries)!=1 or not entries[0]["verified_elf"]:
        for name,exe in sorted(audit.executables.items(),key=lambda pair:-pair[1]["bytes"]):
            if (exe["kind"]=="elf" and exe["elf"]["executable"] and safe_path(name)
                    and not re.search(r"[.]so(?:[.]|$)|/chrome-sandbox$",name)):
                candidates.append(diagnostic(name,exe))
            if len(candidates)>=5:
                break
    valid=bool(not fields.get("limited") and policy.PACKAGE.fullmatch(fields["Package"])
               and fields["Architecture"]=="amd64" and version_matches(fields["Version"],pin["tag"]))
    return dict(package=fields["Package"],version=fields["Version"],architecture=fields["Architecture"],
                identity_matches=valid,control_entries=control["entries"],archive_entries=data["entries"],
                footprint_estimate=data["estimated_expanded_bytes"],desktop_count=len(base["launchers"]),
                visible_entries=entries,elf_candidates=candidates,sandbox_helpers=helper,
                sensitive_paths={k:v["count"] for k,v in audit.sensitive_paths.items()},
                extra_protected_entries=audit.extra_paths,links_to_system=audit.links_to_system,
                nonroot_files=audit.nonroot_regular_files,nonroot_executables=audit.nonroot_executables,
                setid_files=audit.special_mode_files,writable_root_executables=audit.privileged_writable_files,
                unsafe_directories=audit.unsafe_directories,capabilities=audit.capabilities,
                skipped_wrappers=audit.unclassified_wrappers,maintainers=audit.maintainers,
                risky_maintenance_signals=audit.unsafe_scripts,
                matched_license_files=evidence["matched_paths"],
                contains_matching_license=any(x["sha256"]==pin["license_sha256"] for x in evidence["file_hashes"]),
                pre_depends_declared=bool(fields.get("Pre-Depends")),replaces_declared=bool(fields.get("Replaces")),
                conflicts_declared=bool(fields.get("Conflicts") or fields.get("Breaks")))


def pair(obj,packets):
    import pins_inspect as api
    require(Path(api.__file__).resolve()==policy.DAILY/"pins_inspect.py","inspection-library")
    app=obj["app"]
    rows=[]
    for label,record,pin in zip(policy.LABELS,obj["versions"],policy.releases(app)):
        require(record["label"]==label,"packet-order")
        row=inspect_archive(api,packets/(label+".deb"),pin)
        record["inventory"]=row
        rows.append(row)
    current,previous=rows
    package_match=current["package"]==previous["package"]
    ordered=subprocess.run(["dpkg","--compare-versions",current["version"],"gt",previous["version"]],
                           stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=10).returncode==0
    ids=[{entry["desktop"] for entry in row["visible_entries"]} for row in rows]
    matches=policy.store_matches(app,{r["package"] for r in rows}|{n[:-8] for group in ids for n in group})
    identity=bool(package_match and ordered and not matches and all(r["identity_matches"] for r in rows))
    launch=bool(ids[0]==ids[1] and all(len(row["visible_entries"])==1
        and row["visible_entries"][0]["verified_elf"] for row in rows))
    risk=any(row[key] for row in rows for key in ("sensitive_paths","extra_protected_entries","links_to_system",
        "nonroot_executables","setid_files","writable_root_executables","unsafe_directories","capabilities",
        "skipped_wrappers","risky_maintenance_signals","pre_depends_declared","replaces_declared","conflicts_declared"))
    risk = risk or any(not item["owner_mode_ok"] or item["long_line"] or item["sandbox_option"]
                       for r in rows for item in r["maintainers"].values())
    risk = risk or any(entry["arguments_review_needed"] or entry["parents"]["unlisted"]
        or any(h["parents"]["unlisted"] for h in entry.get("hops",[]))
        for r in rows for entry in r["visible_entries"])
    obj.update(same_package=package_match,version_increases=ordered,desktop_ids_match=bool(ids[0] and ids[0]==ids[1]),
               store_identity_matches=matches,pair_identity_verified=identity,launcher_pair_verified=launch,
               risk_hints=bool(risk),pair_scanned=True,pair_static_verified=identity and launch and not risk,manual_review_required=True)
    if matches:
        obj["static_class"]="existing-channel"
    elif not identity or not launch:
        obj["static_class"]="identity-hold"
    if app=="xournalpp":
        obj.update(pair_static_verified=False,license_review_required=True)
        if not matches and identity and launch:
            obj["static_class"]=policy.XOURNAL_HOLD
