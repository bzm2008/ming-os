"""Offline, pin-bound static review only. No archive extraction, execution or VM admission."""
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import runpy
import subprocess
import sys
import tarfile
import time
from types import SimpleNamespace
from urllib.parse import urlsplit

HERE = Path(__file__).resolve().parent
COMMON = HERE.parent / "brands27"
shared = SimpleNamespace(**runpy.run_path(str(COMMON / "second_review.py")))
sources = SimpleNamespace(**runpy.run_path(str(COMMON / "sources.py")))
require = shared.require
PINS = json.loads((HERE / "pins.json").read_bytes())
# Only the six known public, fixed-path DEBs. No dynamic selectors or redirects.
BRANDS = {
    "115life": ("115life", "life115.desktop", "/opt/115life/Life115",
                "https://down.115.com/client/115pc/lin/115Life_{}.deb", "project-only"),
    "wolai": ("wolai", "wolai.desktop", "/opt/wolai/wolai",
              "https://cdn.wostatic.cn/dist/installers/wolai_{}_amd64.deb", "community-crosscheck"),
    "brave": ("brave-browser", "brave-browser.desktop", "/opt/brave.com/brave/brave",
              "https://brave-browser-apt-release.s3.brave.com/pool/main/b/brave-browser/"
              "brave-browser_{}_amd64.deb", "publisher-digest"),
}
ALIAS = "/usr/bin/brave-browser-stable"
WRAPPER = "/opt/brave.com/brave/brave-browser"
# Extend the isolated copy of the existing signal table. Matches are references,
# not a proof of executed branches, reachability, license or absence of risk.
shared.SIGNALS.update({
    "package_query": rb"\bdpkg(?:-query)?\s+(?:--(?:compare-versions|print-architecture|status|list|show)|-[slW])\b",
    "package_mutation": rb"\b(?:apt(?:-get)?|dpkg)\b.*(?:\b(?:install|remove|purge|update|upgrade|autoremove)\b|\s-[iPr]\b)",
    "network_tool": rb"\b(?:curl|wget|ftp|npm|pip[0-9]?|scp|ssh|rsync)\b",
    "purge_reference": rb"\bpurge\b",
    "upgrade_reference": rb"\b(?:upgrade|failed-upgrade|abort-upgrade)\b",
    "remove_reference": rb"\bremove\b",
    "mime_scope": rb"xdg-mime|/mime/|mimeapps|mime-database",
    "mime_default": rb"xdg-mime\s+default|mimeapps[.]list|xdg-settings\s+set",
    "autostart_cleanup": rb"(?:\brm\b|unlink|rmdir).*autostart",
    "license_reference": rb"licen[sc]e|eula|copyright|terms.of.use|activation",
    "product_reference": rb"life115|115life|wolai|brave",
    "additional_code": rb"\b(?:exec|nohup)\b|/opt/|/usr/(?:local/)?bin/",
    "unsupported_sandbox": rb"--disable-namespace-sandbox|ELECTRON_DISABLE_SANDBOX",
})


def request(path):
    require(path.is_file() and path.resolve() == path and 0 < path.stat().st_size <= 256, "scope")
    obj = json.loads(path.read_bytes())
    require(type(obj) is dict and set(obj) == {"brands", "attempt"} and type(obj["attempt"]) is int
            and 1 <= obj["attempt"] <= 99 and type(obj["brands"]) is list
            and 1 <= len(obj["brands"]) <= len(BRANDS) and all(b in BRANDS for b in obj["brands"])
            and len(set(obj["brands"])) == len(obj["brands"]), "scope")
    return [b + suffix for b in obj["brands"] for suffix in ("-previous", "")]


def origin(app):
    brand = app.split("-")[0]
    require(brand in BRANDS and app in (brand, brand+"-previous"), "scope")
    pin = PINS[app]
    url = BRANDS[brand][3].format(pin["version"].split("-")[0])
    publisher = pin["sha256"] if brand == "brave" else None
    require(sources.STATIC[app] == ("", url, pin["bytes"], publisher)
            and sources.REVIEWED.get(app) == (pin["sha256"] if brand == "wolai" else None), "source")
    return url


