"""ONLYOFFICE two-archive preflight. No installer, application or VM execution."""
import hashlib
import json
import os
from pathlib import Path
import re
import sys


HERE = Path(__file__).resolve().parent
RUN = 52556982240
COMMIT = "77b4b11667be0e86222e4033545edb45ef96c6d2"
RECEIPT = "55aba6e0cdd0092dd141bd2aee2aba1ab76372f1f3e0f49c1ecca8cfaa2449ef"
PACKAGE = "onlyoffice-desktopeditors"
DESKTOP = PACKAGE + ".desktop"
WRAPPER = "usr/bin/" + PACKAGE
LICENSE = "3a9b4b6ab698d668dcedcda1c2da598f4ca9789a0d8b4aefb90e00e2cb425040"
KEY = "35470c0db19bed875fff786a2d65a62cdb056459a2b3e12fd846be96178388e4"
SIGNER = "E09CA29F6E178040EF22B4098320CA65CB2DE8E5"
PINS = {
    "previous": ("9.4.0-129", 424077619, 364644136,
                 "4271434e81be42b1559fd989d24bf6d413482f278dc6a5e328202a4fc1a18649",
                 "34da3f49ddd4ce4133e5ea3c1de653b4c68250258385f9979473bb5a268271b8"),
    "current": ("10.0.0-169", 636653419, 279357060,
                "2190edb4022a2ac2f6eee0f78815520f0e4ece1e8a1097c645a6f9b225c8b59c",
                "6fb54d70be6dfd982628931ace5c671fee134f4f7eba399248e5740823e01397"),
}
SCRIPTS = {
    WRAPPER: "f30f8c5000d4b6c86a5b8b0b648771c524cc546d968872b94b305a07a7f945f5",
    "postrm": "b9b063db2bd29d36c37a55db9e26c206df8421aca00a9025be6810bc4732ca26",
    "triggers": "0f1eda96d7595190cc2d40a06fafff8def651d19ceb635292ae6104de50de218",
}
MAIN = "opt/onlyoffice/desktopeditors/DesktopEditors"
FILES = {"usr/share/applications/" + DESKTOP: "desktop", WRAPPER: "wrapper",
         MAIN: "editor", "opt/onlyoffice/desktopeditors/editors_helper": "helper",
         "opt/onlyoffice/desktopeditors/libcef.so": "cef"}
SIGNALS = {
    "sandbox_flag": rb"--(?:no-sandbox|disable-(?:setuid|gpu|seccomp-filter|namespace)-sandbox)",
    "source_change": rb"sources\.list|/etc/apt|apt-key|keyrings",
    "network": rb"\b(?:curl|wget|apt|apt-get|npm|pip)\b|https?://",
    "root_policy": rb"\b(?:pkexec|sudo|chmod|chown|setcap|usermod|groupadd)\b",
    "startup": rb"autostart|systemctl|/etc/init|cron|profile\.d",
    "remove": rb"\b(?:rm|unlink|rmdir|shred)\b",
    "home": rb"\$\{?HOME|/home/|~/|XDG_CONFIG_HOME",
    "delegation": rb"\b(?:eval|source|exec|bash|sh)\b",
    "registration": rb"xdg-|desktop-database|mime-database",
    "mime_default": rb"xdg-mime\s+default|mimeapps\.list",
    "editor_reference": rb"DesktopEditors\b",
    "argument_forwarding": rb"\$[\*@]",
    "license_or_auth": rb"license|eula|registration|sign.in|activation",
}


def require(value, reason):
    if not value:
        raise ValueError(reason)


def read_json(path):
    require(path.is_file() and not path.is_symlink() and path.stat().st_size <= 256 * 1024, "input")
    return json.loads(path.read_bytes())


def check_request(value):
    require(type(value) is dict and set(value) == {"mode", "app", "static_run", "attempt"}
            and value["app"] == "onlyoffice" and value["mode"] == "launch-audit"
            and type(value["static_run"]) is int and value["static_run"] == RUN
            and type(value["attempt"]) is int and 1 <= value["attempt"] <= 99, "request")


