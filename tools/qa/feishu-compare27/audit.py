"""Compare two pinned Feishu DEBs as data. No extraction or packaged code execution."""
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import posixpath
import re
import stat
import subprocess
import sys
import tarfile

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE),str(HERE.parent / "brands27")]
import kylin_snapshot
import second_review as shared
import sources
import tencentdocs_secondary as lexical

PACKAGE = "bytedance-feishu-stable"
OLD = "kylin-prior-feishu"
NEW = "feishu"
INDEX = "aaae55420f8ffd30058e9891ff58a87d847dadc68bab3cd66cc33ee15000571a"
OEM_BASE = "https://archive2.kylinos.cn/deb/kylin/production/PART-V10-SP1/custom/partner/V10-SP1/"
OEM_OBJECTS = "https://archive2.kylinos.cn/DEB/KYLIN_DEB/"
OLD_INDEX_RUN = 52715577932
OLD_RECEIPT_RUN = 52723957176
OLD_RECEIPT_SOURCE = "86700f61335df568c6bcddc676ec4a475b508825"
INDEX_RELEASE_SHA = "5752cae8ab1400d07601d3e1d2f746150ef5e086ca67296ad0f4242d0d313e5e"
INDEX_KEYRING_SHA = "b3b477c4f2126efb2bc56997206dc52fd44f3a63a25714b5d31d664564c20a46"
INDEX_CLAIMED_SIGNER = "33104E0C61AEB52790AB3010F49EC40DDCE76770"
OLD_RECEIPT_SHA = "acdff5a18cebc66bce4395ae610c968bb5026307283a926d812263a4d6ad3491"
OLD_FIELDS_SHA = "e697ea3a1cd658ae8027a87741a88ff7d65c3fe84fbff09aadad315da40f0e5f"
OLD_PATH = "pool/main/deb/bytedance-feishu-stable/bytedance-feishu-stable_7.72.23-0_amd64.deb"
SELECTOR = "https://www.feishu.cn/api/package_info?platform=10"
OBJECT = "https://lf26-ug-sign.feishucdn.com/ee-appcenter/3f2411ec/Feishu-linux_x64-8.4.23.deb"
HOSTS = frozenset(("lf26-ug-sign.feishucdn.com", "lf9-ug-sign.feishucdn.com",
                   "lf3-ug-sign.feishucdn.com", "lf6-ug-sign.feishucdn.com"))
DESKTOP_SHA = "3709ceb0f70377791deba99c3279dcbde1282ab7f2c0f8567b9442578e8cd0da"
NEW_MAIN_SHA = "39820825af2af2c79f9bae94cb33d4dc3285e590725945def51ca349fdb6e3c5"
PIN_FILE = HERE.parent / "brands27/feishu-pin.json"
PIN = json.loads(PIN_FILE.read_bytes())
ARCHIVES = {
    "old": dict(version="7.72.23-0", bytes=354008304,
                sha256="bb1a115e4fbcd2a6480febfa1662aed938099dc058267630e80ea6178cb92d2a",
                maintainers={
                    "postinst": "567ffeccb3d90c915dffe1e7aafa4d73995bdcf5af69407731598ac48d59cca7",
                    "postrm": "df0f1f7cb8c9aa6089d4a42de738aafaf70202633d7b14cbb2090f2afb4c9643",
                    "prerm": "97ea2bbb743359973571a1a03ba54b0f11e493feddf359b3adc6f5a1584a5283",
                }),
    "new": dict(version="8.4.23-0", bytes=434777920,
                sha256="5212a8706d24c34fdf472850295a8e0d5a2f6843b46274905fbd896474bcbd46",
                maintainers={
                    "postinst": "b6de991cca7260deec1f92b178675d0d8d54af537274adf1ccd2da5f2962901c",
                    "postrm": "93de4285145e76699780fe66e32872f1165ff0ce3290dee1d842157d7d101ebc",
                    "prerm": "003df6558b9f7aa7c93d798b9df64d4b0ed1110d1bfff8545e3d71ca8e3f1260",
                }),
}

