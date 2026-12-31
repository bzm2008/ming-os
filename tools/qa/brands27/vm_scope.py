"""Pinned VM inputs only. Never resolve online or admit a changed publisher object here."""
import hashlib
import json
import os
from pathlib import Path
import re
import runpy
import subprocess
import sys
import tarfile

HERE = Path(__file__).resolve().parent
PINS = json.loads((HERE / "vm-pins.json").read_text())
ACCEPT_REF = "refs/heads/dot/2702-apps-accept-20270101"

TARGETS = {"wps": ("libglu1-mesa",),
           "uuyc": ("apparmor", "libxres1", "qttranslations5-l10n", "libwebkit2gtk-4.1-0")}
LIVE_BRANDS = {"workbuddy", "wps", "dingtalk", "feishu"}
PINS["feishu"] = json.loads((HERE / "feishu-pin.json").read_bytes())
# Review 52551471994, exact control scripts and launcher inventory. Allows
# offline evidence gathering only. Store admission is always held.
FEISHU_REVIEW = "bf7bcc1ac5f43ff76135a895f2c3eaf22a115a01aaf2c503796f33d3091cd09f"
AUDIT = 52536611558
WPS_IMAGE = ("52671562825 3f820701a94fb6cf2875575ecb33d93eef74b939 "
             "b99ac6a54d68a230f4a0b773bf880c00f2fb840d3f7dea6ff5be672b5e43646a 1882212352")
WPS_BUILD = "2700-release-3f820701a94f-20261230T033054Z"
WPS_SHA = "7b3b25acb55f66471981e2884990c235013feb097214e833815eb6cc19e988be"
WPS_VERSION = "12.1.2.30327.AK.preread.sw"
WPS_MODE = "wps_install_remove_only"
WPS_POSTRM = "5f22411a7180b4c99785c7c09afb5c15dd946a93b4bb61cdd0547e7beca003e6"
OLD = "7a61e33e72b58fd8adb76d7c06f7e83a70c770f2"
IMAGE = ("52533652684 " + OLD + " 3251d6d0bbd55bb543e6fe45442a131e152cf1d148424929fdb504330f86e094 1872930816")


def require(ok, error="unverified"):
    if not ok:
        raise ValueError(error)


def request(path):
    require(path.is_file() and not path.is_symlink() and path.stat().st_size <= 1024)
    obj = json.loads(path.read_bytes())
    if type(obj) is dict and "wps_protected_remove" in obj:
        # -I excludes this QA script's directory from sys.path.
        check = runpy.run_path(str(HERE / "wps_protection.py"))
        check["request"](obj, PINS["wps"])
        return obj
    if type(obj) is dict and obj.get("mode") == "static":
        require(set(obj) == {"mode", "brands", "attempt"} and obj["brands"] == ["feishu"]
                and type(obj["attempt"]) is int and 1 <= obj["attempt"] <= 99)
        return obj
    keys = {"brands", "image", "attempt"}
    if type(obj) is dict and "ecology_tray_quit" in obj:
        probe = runpy.run_path(str(HERE / "ecology_tray_exit.py"))
        require(os.environ.get("GITHUB_REF") == ACCEPT_REF and obj["ecology_tray_quit"] is True
                and obj.get("brands") == ["workbuddy", "feishu"] and obj.get("image") == probe["IMAGE"],
                "closed ecology acceptance scope")
        keys.add("ecology_tray_quit")
    if type(obj) is dict and WPS_MODE in obj:
        pin = PINS["wps"]
        require(obj[WPS_MODE] is True and obj.get("brands") == ["wps"] and obj.get("image") == WPS_IMAGE
                and pin["maintainers"]["postrm"]["sha256"] == WPS_POSTRM
                and (pin["package"], pin["bytes"], pin["sha256"], pin["version"]) ==
                ("wps-office", 574534378, WPS_SHA, WPS_VERSION), "deployment identity")
        keys.add(WPS_MODE)
    require(type(obj) is dict and set(obj) == keys)
    brands = obj["brands"]
    require(type(brands) is list and 1 <= len(brands) <= len(LIVE_BRANDS) and all(v in LIVE_BRANDS and v in PINS for v in brands)
            and len(set(brands)) == len(brands) and type(obj["attempt"]) is int and 1 <= obj["attempt"] <= 99)
    require(re.fullmatch(r"[1-9][0-9]{5,15} [0-9a-f]{40} [0-9a-f]{64} [1-9][0-9]{8,9}", obj["image"]))
    run, sha, _, _ = obj["image"].split()
    if run == "52952548523" or sha == "5669ed59e2f33d0004cc076e3dfb1892e824be9c":
        require(obj["image"] == "52952548523 5669ed59e2f33d0004cc076e3dfb1892e824be9c 74a9bfc511672c4a1f457c110466296eb2d8fb400d71764c163d816ff2652d0a 1860415488"
                and set(brands) <= {"workbuddy", "feishu", "dingtalk"} and WPS_MODE not in obj,
                "this image only admits protected WPS or the reviewed non-WPS observation")
    if "52533652684" == run or OLD == sha:
        require(obj["image"] == IMAGE)
    if "feishu" in brands:
        require(FEISHU_REVIEW and int(obj["image"].split()[0]) > 52546966744,
                "new candidate and completed static assessment required")
    return obj