def prior(app, file):
    url = origin(app)
    pin = PINS[app]
    require(file.is_file() and file.resolve() == file and 0 < file.stat().st_size <= 65536
            and shared.digest(file) == pin["report_sha256"], "prior-digest")
    row = json.loads(file.read_bytes())
    brand = app.split("-")[0]
    package, desktop, program, _, trust = BRANDS[brand]
    require(row["app"] == app and row["source"] == pin["source_commit"] and row["stage"] == "inspected"
            and row["metadata_read"] is row["download_verified"] is True and "failure" not in row
            and row["installed"] is row["launched"] is row["release_approved"] is False
            and row["host"] == urlsplit(url).hostname and row["primary_signature_verified"] is False
            and row["publisher_sha256"] == sources.STATIC[app][3]
            and row["publisher_digest_checked"] is (brand == "brave")
            and all(row[k] == pin[k] for k in ("bytes", "sha256"))
            and [row["fields"][k] for k in shared.KEYS[:3]] == [package, pin["version"], "amd64"]
            and set(row["maintainers"]) <= {"postinst", "preinst", "prerm", "postrm"}, "prior-identity")
    executable = {"115life": '"'+program+'"', "brave": ALIAS}.get(brand, program)
    entries = row["launchers"]
    names = [desktop] + (["com.brave.Browser.desktop"] if brand == "brave" else [])
    require([entry["name"] for entry in entries] == names and all(
        entry["root"] is entry["regular"] is True and entry["writable"] is False
        and entry["fields"].get("NoDisplay", "false") == ("true" if i else "false")
        and entry["fields"]["Type"] == "Application" and entry["fields"]["Exec"] == executable + " %U"
        for i, entry in enumerate(entries)), "prior-launcher")
    main, = (f for f in row["main_files"] if f["path"] == program)
    require(main["root"] is True and main["mode"] == "0o755", "prior-program")
    return dict(pin, fields=row["fields"], trust=trust, desktop=desktop, program=program,
                program_bytes=main["bytes"], program_mode=main["mode"], command=executable+" %U",
                desktop_sha256=entries[0]["sha256"], desktop_write_flag=False,
                desktops={"/usr/share/applications/"+e["name"]: e["sha256"] for e in entries},
                maintainers={k:v["sha256"] for k,v in row["maintainers"].items()})


def retrieve(app, folder):
    require(sys.platform == "linux" and sys.flags.isolated and os.geteuid() != 0
            and os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted"
            and os.environ.get("GITHUB_REPOSITORY") == "bzm2008/ming-os"
            and os.environ.get("GITHUB_REF") == "refs/heads/codex/ming-os-27-release"
            and folder.resolve() == folder and folder.is_dir() and not list(folder.iterdir())
            and folder.stat().st_uid == os.getuid() and not folder.stat().st_mode & 0o077, "environment")
    pin = prior(app, folder.parent / "prior/report.json")
    file = folder / "official.deb"
    url = origin(app)
    sources.fetch_bound(url, url, pin["bytes"], pin["sha256"], file, {}, time.monotonic())
    shared.verified_bytes(file, pin)


def launcher(raw, pin):
    command = pin["command"]
    execs = [line.strip()[5:] for line in raw.decode("utf-8").splitlines() if line.strip().startswith("Exec=")]
    # Preserve the shared scanner's strict result. For the 115 quoted absolute
    # path, also check precisely the one known spelling, never general shell syntax.
    quoted = command == '"'+pin["program"]+'" %U'
    exact_quoted = False
    if quoted and execs == [command]:
        simple = pin["program"]+" %U"
        exact_quoted = shared.visible(raw.replace(command.encode(), simple.encode()), dict(pin, command=simple))
    return dict(exec_count=len(execs), main_command_refs=execs.count(command),
                other_commands=sum(c != command for c in execs), exact_quoted_entry=exact_quoted,
                signals=shared.signals(raw))