ROOT = "/opt/bytedance/feishu"
DESKTOP = "/usr/share/applications/bytedance-feishu.desktop"
ENTRY = "/usr/bin/bytedance-feishu-stable"
WRAPPER = ROOT + "/bytedance-feishu"
MAIN = ROOT + "/feishu"
PLUGIN = ROOT + "/libdeploy_alchemy_plugin.so"
TARGETS = {
    DESKTOP: "desktop", ENTRY: "entry", WRAPPER: "wrapper", MAIN: "main",
    PLUGIN: "deployment_plugin", ROOT + "/video_conference_sdk": "conference_sdk",
    ROOT + "/feishu.sh": "alternative_script",
    ROOT + "/bytedance-feishu-stable": "alternative_wrapper",
    ROOT + "/feishu-bin": "alternative_binary", ROOT + "/chrome-sandbox": "sandbox",
}
PARENTS = {str(p) for target in TARGETS for p in PurePosixPath(target).parents}
MAINTAINERS = {"preinst", "postinst", "prerm", "postrm", "config"}
RELATIONSHIPS = ("Depends", "Pre-Depends", "Conflicts", "Breaks", "Replaces", "Provides",
                 "Recommends", "Suggests", "Enhances")
FIELDS = (*shared.KEYS, "Provides", "Recommends", "Suggests", "Enhances", "Essential", "Multi-Arch",
          "Section", "Priority")
RELATION = re.compile(r"([a-z0-9][a-z0-9+.-]*(?::[a-z0-9-]+)?)"
                      r"(?:\s*\((<<|<=|=|>=|>>)\s*([a-zA-Z0-9:~+.-]+)\))?")
SIGNALS = {
    **shared.SIGNALS,
    "product_reference": rb"bytedance-feishu|/opt/bytedance/feishu|\bfeishu\b",
    "multi_user_scope": rb"\b(?:getent|who|w|users|logname|loginctl|id|getpwnam)\b|/etc/passwd|/home(?:/|\b)|SUDO_(?:USER|UID)|\b(?:su|runuser)\b",
    "home": rb"\bHOME\b|/home(?:/|\b)|/root/|[~]/|XDG_(?:CONFIG|DATA|CACHE|STATE)_HOME|\.config/|\.local/",
    "process_stop": rb"\b(?:kill|pkill|killall|fuser|xkill)\b",
    "process_discovery": rb"\b(?:ps|pgrep|pidof|lsof)\b|/proc/",
    "temporary_files": rb"\b(?:mktemp|tempfile)\b|/tmp(?:/|\b)|/var/tmp(?:/|\b)|TMPDIR",
    "temporary_execution": rb"(?:ba)?sh\s+[^\n]*?(?:/tmp/|TMPDIR|\$\{?(?:tmp|temp))|(?:exec|source|chmod)[^\n]*(?:/tmp/|TMPDIR|\$\{?(?:tmp|temp))",
    "network_reference": rb"\b(?:curl|wget|aria2c|netcat|nc|ftp|sftp|scp|ssh|rsync|pip|npm)\b|https?://|socket|openssl\s+s_client",
    "privilege_context": rb"\b(?:sudo|pkexec|polkit|setcap|setuid|setgid|su|runuser|chown|chgrp|chmod|EUID|UID)\b|\bid\s+-u\b",
    "substitution_or_delegation": rb"\$\(|`|\beval\b|\bsource\b|\bexec\b|\.sh\b|/usr/libexec/",
    "file_change": rb"\b(?:cp|mv|ln|install|mkdir|tee|sed|truncate|touch)\b",
    "plugin": rb"libdeploy_alchemy_plugin[.]so|alchemy|--type=deploy|--type=uninstall|plugin",
    "distribution": rb"os-release|lsb_release|DISTRIB_|\b(?:ubuntu|debian|kylin|uos)\b",
}
CONDITIONS = {
    "branch_or_test": rb"(?:^|[;|&]\s*)\s*(?:if|elif|else|fi|test|\[\[?|case|esac)\b|\[\[?|&&|\|\|",
    "loop": rb"(?:^|[;|&]\s*)\s*(?:for|while|until|do|done|select)\b",
    "case_arm": rb"^\s*(?:[a-zA-Z0-9_*-]+\s*\|\s*)*[a-zA-Z0-9_*-]+\)\s*(?:$|[^)])",
    "dpkg_argument": rb"\$\{?[12]\}?|DPKG_MAINTSCRIPT_",
    "install_configure": rb"\b(?:install|configure|abort-install)\b",
    "upgrade": rb"\b(?:upgrade|abort-upgrade|failed-upgrade)\b",
    "remove_purge": rb"\b(?:remove|purge|disappear|abort-remove|deconfigure)\b",
    "path_or_existence_test": rb"(?:\btest\b|\[\[?)[^\n]*\s-(?:[defhLrswx]|nt|ot)\b",
    "user_or_account_context": SIGNALS["multi_user_scope"],
    "distribution_context": SIGNALS["distribution"],
}

