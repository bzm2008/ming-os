"""Static supplement for the one pinned Tencent Docs DEB, never an installer.

Only fixed labels, line numbers, counts, and digests leave the parser. Even
literal-looking shell commands are static candidates, not execution evidence.
"""
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shlex
import subprocess
import sys
import tarfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
import second_review as shared

HERE = Path(__file__).resolve().parent
BRAND = "tencent-docs"
RUN = 52716716381
SOURCE = "3dd516f1bde78426a0d0e5bf2c753d45e277fce6"
PRIOR_SHA = "0586a886a97607254ee7aa73a2cc3c5b7eb7c4b3af3dbb7dfc9fa5b500ca663e"
SELECTOR = "https://docs.qq.com/api/package/get?channel_id=30001&version_id=latest&package_name=TencentDocs-x64.deb"
OBJECT = "https://desktop-gz.docs.qq.com/Installer/30001/3.15.0/TencentDocs-x64.deb"
PIN = dict(bytes=387385044, sha256="558c9dfebb6e09324c0360f6c27f73601e4176b8a8c00aa9b244d9d51912e584")
HOST = "desktop-gz.docs.qq.com"
FIELDS = {
    "Package": "tdappdesktop", "Version": "3.15.0", "Architecture": "amd64",
    "Depends": "libgtk-3-0, libnotify4, libnss3, libxss1, libxtst6, xdg-utils, libatspi2.0-0, libuuid1, libsecret-1-0",
    "Pre-Depends": "", "Conflicts": "com.qq.docs.tdappdesktop", "Breaks": "",
    "Replaces": "com.qq.docs.tdappdesktop", "Installed-Size": "1296345",
}
MAINTAINERS = {
    "postinst": "736d6e1f826dafcf3e212ca08ac88772f88a95bc8c59faff9fa56d832d325132",
    "postrm": "fb4508b3b75aa8d76ac18a3a2b9bbd44c73ddc1901da81dc77ef4299b4b2f6fa",
}
ROOT = "/opt/腾讯文档"
PROGRAM = ROOT + "/tdappdesktop"
DESKTOP = "/usr/share/applications/tdappdesktop.desktop"
SANDBOX = ROOT + "/chrome-sandbox"
DESKTOP_SHA = "ba3ecd1595f373c666859e2ea2ca31862811c01119d264c0586be3fad06fa1a9"
COMMAND = '"/opt/腾讯文档/tdappdesktop" %U'
TARGETS = {PROGRAM: "program", DESKTOP: "desktop", SANDBOX: "sandbox"}
ROLES = dict(shared.SIGNALS, products=rb"tdappdesktop|TencentDocs|docs[.]qq[.]com")
LITERAL_COMMANDS = {
    "chmod": "chmod", "chown": "ownership", "chgrp": "ownership", "install": "install",
    "setcap": "authorization", "sudo": "authorization", "pkexec": "authorization", "su": "authorization",
    "curl": "downloader", "wget": "downloader", "apt": "package-manager", "apt-get": "package-manager",
    "dpkg": "package-manager", "npm": "package-manager", "pip": "package-manager", "gpg": "trust-key",
    "apt-key": "trust-key", "rm": "remove", "rmdir": "remove", "unlink": "remove", "shred": "remove",
    "mkdir": "mkdir", "mv": "file-change", "cp": "file-change", "ln": "file-change", "tee": "file-change",
    "sed": "file-change", "xdg-mime": "desktop", "xdg-desktop-menu": "desktop", "xdg-icon-resource": "desktop",
    "update-desktop-database": "desktop", "update-mime-database": "desktop", "gtk-update-icon-cache": "desktop",
    "systemctl": "service", "invoke-rc.d": "service", "update-rc.d": "service", "kill": "process-stop",
    "killall": "process-stop", "pkill": "process-stop", "find": "file-traversal",
    "update-alternatives": "alternatives", "sh": "delegation", "bash": "delegation",
    "eval": "delegation", "source": "delegation", ".": "delegation", "exec": "delegation",
}
REQUIRE = shared.require