def bind_deployment(request, build, plan):
    if WPS_MODE not in request:
        return
    _, sha, digest, size = WPS_IMAGE.split()
    require(request[WPS_MODE] is True and request["brands"] == ["wps"] and request["image"] == WPS_IMAGE
            and build["build_id"] == WPS_BUILD and build["source_commit"] == sha
            and build["iso_sha256"] == digest and build["iso_size"] == int(size)
            and plan["app"] == "wps" and plan["package"] == "wps-office" and plan["legacy"] is False
            and plan["old"] == plan["new"] and plan["old"]["sha256"] == WPS_SHA
            and plan["old"]["size"] == 574534378 and plan["old"]["version"] == WPS_VERSION,
            "deployment receipt")
    plan[WPS_MODE] = True


def verified(app, report, pin=None):
    if pin is None:
        pin = PINS[app]
    require(report["app"] == app and report["metadata_read"] is report["download_verified"] is True
            and report["installed"] is report["launched"] is report["release_approved"] is False
            and report["stage"] == "inspected" and "failure" not in report)
    require(all(report[k] == pin[k] for k in ("host", "bytes", "sha256", "publisher_digest_checked",
                                               "units", "special_modes", "maintainers")), "changed publisher object")
    fields = report["fields"]
    require((fields["Package"], fields["Version"], fields["Architecture"]) == (pin["package"], pin["version"], "amd64"))
    entries = [e for e in report["launchers"] if e["name"] == pin["desktop"]]
    require(entries and all(e["regular"] and e["root"] and not e["writable"] and e["sha256"] == pin["desktop_sha256"]
                            and e["fields"]["Exec"] == pin["command"] for e in entries))
    return pin