check = shared.require


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()


def sha(data):
    return hashlib.sha256(data).hexdigest()


def lock():
    old = ARCHIVES["old"]
    check(sources.OEM_REFERENCES[OLD] == (PACKAGE, old["version"], old["bytes"], OLD_PATH, old["sha256"])
          and sources.OEM_INDEX == INDEX and sources.REVIEWED[OLD] == old["sha256"]
          and sources.OEM_BASE == OEM_BASE and sources.OEM_OBJECTS == OEM_OBJECTS
          and kylin_snapshot.SOURCE["partner.gz"] == (
              OEM_BASE + "dists/default/all/binary-amd64/Packages.gz", 1512486, INDEX)
          and kylin_snapshot.SOURCE["partner.release"] == (
              OEM_BASE + "dists/default/InRelease", 9331, INDEX_RELEASE_SHA)
          and kylin_snapshot.RING_DIGEST == INDEX_KEYRING_SHA
          and kylin_snapshot.CLAIMED_SIGNER == INDEX_CLAIMED_SIGNER
          and sources.STATIC[OLD] == (
              OEM_BASE + OLD_PATH, OEM_OBJECTS + OLD_PATH, old["bytes"], None),
          "old-pin")
    new = ARCHIVES["new"]
    check(PIN["package"] == PACKAGE and all(PIN[k] == new[k] for k in ("version", "bytes", "sha256"))
          and {k: v["sha256"] for k, v in PIN["maintainers"].items()} == new["maintainers"]
          and PIN["desktop"] == "bytedance-feishu.desktop" and PIN["desktop_sha256"] == DESKTOP_SHA
          and PIN["command"] == ENTRY + " %U" and PIN["host"] in HOSTS
          and PIN["publisher_digest_checked"] is False
          and sources.STATIC[NEW] == (SELECTOR, OBJECT, new["bytes"], None)
          and sources.REVIEWED[NEW] == new["sha256"] and sources.FEISHU_HOSTS == HOSTS, "new-pin")


def check_source(label, report):
    pin = ARCHIVES[label]
    check(report["download_verified"] is report["project_pin_checked"] is True
          and report["publisher_digest_checked"] is report["primary_signature_verified"] is False
          and report["publisher_sha256"] is None and all(report[k] == pin[k] for k in ("bytes", "sha256")),
          "download")
    if label == "old":
        check(report["host"] == "archive2.kylinos.cn" and report["source_index_sha256"] == INDEX
              and report["verification_run"] == OLD_INDEX_RUN and report["independently_trusted"] is False
              and report["source_kind"] == "other-distribution-reference"
              and report["store_direct_install"] is report["authorized_for_redistribution"] is False,
              "index")
    else:
        check(report["host"] in HOSTS, "selector-host")