LIFE_AUX = "/usr/bin/115life"
LIFE_LIMIT = 64 * 1024
LIFE_SHELL = {b"#!/bin/sh":"sh", b"#!/usr/bin/sh":"sh", b"#!/bin/bash":"bash", b"#!/usr/bin/bash":"bash"}
LIFE_SIGNALS = {
    "env_assignment": rb"(?:^|[ \t])(?:[a-z_][a-z0-9_]*=|export\b|unset\b|env\b)",
    "loader_env": rb"\b(?:LD_[A-Z0-9_]+|PATH|IFS|ENV|BASH_ENV|PYTHONPATH|PERL5LIB)\b",
    "runtime_env": rb"\b(?:DOTNET_|COREHOST_|GTK_|GDK_|QT_|WEBKIT_|ELECTRON_|XDG_|MONO_|NODE_|GIO_)",
    "sandbox_env": rb"DISABLE.*SANDBOX|SANDBOX.*DISABLE|--no-sandbox|--disable-[a-z-]*sandbox",
    "home_or_temp": rb"/home/|/root/|/tmp/|/var/tmp/|\bHOME\b|~/",
    "directory_change": rb"\b(?:cd|pushd|popd)\b",
    "fixed_directory": rb"^[ \t]*cd[ \t]+['\"]?/opt/115life/?['\"]?[ \t]*$",
    "fixed_program": rb"/opt/115life/Life115(?:$|[ \t'\"])",
    "relative_program": rb"(?:^|[ \t'\"])[.]/Life115(?:$|[ \t'\"])",
    "exec": rb"(?:^|[ \t])exec\b",
    "quoted_argv": rb'"\$@"',
    "other_arguments": rb"\$(?:\*|[0-9]|\{)|(?<!\")\$@",
    "command_expansion": rb"\$\(|[\x60]|[<>]\(",
    "control_or_redirect": rb"[;&|<>]|\\$",
    "conditional": rb"\b(?:if|then|test|case|while|for|until)\b",
    "shell_options": rb"(?:^|[ \t])(?:set|shopt|umask)\b",
    "source_or_eval": rb"(?:^|[ \t])(?:source|[.]|eval)[ \t]",
}


def life_script(raw):
    """Describe references only. Strict means one literal POSIX-style exec line, no other code."""
    lines = raw.split(b"\n")
    interpreter = LIFE_SHELL.get(lines[0], "env" if lines[0].startswith(b"#!/usr/bin/env ") else "other")
    active = [(n,line.strip(b" \t")) for n,line in enumerate(lines,1)
              if line.strip(b" \t") and not line.lstrip(b" \t").startswith(b"#")]
    ordinary = not re.search(rb"[\x00-\x08\x0b-\x1f\x7f]",raw)
    literal = rb'''(?:/opt/115life/Life115|"/opt/115life/Life115"|'/opt/115life/Life115')'''
    forward = literal + rb'[ \t]+"\$@"'
    def matches(expr):
        return [n for n,line in active if re.fullmatch(expr,line)]
    exact = matches(rb"exec[ \t]+"+forward)
    direct = matches(forward)
    flags = {}
    for label,pattern in LIFE_SIGNALS.items():
        found=[n for n,line in active if re.search(pattern,line[:8192],re.I)]
        if found:
            flags[label]=dict(count=len(found), lines=found[:12])
    return dict(interpreter=interpreter, ordinary_lines=ordinary, active_lines=len(active),
                long_lines=any(len(line)>8192 for line in lines), exact_exec_lines=exact[:12],
                exact_call_lines=direct[:12], strict_exec_only=bool(ordinary and lines[0] in LIFE_SHELL
                    and len(active)==len(exact)==1 and not any(line.endswith(b"\\") for line in lines)),
                references=flags, shared_signals=shared.signals(raw))


def life_auxiliary(archive,item):
    # Never follow a link. Hash link text separately from regular-file bytes.
    row=dict(shared.details(item),bytes=item.size,capability=any(
             k.endswith(".security.capability") for k in item.pax_headers),strict_exec_only=False)
    if item.issym() or item.islnk():
        target=item.linkname.encode("utf-8","surrogateescape")
        row.update(kind="symlink" if item.issym() else "hardlink",
                   link_text_sha256=hashlib.sha256(target).hexdigest(),
                   link_target={b"/opt/115life/Life115":"absolute",b"../../opt/115life/Life115":"relative",
                                b"opt/115life/Life115":"archive-relative",
                                b"./opt/115life/Life115":"archive-relative"}.get(target,"other"))
    elif item.isfile():
        require(item.size<=512*1024**2,"extra-bounds")
        with archive.extractfile(item) as stream:
            head=stream.read(256*1024)
            h=hashlib.sha256(head)
            for block in iter(lambda:stream.read(1024**2),b""):
                h.update(block)
        row.update(sha256=h.hexdigest(),executable_by_user=item.mode&0o111==0o111)
        if head.startswith(b"\x7fELF"):
            row.update(kind="elf",elf=shared.elf(head,item.size))
        elif not head:
            row["kind"]="empty"
        elif item.size>LIFE_LIMIT:
            row["kind"]="large-script" if head.startswith(b"#!") else "large-other"
        elif head.startswith(b"#!") or b"\0" not in head:
            script=life_script(head)
            row.update(kind="script" if head.startswith(b"#!") else "text",script=script,
                       strict_exec_only=script["strict_exec_only"])
        else:
            row["kind"]="other-binary"
    else:
        row["kind"]="other"
    return row