def identity(row, label, source, apt):
    version, asset_id, size, sha, desktop = PINS[label]
    tag = "v" + version.split("-")[0]
    require((row["label"], row["version"], row["size"], row["sha256"]) == (label, version, size, sha)
            and row["download_verified"] is True and row["metadata_read"] is True
            and "inspection_failure" not in row, "object")
    require(apt == dict(package=PACKAGE, version=version, size=size, sha256=sha, architecture="amd64")
            and (source["tag"], source["asset_id"], source["size"], source["sha256"]) ==
            (tag, asset_id, size, sha) and source["publisher_release_digest_verified"] is True
            and source["independent_signature_verified"] is False, "crosscheck")
    fields = row["control_fields"]
    require((fields["Package"], fields["Version"], fields["Architecture"]) ==
            (PACKAGE, version, "amd64"), "identity")
    data = row["inspection"]
    require(data["primary_entry_passed"] is True and not data["primary_entry_failures"]
            and data["primary_desktop_ids"] == [DESKTOP] and data["static_features_require_review"] is False
            and not data["sensitive_paths"] and all(data[k] == 0 for k in (
                "nonroot_regular_files", "nonroot_executables", "special_mode_files",
                "nonroot_writable_root_executables")), "archive")
    entry, = data["launchers"]
    target = entry["target"]
    require(entry["entry"] == DESKTOP and entry["type"] == "Application" and entry["regular"] is True
            and entry["sha256"] == desktop and entry["root_owned"] is True
            and all(entry[k] is False for k in ("hidden", "no_display", "writable_by_nonroot",
                                                 "sandbox_disable_in_exec"))
            and target == dict(resolved_path="/" + WRAPPER, root_owned=True, mode="0o755",
                               bytes=8852, script_features=["desktop_registration"],
                               script_sha256=SCRIPTS[WRAPPER]), "launcher")
    scripts = data["maintainer_scripts"]
    require(set(scripts) == {"postrm", "triggers"}
            and all(scripts[k]["sha256"] == SCRIPTS[k] and scripts[k]["features"] == []
                    for k in scripts), "control")
    lic = source["source_license"]
    require(lic["sha256"] == LICENSE and lic["declared"] == "AGPL-3.0"
            and lic["url"] == f"https://raw.githubusercontent.com/ONLYOFFICE/DesktopEditors/{tag}/LICENSE"
            and lic["complete_binary_licensing_verified"] is False
            and any(f["path"] == "opt/onlyoffice/desktopeditors/LICENSE.txt" and f["sha256"] == LICENSE
                    for f in data["license_evidence"]["file_hashes"]), "license")


def reviewed(receipt, commit):
    require(receipt["schema"] == "ming.daily-pins.static.v1" and receipt["app"] == "onlyoffice"
            and re.fullmatch("[0-9a-f]{40}", commit) and receipt["source_commit"] == commit
            and receipt["stage"] == "inspected" and receipt["pair_static_verified"] is True
            and receipt["static_only"] is True and "failure" not in receipt
            and all(receipt[k] is False for k in ("installed", "launched", "upgrade_tested", "release_approved"))
            and receipt["new_application_count"] == 0
            and receipt["license"]["interactive_terms_acceptance_performed"] is False
            and receipt["license"]["redistribution_allowed_by_review"] is False, "receipt")
    apt = receipt["apt"]
    require(apt["signature_verified"] is True and apt["actual_primary_fingerprint"] == SIGNER
            and apt["publisher_key_file_sha256"] == KEY
            and apt["published_fingerprint_independently_documented"] is False
            and apt["signatures"] == [dict(signature_fingerprint=SIGNER, primary_fingerprint=SIGNER,
                                            hash_algorithm="8")], "signer")
    require(len(receipt["versions"]) == len(receipt["github"]) == len(apt["packages"]) == 2, "pair")
    for i, label in enumerate(("current", "previous")):
        identity(receipt["versions"][i], label, receipt["github"][i], apt["packages"][i])


def reference(folder):
    # The parent matrix failed for other apps. Require the exact successful
    # ONLYOFFICE job and receipt, never use the parent conclusion as its proxy.
    run = read_json(folder / "run.json")
    require(run["id"] == RUN and run["head_sha"] == COMMIT and run["event"] == "push"
            and run["head_branch"] == "codex/ming-os-27-release"
            and run["repository"]["full_name"] == "bzm2008/ming-os"
            and run["path"] == ".github/workflows/ming-27-daily-pins.yml", "run")
    job, = [j for j in read_json(folder / "jobs.json")["jobs"] if j["name"] == "review (onlyoffice)"]
    require(job["conclusion"] == "success" and job["run_id"] == RUN and job["head_sha"] == COMMIT, "job")
    file = folder / "ming27-daily-pins-onlyoffice/report.json"
    receipt = read_json(file)
    require(hashlib.sha256(file.read_bytes()).hexdigest() == RECEIPT, "receipt-digest")
    reviewed(receipt, COMMIT)


def script_info(data):
    # Classification only, not a shell parser or proof of absent behavior.
    return {name: bool(re.search(pattern, data, re.I)) for name, pattern in SIGNALS.items()}


def command_info(fields):
    value = fields["Exec"]
    exact = re.fullmatch(r"(?:/usr/bin/)?onlyoffice-desktopeditors(?: %[uUfF])?", value)
    approved = (bool(exact) and fields.get("DBusActivatable", "false").lower() == "false"
                and fields.get("TryExec", PACKAGE) in (PACKAGE, "/" + WRAPPER))
    return dict(reviewed_shape=approved, command=value if approved else None,
                command_sha256=hashlib.sha256(value.encode()).hexdigest())


