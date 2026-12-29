"""Offline DEB inspection; never extract or execute the package payload."""
import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shlex
import subprocess
import sys
import tarfile

# Python -I intentionally excludes both cwd and the script directory.
# This path is the read-only QA mount, separate from untrusted packet data.
sys.path.insert(0, str(Path(__file__).resolve().parent))
from pins_source import (
    AuditError, LABELS, POLICY, SHA256, VERSION, candidates, failure_code,
    require,
)

CONTROL_LIMIT = 4 * 1024**2
DATA_LIMIT = 7 * 1024**3
MEMBER_LIMIT = 250000
SCRIPT_LIMIT = 512 * 1024
DESKTOP_LIMIT = 128 * 1024
LICENSE_LIMIT = 4 * 1024**2
SAFE_DISPLAY = re.compile(r"[A-Za-z0-9_./+@ -]{1,250}\Z")
SAFE_PACKAGE = re.compile(r"[a-z0-9][a-z0-9.+-]{0,127}\Z")
SCRIPT_NAMES = {"preinst", "postinst", "prerm", "postrm", "config", "triggers"}
CONTROL_FIELDS = (
    "Package", "Version", "Architecture", "Depends", "Pre-Depends",
    "Conflicts", "Breaks", "Replaces", "Installed-Size",
)
SCRIPT_FEATURES = {
    "package_source": rb"\bapt-key\b|\bsources\.list\b|signed-by|keyrings",
    "network_acquisition": rb"\b(?:curl|wget|apt-get|apt|pip|npm)\b|https?://",
    "privilege": rb"\b(?:sudo|pkexec|setcap|setuid|setgid)\b|sudoers|polkit|chmod\s+[246][0-7]{3}",
    "system_service": rb"systemctl|update-rc\.d|invoke-rc\.d|systemd-run|dbus-send",
    "desktop_registration": rb"xdg-|update-desktop-database|update-mime-database",
    "persistent_startup": rb"autostart|cron|loginctl|profile\.d",
    "permission_change": rb"\b(?:chown|chmod|setfacl|usermod|groupadd|useradd)\b",
    "network_policy": rb"firewall|ufw|iptables|nftables|proxy",
    "system_identity": rb"os-release|DISTRIB_ID|lsb_release",
    "sandbox_disable": rb"--no-sandbox\b|--disable-setuid-sandbox\b|--disable-gpu-sandbox\b",
}
SENSITIVE_PATHS = {
    "apt_configuration": ("etc/apt/", "usr/share/keyrings/"),
    "privilege_configuration": ("etc/sudoers", "etc/polkit-1/", "usr/share/polkit-1/"),
    "system_service": ("etc/systemd/", "lib/systemd/", "usr/lib/systemd/", "etc/init.d/"),
    "persistent_startup": ("etc/cron", "etc/xdg/autostart/", "usr/share/autostart/"),
    "security_policy": ("etc/apparmor.d/", "usr/share/apparmor/", "etc/modprobe.d/"),
    "system_bus": ("etc/dbus-1/", "usr/share/dbus-1/system-services/"),
    "device_rules": ("etc/udev/", "usr/lib/udev/", "lib/udev/"),
}


def member_path(value):
    require(isinstance(value, str) and 0 < len(value) <= 4096 and "\x00" not in value,
            "archive-path")
    p = PurePosixPath(value)
    require(not p.is_absolute() and ".." not in p.parts, "archive-path")
    return str(p)


def display(value):
    return value if SAFE_DISPLAY.fullmatch(value) else None


def features(data):
    return [name for name, pattern in SCRIPT_FEATURES.items() if re.search(pattern, data, re.I)]


def is_license(path):
    name = PurePosixPath(path).name.lower()
    return (name in ("copyright", "copying", "license", "licenses", "eula", "notice")
            or name.startswith(("license.", "licenses.", "copying.", "eula.", "copyright.",
                                "third-party-notices", "thirdpartynotices", "license-",
                                "licenses-")))


