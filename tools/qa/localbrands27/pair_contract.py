"""Exact offline pair policy. No catalog or publisher approval."""
import hashlib
import json
from pathlib import Path
import re
import sys

HERE = Path(__file__).resolve().parent
IMAGE = ("52569625288 092539f6a3904f67ba675ebd07f9fc729505e098 "
         "2249a3cb7b83e3553c7a62168330b3ee394f542722c0df8d0a7fcb85f747810b 1873037312")
DIAGNOSTIC_IMAGE = ("52705658964 9ac702534789b43df026bdfd795d641937119ece "
                    "4a81707150bd1bf7bc34e5443f032d444dea5ca78ab7507d1c327abd212072b6 1882411008")
EXACT_RELEASE = "52952548523 5669ed59e2f33d0004cc076e3dfb1892e824be9c 74a9bfc511672c4a1f457c110466296eb2d8fb400d71764c163d816ff2652d0a 1860415488"
RUN = 52579111441
APPS = {"115life": ("life115.desktop", "/opt/115life/Life115", "115生活"),
        "wolai": ("wolai.desktop", "/opt/wolai/wolai", "我来")}
PHASES = ("old","first","new","reopen","remove")
SUFFIX = {"old":"-previous", "new":""}
ROOTS = {"115life":("libwebkit2gtk-4.1-0",)}
CONFIG = ("Preferences","Local State","Secure Preferences","config.json","settings.json")
NAMES = {"115life":("115life","life115","115","115生活"),"wolai":("wolai",)}


def require(condition, label="scope"):
    if not condition:
        raise ValueError(label)


def read(path):
    require(path.is_file() and path.resolve()==path and 0<path.stat().st_size<131072)
    return json.loads(path.read_bytes())


def digest(path):
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda:f.read(1024**2),b""):
            h.update(block)
    return h.hexdigest()


PINS = read(HERE/"pins.json")
STATIC = read(HERE/"guest-pins.json")


def request(path):
    obj=read(path)
    require(type(obj) is dict and set(obj)=={"apps","attempt","image","static_run"}
            and type(obj["static_run"]) is int and obj["static_run"]==RUN
            and type(obj["attempt"]) is int and 1<=obj["attempt"]<=99 and type(obj["apps"]) is list
            and 1<=len(obj["apps"])<=2 and all(app in APPS for app in obj["apps"])
            and len(obj["apps"])==len(set(obj["apps"]))
            and (obj["image"]==IMAGE or (obj["image"] in (DIAGNOSTIC_IMAGE,EXACT_RELEASE) and obj["apps"]==["115life"])))
    return obj


def bind(app):
    global APP, DESKTOP, ENTRY, EXECUTABLE, LABEL, HELPER, ALIAS, POLICY, REMOVE
    require(app in APPS)
    APP=app
    DESKTOP,EXECUTABLE,LABEL=APPS[app]
    ENTRY="/usr/share/applications/"+DESKTOP
    HELPER=str(Path(EXECUTABLE).parent/"chrome-sandbox")
    ALIAS="/usr/bin/"+app
    POLICY="/etc/apparmor.d/"+app
    REMOVE=("/usr/bin/apt-get","-y","--no-auto-remove","--no-download",
            "-o","Dpkg::Use-Pty=0","remove",app)


def expected_steps(phase):
    require(phase in PHASES)
    return (["session","launched","done"] if phase in ("first","reopen")
            else ["session","review","authorization","transaction","done"])


def command_allowed(cmd):
    return cmd == ('"'+EXECUTABLE+'" %U' if APP=="115life" else EXECUTABLE+" %U")