def supplemental(stream, pin):
    """Second bounded read for namespaces not covered by the shared ELF scanner."""
    extra, licenses, entries, paths = [], [], {}, {}
    aliases = {ALIAS: "alias", WRAPPER: "wrapper"} if pin["trust"] == "publisher-digest" else {}
    auxiliary_parents={}
    if pin["program"]==BRANDS["115life"][2]:
        aliases[LIFE_AUX]="life_auxiliary"
        auxiliary_parents={"/":"root","/usr":"usr","/usr/bin":"bin"}
    parent_evidence={}
    wanted = {**aliases, **{k: ("primary" if v == pin["desktop_sha256"] else "hidden")
                            for k,v in pin["desktops"].items()}}
    for path in list(wanted):
        for parent in PurePosixPath(path).parents:
            paths[str(parent)] = None
    total = other = 0
    with tarfile.open(fileobj=stream, mode="r|") as archive:
        for index, item in enumerate(archive):
            path = PurePosixPath(item.name)
            total += max(256, item.size)
            require(index < shared.MAX_FILES and total <= shared.MAX_ARCHIVE and 0 <= item.size
                    and not path.is_absolute() and ".." not in path.parts and len(item.name) <= 4096
                    and not item.isdev(), "archive-bounds")
            name = "/" if str(path) == "." else "/"+str(path)
            if name in paths:
                require(paths[name] is None, "duplicate-parent")
                paths[name] = item.isdir() and item.uid == item.gid == 0 and not item.mode & 0o6022
                if name in auxiliary_parents:
                    parent_evidence[auxiliary_parents[name]]=dict(shared.details(item),directory=item.isdir(),
                        searchable_by_user=item.mode&0o111==0o111,capability=any(
                            k.endswith(".security.capability") for k in item.pax_headers))
            if name in wanted:
                role = wanted[name]
                require(role not in entries, "duplicate-entry")
                if role=="life_auxiliary":
                    entries[role]=life_auxiliary(archive,item)
                    continue
                row = entries[role] = dict(shared.details(item), regular=item.isfile(), symlink=item.issym())
                if item.issym() and role == "alias":
                    row["exact_wrapper_target"] = os.path.normpath(os.path.join("/usr/bin",item.linkname)) == WRAPPER
                else:
                    require(item.isfile() and 0 < item.size <= 256*1024, "entry-identity")
                    raw = archive.extractfile(item).read()
                    row["sha256"] = hashlib.sha256(raw).hexdigest()
                    if name in pin["desktops"]:
                        require(row["sha256"] == pin["desktops"][name], "launcher-pin")
                        row.update(launcher(raw, pin))
                    else:
                        row.update(script=raw.startswith(b"#!"), signals=shared.signals(raw))
            elif item.isfile() and re.search(r"licen[sc]e|copyright|^notice\b|eula",path.name,re.I):
                if len(licenses) < 24 and 0 < item.size <= 8*1024**2:
                    raw = archive.extractfile(item).read()
                    licenses.append(dict(sha256=hashlib.sha256(raw).hexdigest(), bytes=item.size,
                                         eula_name="eula" in path.name.lower()))
                else:
                    other += 1
            elif item.isfile() and (name.endswith((".desktop",".service",".socket",".timer"))
                                    or name.startswith(shared.PROTECTED["autostart"])):
                require(len(extra) < 32 and item.size <= 512*1024, "extra-bounds")
                raw = archive.extractfile(item).read()
                extra.append(dict(desktop=name.endswith(".desktop"), signals=shared.signals(raw),
                                         sha256=hashlib.sha256(raw).hexdigest(), **shared.details(item)))
    require(all(wanted[k] in entries for k in pin["desktops"]), "entry-missing")
    for name,role in wanted.items():
        if role in entries:
            parents = [paths[str(p)] for p in PurePosixPath(name).parents]
            entries[role].update(unsafe_parents=parents.count(False), parents_unlisted=parents.count(None))
    if auxiliary_parents:
        auxiliary=entries.setdefault("life_auxiliary",dict(kind="absent",strict_exec_only=False))
        auxiliary["parents"]=parent_evidence
        auxiliary["parent_chain_safe"]=(len(parent_evidence)==3 and all(
            d["directory"] and d["uid_root"] and d["gid_root"] and d["searchable_by_user"]
            and not any(d[k] for k in ("group_writable","world_writable","special","capability"))
            for d in parent_evidence.values()))
    return dict(entries=entries, extra_startup=extra, license_samples=licenses,
                other_license_names=other, alias_chain_review=bool(aliases))