def verify_prior(path=HERE / "tencentdocs-prior-52716716381.json"):
    REQUIRE(path.is_file() and path.resolve() == path and path.stat().st_size < 65536
            and shared.digest(path) == PRIOR_SHA, "prior-digest")
    row = json.loads(path.read_bytes())
    REQUIRE(all(row[k] is True for k in ("static_only", "release_hold", "download_verified", "metadata_read", "project_pin_checked"))
            and all(row[k] is False for k in ("store_direct_install", "installed", "launched", "release_approved",
                                             "update_verified", "authorized_for_redistribution", "publisher_digest_checked",
                                             "primary_signature_verified", "independent_signature_verified"))
            and row["publisher_sha256"] is None and row["new_application_count"] == 0
            and row["app"] == BRAND and row["source"] == SOURCE and row["stage"] == "inspected"
            and row["host"] == HOST and row["fields"] == FIELDS and "failure" not in row
            and all(row[k] == PIN[k] for k in PIN)
            and {k: v["sha256"] for k, v in row["maintainers"].items()} == MAINTAINERS, "prior-identity")
    entry, = row["launchers"]
    REQUIRE(entry["name"] == "tdappdesktop.desktop" and entry["sha256"] == DESKTOP_SHA
            and entry["regular"] is entry["root"] is True and entry["writable"] is False
            and entry["fields"]["Exec"] == COMMAND, "prior-launcher")


def verify_source():
    import sources
    REQUIRE(sources.STATIC[BRAND] == (SELECTOR, OBJECT, PIN["bytes"], None)
            and sources.REVIEWED[BRAND] == PIN["sha256"], "source")
    return sources


def selection():
    path = HERE / "tencentdocs-secondary-request"
    REQUIRE(path.is_file() and path.resolve() == path and 0 < path.stat().st_size <= 128, "scope")
    request = json.loads(path.read_bytes())
    REQUIRE(type(request) is dict and set(request) == {"brand", "attempt"} and request["brand"] == BRAND
            and type(request["attempt"]) is int and 1 <= request["attempt"] <= 99, "scope")


def retrieve(folder):
    REQUIRE(sys.platform == "linux" and sys.flags.isolated and os.geteuid() != 0
            and os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted"
            and os.environ.get("GITHUB_REPOSITORY") == "bzm2008/ming-os"
            and os.environ.get("GITHUB_REF") == "refs/heads/codex/ming-os-27-release"
            and folder.resolve() == folder and folder.is_dir() and not list(folder.iterdir())
            and folder.stat().st_uid == os.getuid() and not folder.stat().st_mode & 0o077, "environment")
    selection()
    verify_prior()
    source = verify_source()
    # The common resolver validates the temporary redirect's exact host/path
    # and pinned bytes. Do not save or display its query or pass credentials.
    result = {}
    packet = folder / "official.deb"
    source.acquire(BRAND, packet, result)
    REQUIRE(result["download_verified"] is True and result["host"] == HOST
            and result["publisher_sha256"] is None and result["publisher_digest_checked"] is False
            and result["project_pin_checked"] is True and result["release_hold"] is True
            and result["store_direct_install"] is False and result["new_application_count"] == 0
            and all(result[k] == PIN[k] for k in PIN), "download")
    shared.verified_bytes(packet, PIN)


def split_comment(line):
    """Recognize obvious shell comments without interpreting shell expressions."""
    quote = None
    escaped = False
    for index, char in enumerate(line):
        if escaped:
            escaped = False
            continue
        if char == "\\" and quote != "'":
            escaped = True
        elif quote:
            if char == quote:
                quote = None
        elif char in "'\"":
            quote = char
        elif char == "#" and (index == 0 or line[index-1].isspace() or line[index-1] in ";|&()"):
            return line[:index], line[index:], False
    return line, "", bool(quote or escaped)