def retrieve():
    check(sys.platform == "linux" and sys.flags.isolated and sys.dont_write_bytecode
          and os.getuid() == os.geteuid() != 0
          and os.environ.get("GITHUB_REPOSITORY") == "bzm2008/ming-os"
          and os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted"
          and os.environ.get("GITHUB_REF") == "refs/heads/codex/ming-os-27-release"
          and os.environ.get("RUNNER_TEMP") == "/home/runner/work/_temp"
          and not os.environ.get("GH_TOKEN") and not os.environ.get("GITHUB_TOKEN"), "runner")
    request = HERE / "request"
    check(request.is_file() and request.resolve() == request and 0 < request.stat().st_size <= 64
          and re.fullmatch(rb"feishu 7[.]72[.]23-8[.]4[.]23 [0-9]{2}\n?", request.read_bytes()), "request")
    lock()
    root = Path(os.environ["RUNNER_TEMP"]) / "packet"
    check(root.resolve(strict=True) == root and root.is_dir() and not list(root.iterdir())
          and root.stat().st_uid == os.getuid() and stat.S_IMODE(root.stat().st_mode) == 0o700, "scratch")
    provenance = {}
    for label, app, filename in (("old", OLD, "official.deb"), ("new", NEW, "current.deb")):
        packet = root / filename
        report = {}
        # Shared resolver handles the exact OEM object and the official beta
        # selector. Temporary grants remain in memory; no generic CDN fallback.
        sources.acquire(app, packet, report)
        check_source(label, report)
        shared.verified_bytes(packet, ARCHIVES[label])
        provenance[label] = {"host": report["host"]}
    with (root / "provenance.json").open("xb") as stream:
        stream.write(canonical(provenance))


def line_evidence(raw):
    # Existing lexical pass supplies candidate commands and uncertainty.
    # Additional Feishu-specific search categories never export literal lines.
    report = lexical.script_evidence(raw)
    references, conditions = {}, {}
    for number, line in enumerate(raw.decode("utf-8", "replace").splitlines(), 1):
        code, _, _ = lexical.split_comment(line[:8192])
        code = code.encode()
        if not code.strip():
            continue
        for label, expression in SIGNALS.items():
            if re.search(expression, code, re.I):
                references.setdefault(label, []).append(number)
        matches = {label for label, expression in CONDITIONS.items() if re.search(expression, code, re.I)}
        # Lifecycle words in an ordinary command do not establish an upgrade
        # condition. Only label them when lexical control-flow/test markers
        # occur on the same line. No branch is interpreted or executed.
        if not matches & {"branch_or_test", "loop", "case_arm", "dpkg_argument"}:
            matches -= {"install_configure", "upgrade", "remove_purge", "user_or_account_context",
                        "distribution_context", "path_or_existence_test"}
        for label in matches:
            conditions.setdefault(label, []).append(number)
    def summarize(mapping):
        return {name: dict(count=len(lines), lines=lines[:128]) for name, lines in sorted(mapping.items())}
    report.update(feishu_references=summarize(references), condition_markers=summarize(conditions),
                  conditions_are_lexical_only=True, line_count=len(raw.splitlines()),
                  long_line_count=sum(len(line) > 8192 for line in raw.splitlines()))
    return report


def meta(item):
    flags = dict(shared.details(item), gid=item.gid, uid=item.uid)
    kind = ("regular" if item.isfile() else "directory" if item.isdir() else
            "symlink" if item.issym() else "hardlink" if item.islnk() else "other")
    return dict(flags, kind=kind, bytes=item.size,
                capabilities=any("security.capability" in key for key in item.pax_headers))


def hash_member(archive, item, limit, head_limit=512 * 1024):
    check(item.isfile() and 0 <= item.size <= limit, "member")
    with archive.extractfile(item) as stream:
        head = stream.read(min(head_limit, item.size))
        digest = hashlib.sha256(head)
        count = len(head)
        for block in iter(lambda: stream.read(1024**2), b""):
            count += len(block)
            digest.update(block)
    check(count == item.size, "short-member")
    return dict(meta(item), sha256=digest.hexdigest()), head


