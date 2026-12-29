"""Pinned, synthetic SiYuan VM only. Never a production package or a Store catalog."""
from pathlib import Path
import hashlib
import json
import re
import shlex


HERE = Path(__file__).resolve().parent
RUN = 52557516413
SOURCE = "6cffbdf98596e82eaba3129ec5c29f210577806a"
REPORT_SHA = "16a4eb1ecc60593371bf67057352b425310dcf76751b6520d8181204d4a1a703"
APP = "siyuan"
DESKTOP = "org.b3log.siyuan.desktop"
DESKTOP_SHA = "d002070692c81ecd73a147269602aa295eb56a30d1289885072220ca83d1e6dc"
EXECUTABLE = "/opt/SiYuan/siyuan"
ENTRY = "/usr/share/applications/" + DESKTOP
HELPER = "/opt/SiYuan/chrome-sandbox"
ALIAS = "/usr/bin/siyuan"
POLICY = "/etc/apparmor.d/siyuan"
LICENSE = "4df3c306dddaaf4baffdff5ca820cc679ac8cd6dc263c6a74517783e42fa7a3b"
SCRIPTS = {"postinst":"96cafb778e73f572343792ed7267b4830b8d823ae666822e255973666894cd20",
           "postrm":"39c3ecb007f9d9287afadc3392e55e0e423db360b334c22cdada457920c598dd"}
PINS = {"old":("previous","3.9.0",858248962,235215692,
                "c4ceb545583e829828568cdc3afe02cc49d0295b485aca0cc3b5b1cf8d2b32ef",229203272),
        "new":("current","3.9.1",935660675,237902120,
                "10ccaef1e1365cae2eb3e4bba1ee456c986bff38163d689d004f488e53a9ef19",235658568)}
PHASES = ("old", "first", "new", "reopen", "remove")
ACTION = ("session","review","authorization","transaction","done")
OPEN = ("session","launched","done")
SHA = re.compile("[a-f0-9]{64}")
REMOVE = ("/usr/bin/apt-get", "-y", "--no-auto-remove", "--no-download",
          "-o", "Dpkg::Use-Pty=0", "remove", "siyuan")


def require(value, reason="identity"):
    if not value:
        raise RuntimeError(reason)


def read(path):
    require(path.resolve() == path and path.is_file() and 0 < path.stat().st_size < 256*1024)
    return json.loads(path.read_bytes())


def digest(path):
    with path.open("rb") as f:
        value = hashlib.sha256()
        for block in iter(lambda:f.read(1024*1024),b""):
            value.update(block)
        return value.hexdigest()


def request(path):
    obj = read(path)
    require(type(obj) is dict and set(obj)=={"app","image","attempt","static_run"} and obj["app"]==APP
            and type(obj["attempt"]) is int and 1 <= obj["attempt"] <= 99 and type(obj["static_run"]) is int
            and obj["static_run"]==RUN and type(obj["image"]) is str
            and re.fullmatch(r"[1-9][0-9]{5,15} [0-9a-f]{40} [0-9a-f]{64} [1-9][0-9]{8,9}",obj["image"])
            and int(obj["image"].split()[0])>52546966744,"request")
    return obj