def read_member(tar, member, limit, reason):
    require(member.isfile() and member.size <= limit, reason)
    with tar.extractfile(member) as stream:
        data = stream.read(limit+1)
    require(len(data) == member.size, reason)
    return data


def desktop_fields(data):
    result = {}
    active = False
    for line in data.decode("utf-8").splitlines():
        if line.startswith("["):
            active = line.strip() == "[Desktop Entry]"
        if not active:
            continue
        key, sep, value = line.partition("=")
        if sep and key in ("Type", "Exec", "Hidden", "NoDisplay", "DBusActivatable", "TryExec"):
            require(key not in result and len(value) <= 512
                    and value.isprintable() and "://" not in value, "desktop-entry")
            result[key] = value
    return result


def desktop_command(fields):
    require(fields.get("Type") == "Application"
            and fields.get("Hidden", "false").lower() != "true"
            and fields.get("NoDisplay", "false").lower() != "true"
            and bool(fields.get("Exec")), "desktop-entry")
    try:
        args = shlex.split(fields["Exec"], posix=True)
    except ValueError as exc:
        raise AuditError("desktop-entry") from exc
    require(bool(args), "desktop-entry")
    executable = args[0]
    require(re.fullmatch(r"[A-Za-z0-9_./+-]{1,250}", executable)
            and not executable.startswith(".")
            and (executable.startswith("/") or "/" not in executable), "desktop-command")
    require(not any(re.fullmatch(r"--(?:no-sandbox|disable-setuid-sandbox|disable-gpu-sandbox)(?:=.*)?", arg)
                    for arg in args), "desktop-sandbox-disabled")
    if executable.startswith("/"):
        return [member_path(executable[1:])]
    return ["usr/bin/" + executable, "bin/" + executable]


def normalize_link(path, target, hardlink):
    require(isinstance(target, str) and 0 < len(target) <= 4096
            and "\x00" not in target, "archive-link")
    if hardlink or target.startswith("/"):
        parts = []
    else:
        parts = list(PurePosixPath(path).parent.parts)
        if parts == ["."]:
            parts = []
    for item in target.split("/"):
        if item in ("", "."):
            continue
        if item == "..":
            require(bool(parts), "archive-link")
            parts.pop()
        else:
            parts.append(item)
    require(bool(parts), "archive-link")
    return member_path("/".join(parts))