def entries(stream, kind):
    names = set()
    total = 0
    control = kind == "control"
    with tarfile.open(fileobj=stream, mode="r|") as archive:
        for index, item in enumerate(archive):
            path = PurePosixPath(item.name)
            total += max(item.size, 256)
            check(not path.is_absolute() and ".." not in path.parts and len(item.name) <= 4096
                  and item.type in (tarfile.REGTYPE, tarfile.AREGTYPE, tarfile.DIRTYPE, tarfile.SYMTYPE, tarfile.LNKTYPE)
                  and 0 <= item.size and total <= (shared.MAX_CONTROL if control else shared.MAX_ARCHIVE)
                  and index < (256 if control else shared.MAX_FILES), "tar-bounds")
            name = "/" if str(path) == "." else "/" + str(path)
            check(name not in names, "duplicate-member")
            names.add(name)
            yield archive, item, name


def control(stream, pins, branch_parser=None):
    records, extras = {}, []
    control_record = None
    for archive, item, name in entries(stream, "control"):
        if name == "/":
            check(item.isdir(), "control-root")
            continue
        label = name[1:]
        if label == "control":
            control_record, _ = hash_member(archive, item, 512 * 1024)
        elif label in MAINTAINERS:
            record, raw = hash_member(archive, item, 512 * 1024)
            check(label == "config" or record["sha256"] == pins.get(label), "maintainer-pin")
            records[label] = dict(record, evidence=line_evidence(raw))
            if branch_parser is not None and label in pins:
                records[label]["branch_context"] = branch_parser(raw)
        else:
            record = meta(item)
            if item.isfile():
                record, _ = hash_member(archive, item, shared.MAX_CONTROL)
            if item.issym() or item.islnk():
                record["link"] = link_info(item, name)
            extras.append(dict(record, name_sha256=sha(name.encode("utf-8", "surrogateescape")),
                               known_kind=label if label in {"md5sums", "conffiles", "triggers", "templates"} else "other"))
    check(control_record is not None and set(records) - {"config"} == set(pins), "control-missing")
    return dict(control_file=control_record, scripts=records, other_members=extras)


def relationships(value):
    result = []
    for group in value.split(",") if value else []:
        alternatives = []
        for part in group.split("|"):
            match = RELATION.fullmatch(part.strip())
            if not match:
                return None
            name, operator, version = match.groups()
            if len(name) > 128 or len(version or "") > 128:
                return None
            alternatives.append(dict(package=name, operator=operator, version=version))
        result.append(alternatives)
    return result


def field_metadata(values):
    # Preserve selected field identities and structured dependency atoms. Do
    # not emit the vendor's raw field strings, package description or control.
    result = {}
    for name, value in values.items():
        encoded = value.encode("utf-8")
        record = dict(present=bool(value), bytes=len(encoded), sha256=sha(encoded))
        if name in RELATIONSHIPS:
            parsed = relationships(value)
            record["parsed"] = parsed is not None
            if parsed is not None:
                record["groups"] = parsed
        elif name == "Installed-Size" and re.fullmatch(r"[0-9]{1,12}", value):
            record["kib"] = int(value)
        result[name] = record
    return result


def control_fields(label, path):
    fmt = "\t".join("${" + key + "}" for key in FIELDS)
    raw = subprocess.check_output(["dpkg-deb", "--showformat=" + fmt, "--show", str(path)],
                                  stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=25)
    check(len(raw) < 32768, "control-fields-length")
    values = raw.decode().split("\t")
    check(len(values) == len(FIELDS) and values[:3] == [PACKAGE, ARCHIVES[label]["version"], "amd64"],
          "package-identity")
    fields = dict(zip(FIELDS, values))
    if label == "old":
        check(sha(canonical({key: fields[key] for key in shared.KEYS})) == OLD_FIELDS_SHA,
              "prior-control-fields")
    return field_metadata(fields)