def summarize(lines):
    return {key: {"count": len(values), "lines": values[:32]} for key, values in sorted(lines.items()) if values}


def record(mapping, label, number):
    values = mapping.setdefault(label, [])
    if not values or values[-1] != number:
        values.append(number)


def path_roles(args):
    labels = set()
    for arg in args:
        if "chrome-sandbox" in arg:
            labels.add("sandbox-helper")
        if ".desktop" in arg or "/share/applications" in arg:
            labels.add("desktop-entry")
        if ROOT in arg or "tdappdesktop" in arg:
            labels.add("product-reference")
        if arg.startswith("/etc/") or arg.startswith("/usr/") or arg.startswith("/var/"):
            labels.add("system-path")
        if "$HOME" in arg or "${HOME}" in arg or arg.startswith(("/home/", "/root/", "~/")) or ".config/" in arg:
            labels.add("user-state")
        if "$" in arg or "`" in arg:
            labels.add("variable-target")
    return labels


def literal_commands(code, number, out):
    lexer = shlex.shlex(code, posix=True, punctuation_chars="();|&<>")
    lexer.whitespace_split = True
    lexer.commenters = ""
    tokens = list(lexer)
    segment = []
    uncertain = False
    for token in tokens + [";"]:
        if re.fullmatch(r"[();|&]+", token):
            while segment and (segment[0] in {"if", "then", "else", "elif", "do", "while", "until", "!", "command"}
                               or re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", segment[0])):
                segment.pop(0)
            if segment:
                name = PurePosixPath(segment[0]).name
                role = LITERAL_COMMANDS.get(name)
                if role:
                    record(out, role, number)
                    for path_role in path_roles(segment[1:]):
                        record(out, role + ":" + path_role, number)
                    if role == "chmod":
                        for mode in segment[1:]:
                            if re.fullmatch(r"[0-7]{3,4}", mode):
                                numeric = int(mode, 8)
                                if numeric & 0o6000:
                                    record(out, "chmod:setid", number)
                                if numeric & 0o022:
                                    record(out, "chmod:group-or-world-write", number)
                            if re.fullmatch(r"[ugoa]*[+=][rwxXst]+", mode):
                                if "s" in mode:
                                    record(out, "chmod:setid", number)
                                if "w" in mode and not mode.startswith("u"):
                                    record(out, "chmod:group-or-world-write", number)
            segment = []
        else:
            segment.append(token)
            if token.startswith(("$", "`", "<", ">")):
                uncertain = True
    return uncertain


def script_evidence(raw):
    comments, references, candidates, uncertain = {}, {}, {}, []
    # Multiline shell constructs cannot be interpreted safely by a lexical
    # pass. Preserve the ambiguity and all static references for human review.
    multiline_context = False
    for number, original in enumerate(raw.decode("utf-8", "replace").splitlines(), 1):
        line = original[:8192]
        code, comment, ambiguous = split_comment(line)
        for role, pattern in ROLES.items():
            if re.search(pattern, comment.encode(), re.I):
                record(comments, role, number)
            if re.search(pattern, code.encode(), re.I):
                record(references, role, number)
        if ambiguous or "<<" in code:
            multiline_context = True
        if code.strip() and not multiline_context:
            try:
                ambiguous |= literal_commands(code, number, candidates)
            except ValueError:
                ambiguous = True
        if multiline_context or ambiguous or len(original) != len(line) or "\ufffd" in line or any(mark in code for mark in ("$(", "`")):
            uncertain.append(number)
    return dict(comment_references=summarize(comments), noncomment_references=summarize(references),
                literal_command_candidates=summarize(candidates), uncertain_lines=uncertain[:32],
                uncertain_count=len(uncertain), static_only=True)


def control(stream, pins=MAINTAINERS):
    scripts = {}
    extra, total = 0, 0
    with tarfile.open(fileobj=stream, mode="r|") as archive:
        for index, item in enumerate(archive):
            name = str(PurePosixPath(item.name))
            total += max(256, item.size)
            REQUIRE(index < 256 and 0 <= item.size <= shared.MAX_CONTROL and total <= shared.MAX_CONTROL
                    and not item.isdev() and not name.startswith("/") and ".." not in PurePosixPath(name).parts,
                    "control-bounds")
            if name not in pins:
                if item.isfile() and (item.mode & 0o111 or name in ("config", "triggers", "templates")):
                    extra += 1
                continue
            REQUIRE(item.isfile() and name not in scripts and item.size <= 524288, "maintainer-identity")
            raw = archive.extractfile(item).read()
            digest = hashlib.sha256(raw).hexdigest()
            REQUIRE(digest == pins[name], "maintainer-digest")
            scripts[name] = dict(sha256=digest, bytes=item.size, **shared.details(item), evidence=script_evidence(raw))
    REQUIRE(scripts.keys() == pins.keys(), "missing-maintainer")
    return dict(scripts=scripts, extra_review_items=extra)


def visible(raw):
    fields = {}
    primary = seen = False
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
        key, sep, value = line.partition("=")
        if key == "Exec" and not primary:
            return False
        if primary:
            if not sep or key in fields or key.strip() != key:
                return False
            fields[key] = value
    return seen and fields.get("Exec") == COMMAND and fields.get("Type") == "Application" and bool(fields.get("Name")) \
        and not fields.get("Path") and fields.get("TryExec", PROGRAM) == PROGRAM \
        and all(fields.get(k, "false").lower() == "false" for k in ("Hidden", "NoDisplay", "Terminal", "DBusActivatable")) \
        and not re.search(ROLES["sandbox_disable"], raw, re.I)


def payload(stream, desktop_sha=DESKTOP_SHA):
    selected, parents, protected = {}, {}, {}
    parent_paths = {str(p) for target in TARGETS for p in PurePosixPath(target).parents}
    counts = dict(group_writable_files=0, world_writable_files=0, writable_directories=0, nonroot_directories=0,
                  writable_executables=0, setid_files=0, nonroot_files=0, nonroot_group_files=0, capabilities=0,
                  desktop_entries=0, extra_sandbox_named_entries=0, shell_helpers=0, protected_links=0,
                  outside_product_tree_links=0, other_locations=0)
    total = 0
    with tarfile.open(fileobj=stream, mode="r|") as archive:
        for index, item in enumerate(archive):
            total += max(item.size, 256)
            path = PurePosixPath(item.name)
            REQUIRE(not path.is_absolute() and ".." not in path.parts and len(item.name) <= 4096
                    and not item.isdev() and item.size >= 0 and index < shared.MAX_FILES and total <= shared.MAX_ARCHIVE,
                    "archive-bounds")
            name = "/" if str(path) == "." else "/" + str(path)
            if name in parent_paths:
                REQUIRE(name not in parents, "duplicate-parent")
                parents[name] = dict(shared.details(item), directory=item.isdir())
            if item.isdir():
                counts["writable_directories"] += bool(item.mode & 0o022)
                counts["nonroot_directories"] += item.uid != 0 or item.gid != 0
            for group, prefixes in shared.PROTECTED.items():
                if name.startswith(prefixes) or name + "/" in prefixes:
                    protected[group] = protected.get(group, 0) + 1
            if item.issym() or item.islnk():
                link = os.path.normpath(os.path.join(os.path.dirname(name) if item.issym() else "/", item.linkname))
                counts["protected_links"] += any(link.startswith(paths) for paths in shared.PROTECTED.values())
                counts["outside_product_tree_links"] += name.startswith(ROOT + "/") and not link.startswith(ROOT + "/")
            if item.isfile():
                counts["group_writable_files"] += bool(item.mode & 0o020)
                counts["world_writable_files"] += bool(item.mode & 0o002)
                counts["writable_executables"] += bool(item.mode & 0o111 and item.mode & 0o022)
                counts["setid_files"] += bool(item.mode & 0o6000)
                counts["nonroot_files"] += item.uid != 0
                counts["nonroot_group_files"] += item.gid != 0
                counts["capabilities"] += any(k.endswith(".security.capability") for k in item.pax_headers)
                counts["desktop_entries"] += name.endswith(".desktop")
                counts["shell_helpers"] += name.endswith(".sh") and bool(item.mode & 0o111)
                counts["other_locations"] += not name.startswith((ROOT + "/", "/usr/share/", "/usr/bin/", "/usr/lib/"))
            counts["extra_sandbox_named_entries"] += name != SANDBOX and path.name in {"chrome-sandbox", "chrome_sandbox", "sandbox-helper"}
            if name not in TARGETS:
                continue
            role = TARGETS[name]
            REQUIRE(role not in selected and item.isfile() and 0 < item.size <= 512 * 1024**2
                    and (role != "desktop" or item.size <= 256 * 1024), "entry-identity")
            with archive.extractfile(item) as f:
                head = f.read(256 * 1024)
                digest = hashlib.sha256(head)
                for chunk in iter(lambda: f.read(1024**2), b""):
                    digest.update(chunk)
            row = selected[role] = dict(shared.details(item), sha256=digest.hexdigest(), bytes=item.size)
            if role == "desktop":
                REQUIRE(row["sha256"] == desktop_sha and not item.mode & 0o022 and item.uid == item.gid == 0, "launcher-pin")
                row.update(exact_visible_entry=visible(head), standard_location=True)
            else:
                row.update(elf=shared.elf(head, item.size), executable_by_user=item.mode & 0o111 == 0o111)
    REQUIRE({"desktop", "program"} <= selected.keys(), "entry-missing")
    for target, role in TARGETS.items():
        if role not in selected:
            continue
        found = [parents.get(str(p)) for p in PurePosixPath(target).parents]
        selected[role]["parents_unlisted"] = sum(parent is None for parent in found)
        selected[role]["unsafe_parents"] = sum(parent is not None and (not parent["directory"] or not parent["uid_root"]
                                                or not parent["gid_root"] or parent["group_writable"]
                                                or parent["world_writable"] or parent["special"]) for parent in found)
    return dict(selected=selected, parents=parents, protected_entries=protected, counts=counts)


def manual_findings(control_info, tree):
    # Every report remains held, including those without additional indicators.
    review = {"legacy-package-conflict-requires-separate-migration-review", "unsigned-publisher-object"}
    if control_info["extra_review_items"]:
        review.add("extra-control-files")
    for stage, item in control_info["scripts"].items():
        evidence = item["evidence"]
        if not item["uid_root"] or not item["gid_root"] or item["group_writable"] or item["world_writable"]:
            review.add("maintainer-owner-mode")
        if evidence["uncertain_count"]:
            review.add("maintainer-syntax-uncertainty")
        references = set(evidence["noncomment_references"])
        if references & {"repository", "trust_keys", "package_manager", "downloader"}:
            review.add("maintainer-network-or-package-management-reference")
        if references & {"authorization", "ownership", "chmod", "setid_change", "writable_change", "system_policy"}:
            review.add("maintainer-permission-change-reference")
        if references & {"service", "autostart", "background", "accounts", "account_lookup", "user_scope"}:
            review.add("maintainer-service-or-account-reference")
        if references & {"sandbox_disable", "sandbox_helper", "setid_change"}:
            review.add("maintainer-sandbox-reference")
        if references & {"desktop_edit", "nested_shell", "delegation"}:
            review.add("indirect-execution-or-desktop-edit-reference")
        if stage in {"prerm", "postrm"} and references & {"remove", "recursive_remove", "state_remove", "delegation"}:
            review.add("uninstall-cleanup-reference")
    counts = tree["counts"]
    if tree["protected_entries"] or counts["protected_links"] or counts["outside_product_tree_links"]:
        review.add("system-files-or-external-links")
    if counts["setid_files"] or counts["capabilities"]:
        review.add("special-privileges")
    if any(counts[key] for key in ("writable_directories", "group_writable_files", "world_writable_files",
                                    "writable_executables", "nonroot_directories", "nonroot_files", "nonroot_group_files")):
        review.add("archive-owner-or-mode")
    if counts["extra_sandbox_named_entries"] or "sandbox" not in tree["selected"]:
        review.add("sandbox-helper-location-review")
    for role, row in tree["selected"].items():
        if row["unsafe_parents"] or row["special"] or not row["uid_root"] or not row["gid_root"]:
            review.add(role + "-path-or-owner")
        if row["group_writable"] or row["world_writable"]:
            review.add(role + "-writable")
        if row["parents_unlisted"]:
            review.add(role + "-unlisted-parent-still-needs-runtime-verification")
        if role == "desktop":
            if not row["exact_visible_entry"] or not row["standard_location"]:
                review.add("launcher-review")
        else:
            image = row["elf"]
            if (not row["executable_by_user"] or not image["executable"] or image["executable_stack"]
                    or image["writable_executable_segments"]):
                review.add(role + "-elf-review")
    return sorted(review)


def inspect():
    REQUIRE(sys.platform == "linux" and sys.flags.isolated and os.geteuid() != 0 and Path("/.dockerenv").is_file()
            and set(os.listdir("/sys/class/net")) == {"lo"}, "offline-only")
    selection()
    verify_prior()
    packet = Path("/packet/official.deb")
    shared.verified_bytes(packet, PIN)
    fmt = "\\t".join("${" + k + "}" for k in shared.KEYS)
    metadata = subprocess.check_output(["dpkg-deb", "--show", "--showformat=" + fmt, str(packet)], stdin=subprocess.DEVNULL,
                                       stderr=subprocess.DEVNULL, timeout=20)
    REQUIRE(len(metadata) < 16384 and metadata.decode().split("\t") == [FIELDS[k] for k in shared.KEYS], "control-metadata")
    results = {}
    for kind, parser, option in (("control", control, "--ctrl-tarfile"), ("payload", payload, "--fsys-tarfile")):
        with subprocess.Popen(["timeout", "190s", "dpkg-deb", option, str(packet)], stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as process:
            try:
                results[kind] = parser(process.stdout)
                while process.stdout.read(65536):
                    pass
                REQUIRE(process.wait(timeout=15) == 0, "decompression")
            finally:
                if process.poll() is None:
                    process.kill()
    return dict(app=BRAND, stage="inspected", static_only=True, prior_run=RUN, prior_report_sha256=PRIOR_SHA,
                source_host=HOST, archive_sha256=PIN["sha256"], bytes=PIN["bytes"], fields=FIELDS,
                project_pin_checked=True, publisher_sha256=None, publisher_signature_verified=False,
                manual_review_required=True, conflict_replacement_hold=True, automatic_removal_allowed=False,
                release_hold=True, store_direct_install=False, new_application_count=0, vm_admitted=False,
                installed=False, executed=False, release_approved=False, update_verified=False,
                dependencies_resolved=False, sandbox_verified=False, authorized_for_redistribution=False,
                review_items=manual_findings(results["control"], results["payload"]), **results)


def main():
    if sys.argv[1:] == ["select"]:
        selection()
        verify_prior()
        return
    if len(sys.argv) == 3 and sys.argv[1] == "retrieve":
        retrieve(Path(sys.argv[2]))
    elif sys.argv[1:] == ["inspect"]:
        print(json.dumps(inspect(), ensure_ascii=False, indent=2))
    else:
        raise ValueError("scope")


if __name__ == "__main__":
    try:
        main()
    except Exception:
        # Do not expose errors from untrusted archive bytes or URL redirects.
        print("Tencent Docs static supplement refused", file=sys.stderr)
        raise SystemExit(1) from None