class ArchiveReview:
    """Records only hashes, bounded metadata, security-relevant feature names."""

    def __init__(self, policy):
        self.policy = policy
        self.nodes = {}
        self.launchers = {}
        self.maintainers = {}
        self.license_files = []
        self.license_matches = 0
        self.sensitive_paths = {}
        self.nonroot_regular_files = 0
        self.nonroot_executables = 0
        self.special_mode_files = 0
        self.privileged_writable_files = 0
        self.small_script_scan_count = 0
        self.small_script_scan_bytes = 0
        self.license_scan_bytes = 0

    def review_control(self, member, path, tar):
        if path in SCRIPT_NAMES:
            require(path not in self.maintainers, "archive-duplicate")
            data = read_member(tar, member, SCRIPT_LIMIT, "maintainer-size")
            self.maintainers[path] = {
                "sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data),
                "mode": oct(member.mode & 0o7777), "features": features(data),
            }

    def review_desktop(self, member, path, tar, node):
        name = PurePosixPath(path).name
        if not path.startswith("usr/share/applications/") or not name.endswith(".desktop"):
            return
        require(len(self.launchers) < 64 and display(name) is not None, "desktop-limit")
        value = {"entry": name, "path": display(path), "regular": member.isfile(),
                 "root_owned": node["root_owned"], "writable_by_nonroot": node["writable_by_nonroot"]}
        if member.isfile():
            data = read_member(tar, member, DESKTOP_LIMIT, "desktop-size")
            value.update(sha256=hashlib.sha256(data).hexdigest(), fields=desktop_fields(data))
        self.launchers[path] = value

    def review_small_executable(self, tar, member, node):
        """Read a shebang and small wrapper features without executing anything."""
        if not member.isfile() or not node["executable"] or member.size > SCRIPT_LIMIT:
            return
        if self.small_script_scan_count >= 4096 or self.small_script_scan_bytes >= 64*1024**2:
            return
        with tar.extractfile(member) as stream:
            first = stream.read(2)
            node["wrapper_checked"] = True
            if first != b"#!":
                return
            data = first + stream.read(SCRIPT_LIMIT-1)
        require(len(data) == member.size, "wrapper-size")
        self.small_script_scan_count += 1
        self.small_script_scan_bytes += len(data)
        node["wrapper_features"] = features(data)
        node["wrapper_sha256"] = hashlib.sha256(data).hexdigest()

    def review_data(self, member, path, tar):
        require(path not in self.nodes, "archive-duplicate")
        regular = member.isfile()
        root_owned = member.uid == 0 and member.gid == 0
        executable = bool(member.mode & 0o111)
        writable = bool(member.mode & 0o022)
        if regular:
            self.nonroot_regular_files += int(not root_owned)
            self.nonroot_executables += int(executable and not root_owned)
            self.special_mode_files += int(bool(member.mode & 0o6000))
            self.privileged_writable_files += int(root_owned and executable and writable)
        node = {"regular": regular, "root_owned": root_owned, "executable": executable,
                "writable_by_nonroot": writable, "mode": oct(member.mode & 0o7777),
                "bytes": member.size, "wrapper_checked": False, "directory": member.isdir()}
        if member.issym() or member.islnk():
            node["target"] = normalize_link(path, member.linkname, member.islnk())
        self.nodes[path] = node
        for category, prefixes in SENSITIVE_PATHS.items():
            if any(path.startswith(prefix) for prefix in prefixes):
                evidence = self.sensitive_paths.setdefault(category, {"count": 0, "sample": []})
                evidence["count"] += 1
                if display(path) and len(evidence["sample"]) < 12:
                    evidence["sample"].append(path)
        # Stream mode only permits forward reads. These classifications are
        # mutually exclusive so we never try to reopen an already-read member.
        if path.startswith("usr/share/applications/") and path.endswith(".desktop"):
            self.review_desktop(member, path, tar, node)
        elif regular and is_license(path):
            self.license_matches += 1
            if (display(path) and len(self.license_files) < 64 and member.size <= LICENSE_LIMIT
                    and self.license_scan_bytes+member.size <= 32*1024**2):
                data = read_member(tar, member, LICENSE_LIMIT, "license-size")
                self.license_scan_bytes += len(data)
                self.license_files.append({"path": path, "sha256": hashlib.sha256(data).hexdigest(),
                                           "bytes": len(data)})
        else:
            self.review_small_executable(tar, member, node)

    def scan(self, tar, kind):
        size = count = 0
        limit = CONTROL_LIMIT if kind == "control" else DATA_LIMIT
        seen = set()
        for member in tar:
            path = member_path(member.name)
            size += max(member.size, 512)
            count += 1
            require(count <= MEMBER_LIMIT and path not in seen
                    and member.size >= 0 and size <= limit
                    and (member.isfile() or member.isdir() or member.issym() or member.islnk())
                    and (path != "." or member.isdir()), "archive-bounds")
            seen.add(path)
            if kind == "control":
                self.review_control(member, path, tar)
            else:
                self.review_data(member, path, tar)
        require(count > 0, "archive-empty")
        return {"estimated_expanded_bytes": size, "entries": count}

    def resolve_launch_target(self, paths):
        for path in paths:
            seen = set()
            while path in self.nodes and path not in seen and len(seen) < 20:
                seen.add(path)
                val = self.nodes[path]
                for ancestor in PurePosixPath(path).parents:
                    ancestor_node = self.nodes.get(str(ancestor))
                    if ancestor_node is not None:
                        require(ancestor_node["directory"] and ancestor_node["root_owned"]
                                and not ancestor_node["writable_by_nonroot"], "launcher-owner")
                require(val["root_owned"] and (val.get("target") or not val["writable_by_nonroot"]),
                        "launcher-owner")
                if "target" in val:
                    path = val["target"]
                    continue
                require(val["regular"] and val["executable"] and val["bytes"] > 0,
                        "launcher-executable")
                require(val["bytes"] > SCRIPT_LIMIT or val["wrapper_checked"], "launcher-wrapper-unknown")
                require("sandbox_disable" not in val.get("wrapper_features", []),
                        "launcher-sandbox-review-required")
                require(display(path) is not None, "launcher-executable")
                return {
                    "resolved_path": "/" + path, "root_owned": True, "mode": val["mode"],
                    "bytes": val["bytes"], "script_features": val.get("wrapper_features", []),
                    "script_sha256": val.get("wrapper_sha256"),
                }
        raise AuditError("launcher-executable")

    def result(self):
        primary = []
        primary_failures = []
        report_launchers = []
        for path, item in sorted(self.launchers.items()):
            # Do not serialize raw Exec text, arguments or other package strings.
            evidence = {k: v for k, v in item.items() if k != "fields"}
            fields = item.get("fields", {})
            evidence["type"] = fields.get("Type") if fields.get("Type") in ("Application", "Link", "Directory") else None
            evidence["hidden"] = fields.get("Hidden", "false").lower() == "true"
            evidence["no_display"] = fields.get("NoDisplay", "false").lower() == "true"
            evidence["sandbox_disable_in_exec"] = "sandbox_disable" in features(fields.get("Exec", "").encode())
            if item["entry"] in self.policy["launchers"]:
                try:
                    require(item["regular"] and item["root_owned"] and not item["writable_by_nonroot"],
                            "launcher-owner")
                    evidence["target"] = self.resolve_launch_target(desktop_command(fields))
                    primary.append(item["entry"])
                except AuditError as error:
                    evidence["failure"] = failure_code(error)
                    primary_failures.append({"entry": item["entry"], "failure": failure_code(error)})
            report_launchers.append(evidence)
        return {
            "maintainer_scripts": self.maintainers,
            "static_features_require_review": bool(
                any(item["features"] for item in self.maintainers.values())
                or self.sensitive_paths or self.nonroot_executables
                or self.special_mode_files or self.privileged_writable_files),
            "sensitive_paths": self.sensitive_paths,
            "nonroot_regular_files": self.nonroot_regular_files,
            "nonroot_executables": self.nonroot_executables,
            "special_mode_files": self.special_mode_files,
            "nonroot_writable_root_executables": self.privileged_writable_files,
            "launchers": report_launchers,
            "primary_desktop_ids": primary,
            "primary_entry_passed": bool(primary) and not primary_failures,
            "primary_entry_failures": primary_failures,
            "license_evidence": {
                "matched_paths": self.license_matches,
                "file_hashes": self.license_files,
                "complete_license_clearance": False,
            },
            "small_wrapper_scripts_read": self.small_script_scan_count,
        }


