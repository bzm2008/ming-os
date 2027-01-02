"""Review the pinned Feishu beta in a read-only, networkless container. No package execution."""
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys
import tarfile

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import vm_scope as scope
from vm_scope import require

HOSTS = ("lf26-ug-sign.feishucdn.com", "lf9-ug-sign.feishucdn.com", "lf3-ug-sign.feishucdn.com", "lf6-ug-sign.feishucdn.com")
PIN = json.loads((HERE / "feishu-pin.json").read_bytes())
ENTRY = "/usr/bin/bytedance-feishu-stable"
MAIN = "/opt/bytedance/feishu/feishu"
PLUGIN = "/opt/bytedance/feishu/libdeploy_alchemy_plugin.so"
WRAPPER = "/opt/bytedance/feishu/bytedance-feishu"
DESKTOP = "/usr/share/applications/bytedance-feishu.desktop"
CANDIDATES = (ENTRY, MAIN, DESKTOP, "/opt/bytedance/feishu/feishu.sh",
              WRAPPER, "/opt/bytedance/feishu/bytedance-feishu-stable",
              "/opt/bytedance/feishu/chrome-sandbox", "/opt/bytedance/feishu/feishu-bin")
FLAGS = {
    "repo": rb"sources[.]list|[.]sources\b|apt-key|apt-config|signed-by|keyrings|trusted[.]gpg|gpg|add-apt-repository",
    "network": rb"\b(wget|curl|ftp|ssh|scp|nc|apt-get|aptitude|apt(?!-)|pip|npm)\b|https?://",
    "privilege": rb"\b(sudo|pkexec|polkit|setcap|chown|chgrp|adduser|useradd|usermod|groupadd|su)\b|sudoers|setuid",
    "chmod": rb"\bchmod\b",
    "autostart": rb"systemctl|invoke-rc|update-rc|\.service|\.socket|autostart|crontab|systemd",
    "user-files": rb"\$\{?HOME|/home/|\.config/|\.local/share|[~]/",
    "shell": rb"\beval\b|\bsource\b|(?:^|\s)\.\s+|(?:ba)?sh\s+-c\b",
    "safety": rb"--no-sandbox|--disable-(?:setuid|seccomp-filter)-sandbox|DISABLE_SANDBOX",
    "recursive-removal": rb"rm\s+-[a-zA-Z]*r|--recursive|\bfind\b.*-delete",
    "desktop": rb"update-desktop-database|update-mime-database|\.desktop|xdg-|icon-cache",
    "alternatives": rb"update-alternatives",
    "symlink": rb"\bln\s+-",
    "alias": rb"bytedance-feishu-stable",
    "binary": rb"/opt/bytedance/feishu/feishu",
    "remove": rb"\b(rm|unlink|rmdir)\b",
    "exec": rb"\b(exec|runuser|nohup)\b",
    "script-call": rb"\.sh\b|/usr/lib/|/usr/local/|/etc/",
}
PROTECTED = ("/etc/apt/", "/usr/share/keyrings/", "/etc/sudoers", "/usr/share/polkit-1/",
             "/etc/polkit-1/", "/etc/xdg/autostart/", "/lib/systemd/", "/usr/lib/systemd/",
             "/etc/systemd/", "/etc/cron", "/etc/pam.d/", "/etc/apparmor", "/etc/ld.so")


def signals(body):
    lines = [(n, line) for n, line in enumerate(body.splitlines(), 1)
             if line.strip() and not line.lstrip().startswith(b"#")]
    return {key: [n for n,line in lines if re.search(expr,line,re.I)][:32]
            for key,expr in FLAGS.items() if any(re.search(expr,line,re.I) for n,line in lines)}


def control(package):
    data = subprocess.check_output(["dpkg-deb", "--ctrl-tarfile", str(package)], timeout=25,
                                   stderr=subprocess.DEVNULL)
    require(len(data) <= 2*1024**2)
    result = {}
    with tarfile.open(fileobj=io.BytesIO(data)) as archive:
        for item in archive:
            name = PurePosixPath(item.name).name
            if name not in PIN["maintainers"]:
                require(name not in ("config", "triggers"))
                continue
            require(item.isfile() and item.uid == 0 and name not in result and item.size <= 524288)
            raw = archive.extractfile(item).read()
            digest = hashlib.sha256(raw).hexdigest()
            require(digest == PIN["maintainers"][name]["sha256"])
            result[name] = dict(sha256=digest, lines=signals(raw))
    require(result.keys() == PIN["maintainers"].keys())
    return result


def payload(stream, extra=None):
    selected = {}
    protected = special = 0
    with tarfile.open(fileobj=stream, mode="r|") as archive:
        for item in archive:
            path = "/" + str(PurePosixPath(item.name))
            if not item.isdir() and path.startswith(PROTECTED):
                protected += 1
            if item.isfile() and item.mode & 0o6000:
                special += 1
            if path == PLUGIN and extra is not None:
                require("plugin" not in extra and item.isfile() and item.uid == item.gid == 0
                        and not item.mode & 0o7022 and 0 < item.size <= 512*1024**2)
                with archive.extractfile(item) as plugin:
                    require(plugin.read(4) == b"\x7fELF")
                    checksum = hashlib.sha256(b"\x7fELF")
                    for chunk in iter(lambda: plugin.read(1024**2), b""):
                        checksum.update(chunk)
                extra["plugin"] = dict(bytes=item.size, sha256=checksum.hexdigest(), mode=oct(item.mode))
            if path not in CANDIDATES:
                continue
            require(path not in selected and item.uid == item.gid == 0)
            record = selected[path] = dict(mode=oct(item.mode))
            if item.issym():
                ref = os.path.normpath(os.path.join(os.path.dirname(path), item.linkname))
                record.update(kind="link", target=ref if ref in CANDIDATES else "other")
                continue
            require(item.isfile() and 0 < item.size <= 512*1024**2)
            with archive.extractfile(item) as f:
                head = f.read(1024**2)
                checksum = hashlib.sha256(head)
                for chunk in iter(lambda: f.read(1024**2), b""):
                    checksum.update(chunk)
            kind = "elf" if head.startswith(b"\x7fELF") else "script" if head.startswith(b"#!") else "other"
            record.update(kind=kind, sha256=checksum.hexdigest(), bytes=item.size)
            if kind == "script":
                record["lines"] = signals(head)
    require(selected[DESKTOP]["sha256"] == PIN["desktop_sha256"])
    return dict(selected=selected, protected_entries=protected, special_files=special)