def checked(report, commit):
    require(report["app"] == APP and report["schema"] == "ming.daily-pins.static.v1"
            and report["stage"] == "inspected" and report["static_only"] is report["pair_static_verified"] is True
            and report["installed"] is report["upgrade_tested"] is report["release_approved"] is report["launched"] is False
            and report["new_application_count"] == 0 and report["source_commit"] == commit
            and report["license"]["interactive_terms_acceptance_performed"] is False
            and report["license"]["redistribution_allowed_by_review"] is False
            and len(report["versions"]) == len(report["github"]) == 2 and "failure" not in report, "receipt")
    for stage,row,source in zip(("new","old"),report["versions"],report["github"]):
        label,version,asset,size,sha,length = PINS[stage]
        require(row["label"] == label and row["version"] == source["tag"] == "v" + version
                and row["size"] == source["size"] == size and row["sha256"] == source["sha256"] == sha
                and source["asset_id"] == asset and source["publisher_release_digest_verified"] is True
                and source["independent_signature_verified"] is False and row["metadata_read"] is row["download_verified"] is True
                and "failure" not in row and "inspection_failure" not in row, "asset")
        license_info = source["source_license"]
        require(license_info["declared"] == "AGPL-3.0" and license_info["sha256"] == LICENSE
                and license_info["url"] == f"https://raw.githubusercontent.com/siyuan-note/siyuan/v{version}/LICENSE"
                and license_info["complete_binary_licensing_verified"] is False,"license")
        fields = row["control_fields"]
        require(fields["Package"]==APP and fields["Architecture"]=="amd64" and fields["Version"]==version
                and not any(fields[k] for k in ("Pre-Depends","Breaks","Replaces","Conflicts")), "package")
        detail = row["inspection"]
        require(detail["primary_entry_passed"] is True and detail["primary_desktop_ids"] == [DESKTOP]
                and not detail["primary_entry_failures"] and not detail["sensitive_paths"]
                and all(detail[k] == 0 for k in ("special_mode_files","nonroot_regular_files","nonroot_executables",
                    "nonroot_writable_root_executables","small_wrapper_scripts_read")), "payload")
        entry, = detail["launchers"]
        require(entry["entry"]==DESKTOP and "/"+entry["path"]==ENTRY and entry["type"]=="Application"
                and entry["regular"] is entry["root_owned"] is True and entry["sha256"]==DESKTOP_SHA
                and all(entry[k] is False for k in ("no_display","hidden","writable_by_nonroot","sandbox_disable_in_exec"))
                and entry["target"] == dict(resolved_path=EXECUTABLE,bytes=length,root_owned=True,mode="0o755",
                                             script_features=[],script_sha256=None),"desktop")
        scripts = detail["maintainer_scripts"]
        require({k:v["sha256"] for k,v in scripts.items()}==SCRIPTS
                and all(v["mode"]=="0o755" for v in scripts.values()), "scripts")
        require(any(i["path"]=="opt/SiYuan/LICENSE" and i["sha256"]==LICENSE
                    for i in detail["license_evidence"]["file_hashes"]), "binary-license")
    return report


def reference(path):
    report = read(path)
    require(digest(path)==REPORT_SHA,"prior-sha")
    return checked(report,SOURCE)


def command_allowed(value):
    # Normalize only for comparison. Gio still receives the actual installed
    # desktop, never a reconstructed command or a caller-supplied argument.
    try:
        tokens = shlex.split(value)
    except ValueError:
        return False
    return bool(tokens and tokens[0]==EXECUTABLE and len(tokens)<=2
                and (len(tokens)==1 or tokens[1] in ("%U","%u","%F","%f")))


def valid_plan(plan):
    require(plan["app"]==plan["package"]==APP and plan["desktop"]==DESKTOP and plan["executable"]==EXECUTABLE
            and command_allowed(plan["command"]) and plan["legacy"] is False
            and SHA.fullmatch(plan["iso_sha256"]) and re.fullmatch("[0-9a-f]{40}", plan["commit"]), "plan")
    for stage,(_,version,_,size,sha,length) in PINS.items():
        row = plan[stage]
        require((row["version"],row["size"],row["sha256"])==(version,size,sha),"plan-package")
        for key,path in (("desktop",ENTRY),("program",EXECUTABLE),("helper",HELPER)):
            item = row["payload"][key]
            require(item["path"]==path and item["regular"] is True and SHA.fullmatch(item["sha256"])
                    and type(item["bytes"]) is int and item["bytes"]>0, "plan-payload")
            if key=="desktop":
                require(item["sha256"]==DESKTOP_SHA and item["mode"]=="0o644", "plan-desktop")
            else:
                require(item["mode"]=="0o755" and item["elf"] is True, "plan-elf")
        require(row["payload"]["program"]["bytes"]==length, "plan-length")
    return plan


def expected_steps(phase):
    require(phase in PHASES)
    # domestic_probe compares the QMP event prefix with a list.
    return list(OPEN if phase in ("first","reopen") else ACTION)


if __name__=="__main__":
    import sys
    try:
        if sys.argv[1:]==["select"]:
            print("image="+request(HERE/"request.json")["image"])
        elif len(sys.argv)==3 and sys.argv[1]=="prior":
            reference(Path(sys.argv[2]))
        else:
            raise ValueError()
    except Exception:
        raise SystemExit("Invalid SiYuan review identity") from None