COUNTERS = (
    "members", "directories", "regular", "symlinks", "hardlinks", "nonroot_owner", "nonroot_group",
    "group_writable_files", "world_writable_files", "group_writable_directories", "world_writable_directories",
    "group_writable_executables", "world_writable_executables", "root_group_writable_files",
    "other_group_writable_files", "root_group_writable_directories", "other_group_writable_directories",
    "nonroot_owner_writable_files", "nonroot_owner_writable_directories", "setid", "capabilities", "desktop_entries",
    "plugin_named_entries", "protected_entries", "links_outside_product", "links_to_protected",
)


def under(path, prefix):
    return path == prefix.rstrip("/") or path.startswith(prefix.rstrip("/") + "/")


def protected(path):
    return any(path == prefix.rstrip("/") or path.startswith(prefix)
               for prefixes in shared.PROTECTED.values() for prefix in prefixes)


def link_info(item, name):
    target = item.linkname
    check(0 < len(target) <= 4096, "link-length")
    resolved = posixpath.normpath(posixpath.join(posixpath.dirname(name) if item.issym() else "/", target))
    # Lexical normalization only. No symlink in the archive is ever followed.
    resolved = "/" + resolved.lstrip("/")
    return dict(target_sha256=sha(target.encode("utf-8", "surrogateescape")),
                lexical_target_sha256=sha(resolved.encode("utf-8", "surrogateescape")),
                absolute_target=target.startswith("/"), dotdot_target=".." in PurePosixPath(target).parts,
                fixed_target=TARGETS.get(resolved), within_product=under(resolved, ROOT),
                protected_target=protected(resolved))


def tally(count, item, name, row, link):
    count["members"] += 1
    for key, flag in (
        ("directories", item.isdir()), ("regular", item.isfile()), ("symlinks", item.issym()),
        ("hardlinks", item.islnk()), ("nonroot_owner", item.uid != 0), ("nonroot_group", item.gid != 0),
        # The permission bits of a symlink are not target file permissions.
        ("group_writable_files", item.isfile() and row["group_writable"]),
        ("world_writable_files", item.isfile() and row["world_writable"]),
        ("group_writable_directories", item.isdir() and row["group_writable"]),
        ("world_writable_directories", item.isdir() and row["world_writable"]),
        ("group_writable_executables", item.isfile() and item.mode & 0o111 and row["group_writable"]),
        ("world_writable_executables", item.isfile() and item.mode & 0o111 and row["world_writable"]),
        ("root_group_writable_files", item.isfile() and item.gid == 0 and row["group_writable"]),
        ("other_group_writable_files", item.isfile() and item.gid != 0 and row["group_writable"]),
        ("root_group_writable_directories", item.isdir() and item.gid == 0 and row["group_writable"]),
        ("other_group_writable_directories", item.isdir() and item.gid != 0 and row["group_writable"]),
        ("nonroot_owner_writable_files", item.isfile() and item.uid != 0 and item.mode & 0o200),
        ("nonroot_owner_writable_directories", item.isdir() and item.uid != 0 and item.mode & 0o200),
        ("setid", (item.isfile() or item.isdir()) and row["special"]),
        ("capabilities", row["capabilities"]), ("desktop_entries", name.endswith(".desktop")),
        ("plugin_named_entries", "plugin" in PurePosixPath(name).name.lower()),
        ("protected_entries", protected(name)),
        ("links_outside_product", link is not None and under(name, ROOT) and not link["within_product"]),
        ("links_to_protected", link is not None and link["protected_target"]),
    ):
        count[key] += int(bool(flag))