def verify(report):
    require(report["host"] in HOSTS and report.get("project_pin_checked") is True
            and report.get("publisher_sha256") is None and report["publisher_digest_checked"] is False
            and report["primary_signature_verified"] is False and report["nonroot_files"] == 0)
    return scope.verified("feishu", report, dict(PIN, host=report["host"]))


def audit_digest(record):
    reviewed = {"control":record["control"], "payload":record["payload"]}
    return hashlib.sha256(json.dumps(reviewed, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def admit(record, reviewed_digest):
    # A digest of the sealed static inventory is required in addition to the
    # DEB pin. It is a QA scope decision only, never a Store approval.
    require(re.fullmatch("[0-9a-f]{64}", reviewed_digest or "") and audit_digest(record) == reviewed_digest)
    require(record["app"] == "feishu" and record["host"] in HOSTS and record["beta"] is True
            and record["project_sha256"] == PIN["sha256"] and record["bytes"] == PIN["bytes"]
            and record["project_pin_checked"] is True and record["version"] == PIN["version"]
            and record["publisher_sha256"] is None and record["publisher_digest_checked"] is False
            and record["primary_signature_verified"] is False and record["static_only"] is True
            and record["installed"] is record["launched"] is record["approved"] is False)
    payload = record["payload"]
    require(payload["special_files"] == payload["protected_entries"] == 0)
    require(record["control"].keys() == PIN["maintainers"].keys())
    for key, script in record["control"].items():
        # The pinned postinst contains one desktop owner adjustment. Allow
        # no other privileged commands and never accept a changed body.
        privilege = script["lines"].get("privilege", [])
        require(script["sha256"] == PIN["maintainers"][key]["sha256"]
                and (not privilege or (key == "postinst" and privilege == [179]))
                and not set(script["lines"]) & {"repo","network","autostart","safety"})
    files = payload["selected"]
    require(files[DESKTOP]["sha256"] == PIN["desktop_sha256"])
    require(files[ENTRY]["kind"] == "link" and files[ENTRY]["target"] == WRAPPER
            and files[MAIN]["kind"] == "elf" and files[MAIN]["mode"] == "0o755"
            and files[MAIN]["sha256"] == "39820825af2af2c79f9bae94cb33d4dc3285e590725945def51ca349fdb6e3c5")
    item = files[WRAPPER]
    require(item["kind"] in ("elf", "script") and item["mode"] == "0o755"
            and not set(item.get("lines", {})) & {"repo","privilege","network","autostart","safety"})
    plugin = record.get("deployment_plugin")
    if plugin is not None:
        require(type(plugin) is dict and set(plugin) == {"bytes","sha256","mode"}
                and type(plugin["bytes"]) is int and 0 < plugin["bytes"] <= 512*1024**2
                and re.fullmatch("[a-f0-9]{64}", plugin["sha256"]) and plugin["mode"] in ("0o644","0o755"))
    return {"deployment_plugin":plugin, "desktop":{"path":DESKTOP,"regular":True,"sha256":PIN["desktop_sha256"]},
            "program":{"path":WRAPPER,"regular":True,"sha256":item["sha256"],
                       "wrapper":item["kind"] == "script","unsafe":False},
            "main":{"path":MAIN,"regular":True,"sha256":files[MAIN]["sha256"]}}


def inspect():
    packet = Path("/packet")
    package = packet / "official.deb"
    require(os.geteuid() != 0 and Path("/.dockerenv").is_file() and set(os.listdir("/sys/class/net")) == {"lo"})
    report = json.loads((packet / "report.json").read_bytes())
    pin = verify(report)
    require(package.resolve() == package and package.is_file() and package.stat().st_size == pin["bytes"]
            and scope.digest(package) == pin["sha256"])
    checks = control(package)
    extra = {}
    with subprocess.Popen(["timeout", "180s", "dpkg-deb", "--fsys-tarfile", str(package)],
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as proc:
        files = payload(proc.stdout, extra)
        require(proc.wait(timeout=10) == 0)
    evidence = dict(app="feishu", beta=True, static_only=True, first_run=52549340116,
                    host=pin["host"], project_sha256=pin["sha256"], bytes=pin["bytes"],
                    version=pin["version"], project_pin_checked=True, publisher_digest_checked=False,
                    publisher_sha256=None, primary_signature_verified=False, control=checks, payload=files,
                    deployment_plugin=extra.get("plugin"), installed=False, launched=False, approved=False)
    with (packet / "static.json").open("x") as f:
        json.dump(evidence, f, indent=2)


if __name__ == "__main__":
    try:
        inspect()
    except Exception as error:
        print("Static Feishu inspection stopped:", type(error).__name__)
        raise SystemExit(1) from None