class OfficeFiles:
    """Second, streaming pass over only the exact already-reviewed pair."""
    def __init__(self, label, api):
        self.label, self.api = label, api
        self.files = {}
        self.nodes = {}
        self.reading = "archive"

    def scan(self, tar, kind):
        api = self.api
        total = 0
        for index, member in enumerate(tar):
            path = api.member_path(member.name)
            total += member.size
            require(index < 20000 and 0 <= member.size and total <= 2 * 1024**3, "archive-limit")
            key = path if kind == "control" and path in ("postrm", "triggers") else (
                FILES.get(path) if kind == "data" else None)
            if kind == "data":
                self.nodes[path] = (member.isdir() and member.uid == member.gid == 0
                                    and not member.mode & 0o022)
            if key is None:
                continue
            self.reading = key
            require(key not in self.files and member.isfile() and member.uid == member.gid == 0
                    and not member.mode & 0o6022 and member.size > 0, "file-identity")
            evidence = dict(bytes=member.size, mode=oct(member.mode & 0o7777))
            if key in ("desktop", "postrm", "triggers", "wrapper"):
                data = api.read_member(tar, member, 128 * 1024, "file-size")
                expected = PINS[self.label][4] if key == "desktop" else SCRIPTS[path]
                require(hashlib.sha256(data).hexdigest() == expected, "file-digest")
                evidence["sha256"] = expected
                if key == "desktop":
                    evidence.update(command_info(api.desktop_fields(data)))
                else:
                    evidence["signals"] = script_info(data)
            else:
                digest = hashlib.sha256()
                with tar.extractfile(member) as stream:
                    header = stream.read(64)
                    require(header[:6] == b"\x7fELF\x02\x01" and header[18:20] == b"\x3e\x00"
                            and len(header) == 64 and (key == "cef" or member.mode & 0o111),
                            "binary-identity")
                    digest.update(header)
                    for block in iter(lambda: stream.read(1024**2), b""):
                        digest.update(block)
                evidence.update(elf_amd64=True, sha256=digest.hexdigest())
            self.files[key] = evidence
            self.reading = "archive"

    def result(self):
        require({"desktop", "wrapper", "postrm", "triggers"} <= self.files.keys(), "missing-file")
        for path, key in FILES.items():
            if key in self.files:
                self.files[key]["archive_parents_checked"] = all(
                    self.nodes.get(str(parent)) is True for parent in Path(path).parents if str(parent) != ".")
        return dict(version=PINS[self.label][0], package_sha256=PINS[self.label][3], files=self.files)


def audit(commit):
    require(sys.platform == "linux" and os.geteuid() != 0 and Path("/.dockerenv").exists()
            and set(os.listdir("/sys/class/net")) == {"lo"}, "isolation")
    sys.path.insert(0, str(HERE))
    import pins_inspect as api
    reviewed(read_json(Path("/report/report.json")), commit)
    result = dict(schema="ming.office-pair.launch-review.v1", reference_run=RUN,
                  reference_sha256=RECEIPT, source_commit=commit, app="onlyoffice",
                  static_only=True, installed=False, launched=False, upgrade_tested=False,
                  sandbox_verified=False, release_approved=False, vm_authorized=False,
                  new_application_count=0, versions={})
    complete = True
    for label, (_, _, size, sha, _) in PINS.items():
        path = Path("/packets") / (label + ".deb")
        files = OfficeFiles(label, api)
        stage = "integrity"
        try:
            require(path.is_file() and path.resolve() == path and path.stat().st_size == size
                    and api.file_sha256(path) == sha, "integrity")
            for stage in ("control", "data"):
                api.inspect_archive(path, files, stage)
            stage = "required-files"
            result["versions"][label] = files.result()
            if not (files.files["desktop"]["reviewed_shape"] and "editor" in files.files
                    and all(row["archive_parents_checked"] for row in files.files.values()
                            if "archive_parents_checked" in row)):
                complete = False
        except Exception:
            result["versions"][label] = dict(review_failed=True, stage=stage, component=files.reading)
            complete = False
    result["entry_inventory_complete"] = complete
    with Path("/report/office.json").open("x") as out:
        json.dump(result, out, indent=2)
    require(complete, "entry-hold")


def main(argv):
    if argv == ["select"]:
        check_request(read_json(HERE / "office-pair-request"))
    elif len(argv) == 2 and argv[0] == "reference":
        reference(Path(argv[1]))
    elif len(argv) == 2 and argv[0] == "audit":
        audit(argv[1])
    else:
        raise ValueError("mode")


if __name__ == "__main__":
    try:
        main(sys.argv[1:])
    except Exception:
        raise SystemExit("Office pair evidence incomplete; no VM permission.") from None