def payload(stream):
    counts = {"all": dict.fromkeys(COUNTERS, 0), "product_tree": dict.fromkeys(COUNTERS, 0)}
    selected, parents, links = {}, {}, []
    inventory = hashlib.sha256()
    expanded = 0
    for archive, item, name in entries(stream, "payload"):
        row = meta(item)
        link = link_info(item, name) if item.issym() or item.islnk() else None
        path_sha = sha(name.encode("utf-8", "surrogateescape"))
        inventory.update(canonical(dict(path_sha256=path_sha, metadata=row, link=link)) + b"\n")
        expanded += max(item.size, 256)
        tally(counts["all"], item, name, row, link)
        if under(name, ROOT):
            tally(counts["product_tree"], item, name, row, link)
        if name in PARENTS:
            parents[name] = row
        if link:
            check(len(links) < 4096, "link-inventory-bound")
            links.append(dict(row, name_sha256=path_sha, fixed_path=TARGETS.get(name), **link))
        if name not in TARGETS:
            continue
        role = TARGETS[name]
        if item.isfile():
            record, head = hash_member(archive, item, 512 * 1024**2)
            record["format"] = ("elf" if head.startswith(b"\x7fELF") else "script" if head.startswith(b"#!")
                                else "other")
            if role == "desktop":
                check(item.size <= 256 * 1024, "desktop-size")
                record["expected_entry"] = shared.visible(head, dict(command=ENTRY + " %U", program=ENTRY))
            elif record["format"] == "elf":
                record["elf"] = shared.elf(head, item.size)
                record["elf"]["type_code"] = int.from_bytes(head[16:18], "little") if len(head) >= 18 else None
            elif record["format"] == "script":
                record["complete_script_examined"] = len(head) == item.size
                record["evidence"] = line_evidence(head)
            selected[role] = record
        else:
            selected[role] = dict(row, link=link)
    for name, role in TARGETS.items():
        if role in selected:
            selected[role]["parents_unlisted"] = sum(str(p) not in parents for p in PurePosixPath(name).parents)
            selected[role]["parent_mode_indicators"] = [
                str(p) for p in PurePosixPath(name).parents if str(p) in parents
                and (parents[str(p)]["kind"] != "directory" or not parents[str(p)]["uid_root"]
                     or not parents[str(p)]["gid_root"] or parents[str(p)]["group_writable"]
                     or parents[str(p)]["world_writable"] or parents[str(p)]["special"])
            ]
    return dict(counts=counts, selected=selected, parent_metadata=parents, links=links,
                fixed_targets_missing=sorted(set(TARGETS.values()) - set(selected)),
                ordered_archive_metadata_sha256=inventory.hexdigest(), expanded_estimate=expanded)