def inspect(app):
    require(sys.platform == "linux" and sys.flags.isolated and os.geteuid() != 0
            and Path("/.dockerenv").is_file() and set(os.listdir("/sys/class/net")) == {"lo"}, "offline-only")
    pin = prior(app, Path("/prior/report.json"))
    file = Path("/packet/official.deb")
    shared.verified_bytes(file, pin)
    fmt = "\t".join("${"+k+"}" for k in shared.KEYS)
    fields = subprocess.check_output(["dpkg-deb", "--show", "--showformat="+fmt, str(file)],
                                     stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=20)
    require(fields.decode().split("\t") == [pin["fields"][k] for k in shared.KEYS], "control-metadata")
    control = shared.read_archive(file, "control", pin)
    tree = shared.read_archive(file, "data", pin)
    with subprocess.Popen(["timeout","150s","dpkg-deb","--fsys-tarfile",str(file)],
                          stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as proc:
        try:
            extra = supplemental(proc.stdout, pin)
            while proc.stdout.read(65536):
                pass
            require(proc.wait(timeout=10)==0, "decompression")
        finally:
            if proc.poll() is None:
                proc.kill()
    findings = shared.findings(control, tree)
    if "life_auxiliary" in extra["entries"]:
        auxiliary=extra["entries"]["life_auxiliary"]
        auxiliary["identical_to_program"]=auxiliary.get("sha256")==tree["selected"]["program"]["sha256"]
        findings.append("auxiliary-entry-review")
    for role,row in tree["selected"].items():
        row.pop("path")
        if row["parents_unlisted"]:
            findings.append(role+"-parents-unlisted")
    tree.pop("parents")
    if extra["extra_startup"] or extra["alias_chain_review"]:
        findings.append("additional-launch-paths")
    keyring = "brave-keyring" in pin["fields"]["Depends"]
    if keyring:
        findings.append("vendor-keyring-dependency")
    return dict(schema="ming.localbrands.static.v1", stage="inspected", app=app,
                prior_run=pin["run"], prior_sha256=pin["report_sha256"], archive_sha256=pin["sha256"],
                bytes=pin["bytes"], digest_provenance=pin["trust"], field_identity_checked=True,
                project_pin_checked=True, publisher_signature_verified=False,
                control=control, payload=tree, supplemental=extra, review_items=sorted(set(findings)),
                static_only=True, manual_review_required=True, sandbox_verified=False, vm_admitted=False,
                dependencies_resolved=False, installed=False, executed=False, upgrade_tested=False,
                license_verified=False, terms_accepted=False, redistribution_approved=False, release_approved=False)


def main(args):
    selected = request(HERE / "request")
    if args == ["select"]:
        print("apps="+json.dumps(selected))
        return
    require(len(args) >= 2 and args[1] in selected, "scope")
    mode, app = args[:2]
    if mode == "retrieve" and len(args) == 3:
        retrieve(app, Path(args[2]))
    elif mode == "inspect" and len(args) == 2:
        print(json.dumps(inspect(app), sort_keys=True, indent=2))
    else:
        raise ValueError("scope")


if __name__ == "__main__":
    try:
        main(sys.argv[1:])
    except Exception as error:
        reasons = {"scope","environment","offline-only","prior-digest","prior-identity","prior-launcher",
                   "prior-program","source","archive-pin","control-bounds","maintainer-digest","archive-bounds",
                   "launcher-pin","program-pin","entry-identity","entry-missing","control-metadata","decompression",
                   "source-changed","hash-mismatch","length","redirect-denied","not-deb","limit","extra-bounds"}
        reason = str(error) if type(error) is ValueError and str(error) in reasons else "unverified"
        print("Static inspection refused:", reason, file=sys.stderr)
        raise SystemExit(1) from None