def package_fields(path):
    fmt = "\t".join("$" + "{" + key + "}" for key in CONTROL_FIELDS)
    result = subprocess.run(["dpkg-deb", "--showformat=" + fmt, "--show", str(path)],
                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                            timeout=25, check=True)
    require(len(result.stdout) < 16384, "control-fields")
    values = result.stdout.decode("utf-8").split("\t")
    require(len(values) == len(CONTROL_FIELDS)
            and all(v == "" or v.isprintable() and "://" not in v for v in values), "control-fields")
    fields = dict(zip(CONTROL_FIELDS, values))
    require(SAFE_PACKAGE.fullmatch(fields["Package"]) and VERSION.fullmatch(fields["Version"])
            and re.fullmatch(r"[a-z0-9-]{1,24}", fields["Architecture"]), "control-fields")
    # Preserve safe, relevant dependency/control fields, never maintainer names
    # or long descriptions. Dependency declarations are informational only.
    return fields


def require_package_identity(fields, expected, policy):
    version = fields["Version"]
    gh_tag = expected["version"]
    expected_version = gh_tag[1:] if gh_tag.startswith("v") else gh_tag
    require(fields["Package"] == policy["package"]
            and version == expected_version and fields["Architecture"] == "amd64", "control-identity")


def inspect_archive(path, audit, kind):
    args = ["timeout", "--kill-after=5s", "180s", "dpkg-deb",
            "--ctrl-tarfile" if kind == "control" else "--fsys-tarfile", str(path)]
    with subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as proc:
        try:
            with tarfile.open(fileobj=proc.stdout, mode="r|") as tar:
                result = audit.scan(tar, kind)
            require(proc.wait(timeout=10) == 0, "archive-tool")
            return result
        finally:
            if proc.poll() is None:
                proc.kill()