def inspect(label, path):
    import branches
    pin = ARCHIVES[label]
    shared.verified_bytes(path, pin)
    result = dict(package=PACKAGE, architecture="amd64", version=pin["version"],
                  bytes=pin["bytes"], sha256=pin["sha256"], fields=control_fields(label, path))
    for kind, parser, flag in (("control", lambda s: control(s, pin["maintainers"], branches.parse), "--ctrl-tarfile"),
                               ("payload", payload, "--fsys-tarfile")):
        with subprocess.Popen(["timeout", "-k", "5s", "180s", "dpkg-deb", flag, str(path)],
                              stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as proc:
            try:
                result[kind] = parser(proc.stdout)
                remaining = 0
                for chunk in iter(lambda: proc.stdout.read(65536), b""):
                    remaining += len(chunk)
                    check(remaining <= 2 * 1024**2, "trailing-tar-data")
                check(proc.wait(timeout=10) == 0, "decompression")
            finally:
                if proc.poll() is None:
                    proc.kill()
    selected = result["payload"]["selected"]
    check(selected.get("desktop", {}).get("sha256") == DESKTOP_SHA
          and "main" in selected,
          "fixed-launch-identities")
    if label == "old":
        check(selected["main"]["bytes"] == 1797120 and selected["main"]["mode"] == "0o755"
              and selected["main"]["uid_root"] and selected["main"]["gid_root"], "prior-main")
    else:
        check(selected["main"]["sha256"] == NEW_MAIN_SHA
              and selected.get("wrapper", {}).get("bytes") == 1712
              and (selected.get("entry", {}).get("link") or {}).get("fixed_target") == "wrapper", "beta-launch-identities")
    return result


def differences(old, new):
    def changed(left, right):
        return sorted(key for key in left.keys() | right.keys() if left.get(key) != right.get(key))
    old_tree, new_tree = old["payload"], new["payload"]
    return dict(fields_changed=changed(old["fields"], new["fields"]),
                scripts_changed=changed(old["control"]["scripts"], new["control"]["scripts"]),
                selected_targets_changed=changed(old_tree["selected"], new_tree["selected"]),
                links_changed=old_tree["links"] != new_tree["links"],
                metadata_inventory_changed=old_tree["ordered_archive_metadata_sha256"] != new_tree["ordered_archive_metadata_sha256"],
                count_delta={scope: {key: new_tree["counts"][scope][key] - old_tree["counts"][scope][key]
                                     for key in COUNTERS} for scope in ("all", "product_tree")})


def offline():
    check(sys.platform == "linux" and sys.flags.isolated and sys.dont_write_bytecode
          and os.getuid() == os.geteuid() != 0 and Path("/.dockerenv").is_file()
          and set(os.listdir("/sys/class/net")) == {"lo"}
          and os.statvfs("/packet").f_flag & os.ST_RDONLY, "offline")
    lock()
    packet = Path("/packet")
    provenance = packet / "provenance.json"
    check(provenance.is_file() and provenance.resolve() == provenance and 0 < provenance.stat().st_size < 512,
          "provenance")
    hosts = json.loads(provenance.read_bytes())
    check(set(hosts) == {"old", "new"} and all(set(row) == {"host"} for row in hosts.values())
          and hosts["old"]["host"] == "archive2.kylinos.cn" and hosts["new"]["host"] in HOSTS,
          "provenance")
    import branches
    branches.check_parser()
    records = {label: inspect(label, packet / filename)
               for label, filename in (("old", "official.deb"), ("new", "current.deb"))}
    report = dict(schema="ming.feishu.archive-comparison.v1", static_only=True, archive_inspection_only=True,
                  records=records, difference=differences(records["old"], records["new"]),
                  pair_sha256=sha(canonical(records)), origins=hosts, old_index_sha256=INDEX,
                  old_index_verification_run=OLD_INDEX_RUN, old_index_independently_trusted=False,
                  old_index_signature_previously_consistent_with_packaged_key=True, old_index_signature_rechecked=False,
                  old_index_inrelease_sha256=INDEX_RELEASE_SHA, old_index_packaged_keyring_sha256=INDEX_KEYRING_SHA,
                  old_index_claimed_signer=INDEX_CLAIMED_SIGNER,
                  old_receipt_run=OLD_RECEIPT_RUN, old_receipt_sha256=OLD_RECEIPT_SHA,
                  old_receipt_source_commit=OLD_RECEIPT_SOURCE,
                  old_reference_path=OLD_PATH, old_index_url=OEM_BASE + "dists/default/all/binary-amd64/Packages.gz",
                  old_reference_url=OEM_OBJECTS + OLD_PATH, new_selector=SELECTOR,
                  new_fixed_object_path="/ee-appcenter/3f2411ec/Feishu-linux_x64-8.4.23.deb", new_beta=True,
                  project_pins_verified=True, publisher_digest_checked=False, primary_signature_verified=False,
                  lexical_indicators_only=True, no_vendor_source_exported=True,
                  installed=False, launched=False, executed=False, store_direct_install=False,
                  store_upgrade_verified=False, update_verified=False, release_hold=True, vm_admitted=False,
                  release_approved=False, authorized_for_redistribution=False, license_review_performed=False,
                  new_application_count=0)
    print(json.dumps(report, sort_keys=True))


if __name__ == "__main__":
    try:
        if sys.argv[1:] == ["retrieve"]:
            retrieve()
        elif sys.argv[1:] == ["inspect"]:
            offline()
        else:
            raise ValueError("operation")
    except Exception:
        # No exception from untrusted archive data or temporary grant is exported.
        print("Feishu static comparison refused", file=sys.stderr)
        raise SystemExit(1) from None