def check_static(app, path):
    pin, record = PINS[app], STATIC[app]
    row = read(path)
    require(digest(path)==record["static_sha256"] and row["schema"]=="ming.localbrands.static.v1"
            and row["app"]==app and row["stage"]=="inspected" and row["bytes"]==pin["bytes"]
            and row["archive_sha256"]==pin["sha256"] and row["prior_sha256"]==pin["report_sha256"]
            and row["prior_run"]==pin["run"] and row["static_only"] is row["project_pin_checked"] is True
            and row["manual_review_required"] is row["field_identity_checked"] is True
            and all(row[k] is False for k in ("publisher_signature_verified","vm_admitted","installed",
                "executed","terms_accepted","release_approved","redistribution_approved")), "receipt")
    payload=row["payload"]
    primary=row["supplemental"]["entries"]["primary"]
    require(not payload["protected_entries"] and not row["supplemental"]["extra_startup"]
            and not row["control"]["extra_review_items"] and set(payload["selected"])==set(record["files"])
            and all(v==int(k=="desktop_entries") for k,v in payload["counts"].items())
            and primary["exec_count"]==primary["main_command_refs"]==1 and not primary["other_commands"]
            and primary["exact_quoted_entry"] is app.startswith("115life")
            and not {"sandbox_disable","unsupported_sandbox"} & primary["signals"].keys()
            and {k:v["sha256"] for k,v in row["control"]["scripts"].items()}==record["scripts"], "metadata")
    for role, entry in payload["selected"].items():
        require(entry["uid_root"] and entry["gid_root"] and not any(entry[k] for k in
                ("unsafe_parents","parents_unlisted","group_writable","world_writable","special"))
                and all(entry[k]==v for k,v in record["files"][role].items()), "unsafe-entry")
        if role=="desktop":
            require(entry["standard_location"] and (entry["exact_visible_entry"] or primary["exact_quoted_entry"]))
        else:
            elf=entry["elf"]
            require(entry["executable_by_user"] and elf["amd64"] and elf["executable"]
                    and elf["interpreter"]=="standard" and elf["executable_stack"] is False
                    and not elf["writable_executable_segments"], "elf")


def plan(app, image=IMAGE):
    require(image==IMAGE or (image in (DIAGNOSTIC_IMAGE,EXACT_RELEASE) and app=="115life"), "image")
    bind(app)
    require(STATIC[app+"-previous"]["scripts"]==STATIC[app]["scripts"])
    data=dict(app=app, package=app, desktop=DESKTOP, executable=EXECUTABLE, legacy=False,
              command=('"'+EXECUTABLE+'"' if app=="115life" else EXECUTABLE)+" %U",
              commit=image.split()[1], iso_sha256=image.split()[2])
    names={"program":EXECUTABLE,"desktop":ENTRY,"sandbox":HELPER}
    for stage, suffix in SUFFIX.items():
        pin=PINS[app+suffix]
        files={k:dict(meta,path=names[k],regular=True) for k,meta in STATIC[app+suffix]["files"].items()}
        if app=="wolai":
            files["helper"]=files.pop("sandbox")
        data[stage]=dict(version=pin["version"],size=pin["bytes"],sha256=pin["sha256"],payload=files)
    return data


# Both reviewed archives contain this exact absolute spelling (52661739440).
# Do not normalize other paths or traverse another alias.
LIFE_TARGETS={"absolute":"/opt/115life/Life115"}


def life_aliases(records):
    require(type(records) is dict and set(records)==set(SUFFIX), "alias-record")
    shapes={}
    for stage,suffix in SUFFIX.items():
        name="115life"+suffix
        row=records[stage]
        require(row["shape"] in LIFE_TARGETS and row==dict(
            shape=row["shape"], package_sha256=PINS[name]["sha256"],
            program_sha256=STATIC[name]["files"]["program"]["sha256"],
            direct=True,root_link=True,secure_parents=True,helper_absent=True,
            desktop_shadows_absent=True), "alias-record")
        shapes[stage]=row["shape"]
    return shapes


def valid_plan(value):
    image=next((pin for pin in (DIAGNOSTIC_IMAGE,EXACT_RELEASE)
                if value.get("commit")==pin.split()[1]),IMAGE)
    expected=plan(APP, image)
    if APP=="115life":
        aliases=value.get("archive_aliases")
        require(type(aliases) is dict and set(aliases)==set(SUFFIX)
                and all(v in LIFE_TARGETS for v in aliases.values()),"alias-record")
        expected["archive_aliases"]=aliases
    require({k:v for k,v in value.items() if k!="dependencies"}==expected, "changed-plan")
    deps=value.get("dependencies",[])
    require(type(deps) is list and len(deps)<=64 and (bool(deps)==(APP in ROOTS)), "dependencies")
    names=set()
    for row in deps:
        name=row["package"]
        require(re.fullmatch(r"[a-z0-9][a-z0-9+.-]+",name) and name not in names and name!=APP
                and re.fullmatch(r"[A-Za-z0-9:.+~-]+",row["version"]) and row["architecture"] in ("all","amd64")
                and row["file"]==name+"_"+row["version"].replace(":","%3a")+"_"+row["architecture"]+".deb"
                and re.fullmatch("[0-9a-f]{64}",row["sha256"]) and type(row["size"]) is int and row["size"]>0)
        names.add(name)
    require(set(ROOTS.get(APP,()))<=names and sum(r["size"] for r in deps)<=180*1024**2)
    return value


if __name__=="__main__":
    value=request(HERE/"guest-request")
    require(sys.argv[1:]==["select"])
    print("apps="+json.dumps(value["apps"]))
    print("image="+value["image"])