def file_sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for content in iter(lambda: stream.read(256*1024), b""):
            digest.update(content)
    return digest.hexdigest()


def inspect(name, packets, report_path):
    require(sys.platform.startswith("linux") and os.getuid() != 0
            and Path("/.dockerenv").is_file()
            and set(os.listdir("/sys/class/net")) == {"lo"}, "offline-container-only")
    require(report_path.is_file() and not report_path.is_symlink()
            and report_path.stat().st_size <= 256*1024, "report-identity")
    report = json.loads(report_path.read_text())
    require(report["schema"] == "ming.daily-pins.static.v1" and report["app"] == name
            and report["stage"] in ("retrieved", "partial-retrieval"), "report-identity")
    policy = POLICY[name]
    rows, _ = candidates(name)
    try:
        report["stage"] = "offline-inspection"
        require(len(report["versions"]) == 2, "report-identity")
        for label, expected, item in zip(LABELS, rows, report["versions"]):
            item["metadata_read"] = False
            if item["download_verified"] is not True:
                continue
            try:
                path = packets / (label + ".deb")
                require(item["label"] == label and item["version"] == expected["version"]
                        and item["size"] == expected["bytes"]
                        and item["sha256"] == expected["sha256"]
                        and path.is_file() and not path.is_symlink()
                        and path.stat().st_size == expected["bytes"]
                        and file_sha256(path) == expected["sha256"], "offline-package-integrity")
                item["control_fields"] = package_fields(path)
                require_package_identity(item["control_fields"], expected, policy)
                audit = ArchiveReview(policy)
                item["control_archive"] = inspect_archive(path, audit, "control")
                item["payload_archive"] = inspect_archive(path, audit, "data")
                item["inspection"] = audit.result()
                require(item["inspection"]["primary_entry_passed"], "primary-launcher-review")
                item["metadata_read"] = True
            except Exception as error:
                item["inspection_failure"] = failure_code(error)
        report["pair_static_verified"] = all(item["metadata_read"] for item in report["versions"])
        if report["pair_static_verified"]:
            report["stage"] = "inspected"
            report.pop("failure", None)
        else:
            report["stage"] = "partial-inspection"
            report["failure"] = {"type": "AuditError", "reason": "pair-inspection-incomplete"}
    except Exception as error:
        report["failure"] = failure_code(error)
        report["pair_static_verified"] = False
    report_path.write_text(json.dumps(report, indent=2) + "\n")
    print(name, report["stage"], "failed" if "failure" in report else "ok")
    return int("failure" in report)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("brand", choices=POLICY)
    parser.add_argument("packets", type=Path)
    parser.add_argument("report", type=Path)
    args = parser.parse_args()
    return inspect(args.brand, args.packets, args.report)


if __name__ == "__main__":
    raise SystemExit(main())