def digest(file):
    with file.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def launch_files(package, pin):
    """Only read the archive. Resolve at most one vendor-owned launcher symlink."""
    target = pin["command"].split()[0]
    desktop = "/usr/share/applications/" + pin["desktop"]
    wanted = {target, desktop}
    files = {}
    # The first pass obtains the symlink target even when it sorts before its alias.
    for _ in range(2):
        with subprocess.Popen(["timeout", "170s", "dpkg-deb", "--fsys-tarfile", str(package)],
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as proc:
            try:
                with tarfile.open(fileobj=proc.stdout, mode="r|") as tar:
                    for member in tar:
                        path = "/" + str(Path(member.name))
                        if path not in wanted:
                            continue
                        require(path not in files and member.uid == member.gid == 0)
                        if member.issym():
                            require(path == target)
                            target = os.path.normpath(os.path.join(os.path.dirname(path), member.linkname))
                            require(target.startswith("/opt/") and re.fullmatch(r"/[a-zA-Z0-9_./+-]{1,200}", target))
                            files[path] = {"link": target}
                        else:
                            require(member.isfile() and not member.mode & 0o7022 and 0 < member.size <= 512 * 1024**2)
                            with tar.extractfile(member) as stream:
                                head = stream.read(1024*1024)
                                checksum = hashlib.sha256(head)
                                for chunk in iter(lambda: stream.read(1024**2), b""):
                                    checksum.update(chunk)
                            files[path] = {"path": path, "regular": True, "sha256": checksum.hexdigest(),
                                           "wrapper": head.startswith(b"#!"),
                                           "unsafe": head.startswith(b"#!") and bool(re.search(
                                               rb"--no-sandbox|--disable-(?:setuid|seccomp-filter)-sandbox|"
                                               rb"(?:QTWEBENGINE_DISABLE_SANDBOX|WEBKIT_DISABLE_SANDBOX_THIS_IS_DANGEROUS)=1",
                                               head))}
                require(proc.wait(timeout=15) == 0)
            finally:
                if proc.poll() is None:
                    proc.kill()
        if target in files:
            break
        wanted = {target}
    require(files[desktop]["sha256"] == pin["desktop_sha256"] and files[target].get("regular"))
    return {"desktop": files[desktop], "program": files[target]}


def inspect(app):
    folder = Path("/packet")
    package = folder / "official.deb"
    require(os.geteuid() != 0 and Path("/.dockerenv").exists() and set(os.listdir("/sys/class/net")) == {"lo"})
    report = json.loads((folder / "report.json").read_bytes())
    if app == "feishu":
        check = runpy.run_path(str(HERE / "vm_feishu.py"))
        pin = check["verify"](report)
    else:
        pin = verified(app, report)
    require(package.resolve() == package and package.is_file() and package.stat().st_size == pin["bytes"]
            and digest(package) == pin["sha256"])
    if app == "feishu":
        require(FEISHU_REVIEW, "missing static review")
        check["inspect"]()
        evaluation = json.loads((folder / "static.json").read_bytes())
        payload = check["admit"](evaluation, FEISHU_REVIEW)
    else:
        payload = launch_files(package, pin)
    audit = runpy.run_path(str(HERE / "vm_evidence.py"))
    payload["control_signals"] = audit["control_audit"](package, pin)
    with (folder / "launcher.json").open("x") as f:
        json.dump(payload, f)


def plan(app, folder, sha):
    require(app in LIVE_BRANDS, "static review only")
    report = json.loads((folder / "report.json").read_bytes())
    if app == "feishu":
        check = runpy.run_path(str(HERE / "vm_feishu.py"))
        pin = check["verify"](report)
        require(FEISHU_REVIEW and sha != OLD, "static review only")
    else:
        pin = verified(app, report)
    require(report["source"] == os.environ["GITHUB_SHA"])
    file = folder / "official.deb"
    require(file.is_file() and file.resolve() == file and file.stat().st_size == pin["bytes"]
            and digest(file) == pin["sha256"])
    payload = json.loads((folder / "launcher.json").read_bytes())
    require(payload["desktop"]["sha256"] == pin["desktop_sha256"])
    obj = dict(app=app, package=pin["package"], desktop=pin["desktop"], command=pin["command"],
               executable=pin["command"].split()[0], legacy=sha == OLD)
    if app == "feishu":
        evaluation = json.loads((folder / "static.json").read_bytes())
        expected = check["admit"](evaluation, FEISHU_REVIEW)
        require(evaluation["host"] == pin["host"] and payload.keys() == set(expected) | {"control_signals"}
                and all(payload[k] == v for k,v in expected.items()))
        obj.update(origin_host=pin["host"], project_pin_checked=True)
    obj["old"] = obj["new"] = dict(version=pin["version"], size=pin["bytes"], sha256=pin["sha256"], payload=payload)
    return obj


def request_path():
    if os.environ.get("GITHUB_REF") == ACCEPT_REF:
        return HERE / "ecology-acceptance-request.json"
    name = "ecology-request.json" if os.environ.get("GITHUB_REF") == "refs/heads/dot/2702-apps-20261231" else "vm-request.json"
    return HERE / name


def main():
    mode = sys.argv[1]
    if mode == "select":
        row = request(request_path())
        print("brands=" + json.dumps(row["brands"]))
        print("image=" + row.get("image", ""))
        print("mode=" + row.get("mode", "vm"))
    elif mode == "inspect":
        inspect(sys.argv[2])
    elif mode == "fetch":
        deps = runpy.run_path(str(HERE.parent / "domestic27/dependencies.py"))
        deps["TARGETS"].update(TARGETS)
        require(sys.argv[2] in TARGETS and sys.argv[2] in LIVE_BRANDS)
        deps["fetch"](sys.argv[2])
    else:
        raise ValueError("mode")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print("Scope or evidence rejected:", type(exc).__name__, file=sys.stderr)
        raise SystemExit(1) from None
