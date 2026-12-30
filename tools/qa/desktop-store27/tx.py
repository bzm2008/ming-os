"""Explicit, release-held Store VM cases. No URL, package, command or dependency input from the request."""
import hashlib
import json
from pathlib import Path
import re

HERE=Path(__file__).resolve().parent
HOSTS=("github.com","release-assets.githubusercontent.com")
MEDIA={"BRANCH":"refs/heads/codex/ming-os-27-release"}
MODES=("upgrade","fresh")
ACTION={"upgrade":"update","fresh":"install"}


def require(value,reason="scope"):
    if not value:
        raise RuntimeError(reason)


def read(path):
    def unique(items):
        obj=dict(items)
        require(len(obj)==len(items),"duplicate-key")
        return obj
    require(path.is_file() and path.resolve()==path and 0<path.stat().st_size<256*1024,"input")
    return json.loads(path.read_bytes(),object_pairs_hook=unique)


def digest(path):
    with path.open("rb") as f:
        h=hashlib.sha256()
        for block in iter(lambda:f.read(1024**2),b""):
            h.update(block)
        return h.hexdigest()


PINS=read(HERE/"pins.json")
TITLES={app:p["title"] for app,p in PINS.items()}
REVIEWS={app:p["review_sha256"] for app,p in PINS.items()}
FRESH_TOKEN=b"Ming 27 - no vendor DEB on this medium\n"


# The opt-in control changes one QA launch, never a publisher or Store asset.
EXPERIMENT="explicit_context_experiment"
IMAGE08=("52569625288 092539f6a3904f67ba675ebd07f9fc729505e098 "
         "2249a3cb7b83e3553c7a62168330b3ee394f542722c0df8d0a7fcb85f747810b 1873037312")
BUILD08="2700-release-092539f6a390-20261229T165910Z"
# Canonical pins.json row hashes bind both DEBs, desktop ID, Exec, ELF and prior evidence.
CONTEXT_PINS={
    "inknote":"0c69e9f90544ddaf50e317a8647bfc3ecfadc97c02b7c2f7db92efaa0fa09ab9",
    "noteboard":"fee1c9fe7f01fb79defb3bfba7058ceaa23851b8099b123f0022fddaf37baa25",
}
WEBKIT08=dict(package="libwebkit2gtk-4.1-0",version="2.54.5-1~deb13u1",architecture="amd64",
              size=24918728,sha256="cebf15fb2299def2c6e6acc3314b73ca5b34d4fa411c5563d0fde5c6e0dab68f")


def context_scope(app,mode,commit):
    require(app in CONTEXT_PINS and mode=="fresh" and commit==IMAGE08.split()[1],"context-scope")
    identity=hashlib.sha256(json.dumps(PINS[app],sort_keys=True,separators=(",",":")).encode()).hexdigest()
    require(identity==CONTEXT_PINS[app],"context-scope")


def context_dependency(data):
    items=[r for r in data.get("dependencies",[]) if r.get("package")==WEBKIT08["package"]]
    require(len(items)==1 and all(items[0].get(k)==v for k,v in WEBKIT08.items()),"context-runtime")


# Single-image GTK quit observation, separate from normal window-close evidence.
GTK_QUIT="desktop_gtk_quit"
QUIT_IMAGE=("52710716424 84ad76c9fafe1da13b44617e6963f26f17b89466 "
         "d0d65b5b961a19419282bca0a771155283082fa421ca928f4311609d4bc13d44 1882224640")
QUIT_BUILD="2700-release-84ad76c9fafe-20261230T082013Z"
QUIT_PINS={
    "note-gen":"dac33c560c301c5b08bbed72cef188cc2997a9d26909b41f317b51c9b5f0aab1",
    "vibe":"8858c795294675ebb545582fe1249c845ac9975b1e9a7693fc04f27536a685b4",
}


def quit_scope(app,mode,commit):
    require(app in QUIT_PINS and mode in MODES and commit==QUIT_IMAGE.split()[1],"quit-scope")
    identity=hashlib.sha256(json.dumps(PINS[app],sort_keys=True,separators=(",",":")).encode()).hexdigest()
    require(identity==QUIT_PINS[app],"quit-scope")


def request(path=HERE/"request.json"):
    data=read(path)
    require(set(data)-{EXPERIMENT,GTK_QUIT}=={"apps","mode","image","attempt"} and type(data["apps"]) is list
            and 1<=len(data["apps"])<=2 and all(a in PINS for a in data["apps"])
            and len(set(data["apps"]))==len(data["apps"]) and data["mode"] in (*MODES,"both")
            and type(data["attempt"]) is int and 1<=data["attempt"]<=99 and type(data["image"]) is str
            and re.fullmatch(r"[1-9][0-9]{5,15} [a-f0-9]{40} [a-f0-9]{64} [1-9][0-9]{8,9}", data["image"])
            and int(data["image"].split()[0])>52554587805,"selection")
    if GTK_QUIT in data:
        require(data[GTK_QUIT] is True and EXPERIMENT not in data and data["image"]==QUIT_IMAGE,"quit-scope")
        for app in data["apps"]:
            for mode in MODES if data["mode"]=="both" else (data["mode"],):
                quit_scope(app,mode,data["image"].split()[1])
    if EXPERIMENT in data:
        require(data[EXPERIMENT] is True and len(data["apps"])==1 and data["image"]==IMAGE08,"context-scope")
        context_scope(data["apps"][0],data["mode"],data["image"].split()[1])
    return data


def cases(value):
    return [dict(app=app,mode=mode,run=PINS[app]["static_run"],commit=PINS[app]["commit"])
            for app in value["apps"] for mode in MODES if value["mode"] in (mode,"both")]


def steps(mode):
    require(mode in MODES)
    out={}
    if mode=="upgrade":
        out["old"]=("session","review","authorization","transaction","launched","done")
    out.update(cancel=("session","card","cancelled","done"),
               new=("session","updates" if mode=="upgrade" else "search","card","review","authorization",
                    "claimed","downloaded","transaction","done"),
               reopen=("session","launched","done"),remove=("session","review","authorization","transaction","done"))
    return out


def declared(app,stage):
    # This is a deliberately tiny grammar, not a resolver. Future versions
    # with new expressions require another control-file review.
    fields=PINS[app][stage]["fields"]
    groups=tuple(tuple(v.strip() for v in group.split("|")) for group in fields["Depends"].split(","))
    require(all(re.fullmatch("[a-z0-9][a-z0-9+.-]{1,127}",name) for group in groups for name in group)
            and all(len(group)==1 or group==("libssl3t64","libssl3") for group in groups),"dependency-expression")
    return groups


def roots(app,mode,installed):
    require(app in PINS and mode in MODES)
    stage="old" if mode=="upgrade" else "new"
    pinned=tuple(PINS[app]["roots"])+(tuple(PINS[app].get("previous_only",())) if mode=="upgrade" else ())
    providers={"libappindicator3-1":"libayatana-appindicator3-1","libgtk-3-0":"libgtk-3-0t64"}
    declared_roots={providers.get(group[0],group[0]) for group in declared(app,stage)}
    require(len(pinned)==len(set(pinned)) and set(pinned)|{"libgtk-3-0t64"}==declared_roots
            and "libgtk-3-0t64" in installed,"dependency-roots")
    return tuple(k for k in pinned if k not in installed)


def plan(app,mode,commit,*,experiment=False,gtk_quit=False):
    require(app in PINS and mode in MODES and re.fullmatch("[a-f0-9]{40}",commit),"case")
    pin=PINS[app]
    obj=dict(app=app,mode=mode,commit=commit,legacy=False,url=pin["new"]["url"],
             **{k:pin[k] for k in ("package","desktop","executable","command")})
    for stage in ("old","new"):
        row=pin[stage]
        obj[stage]=dict(version=row["fields"]["Version"],sha256=row["sha256"],size=row["size"],
                        installed_bytes=int(row["fields"]["Installed-Size"])*1024,
                        payload=dict(
                        desktop=dict(regular=True,path="/usr/share/applications/"+pin["desktop"],sha256=row["desktop_sha256"]),
                        program=dict(regular=True,path=pin["executable"],sha256=row["elf_sha256"])))
    if gtk_quit is not False:
        require(gtk_quit is True and experiment is False,"quit-scope")
        quit_scope(app,mode,commit)
        obj.update(desktop_gtk_quit=True,quit_image=QUIT_IMAGE)
    if experiment is not False:
        require(experiment is True,"context-scope")
        context_scope(app,mode,commit)
        obj[EXPERIMENT]=True
        obj["context_image"]=IMAGE08
    return obj


def validate(plan_data):
    expected=plan(plan_data["app"],plan_data["mode"],plan_data["commit"],
                  experiment=plan_data.get(EXPERIMENT,False),gtk_quit=plan_data.get(GTK_QUIT,False))
    if expected.get(EXPERIMENT):
        context_dependency(plan_data)
    require(all(plan_data[k]==value for k,value in expected.items())
            and not set(plan_data)-set(expected)-{"dependencies"},"plan")
    return plan_data


def inventory_check(app,stage,record):
    pin=PINS[app]
    lock=pin[stage]
    require(record["package"]==pin["package"] and record["version"]==lock["fields"]["Version"]
            and record["architecture"]=="amd64" and record["identity_matches"] is True
            and record["desktop_count"]==1 and not any(record[k] for k in (
                "sensitive_paths","extra_protected_entries","links_to_system","nonroot_files","nonroot_executables",
                "setid_files","writable_root_executables","unsafe_directories","capabilities","skipped_wrappers",
                "maintainers","risky_maintenance_signals","pre_depends_declared","replaces_declared","conflicts_declared")),
            "unexpected-control")
    item,=record["visible_entries"]
    hop,=item["hops"]
    target=item["target"]
    require(item["verified_elf"] is True and item["desktop"]==pin["desktop"]
            and item["desktop_path"]=="/usr/share/applications/"+pin["desktop"]
            and item["desktop_sha256"]==lock["desktop_sha256"] and item["desktop_mode"]=="0o644"
            and item["command_sha256"]==hashlib.sha256(pin["command"].encode()).hexdigest()
            and not any(item[k] for k in ("writable","sandbox_disable","ambiguous","alternate_commands",
                       "arguments_review_needed","dbus_activation","try_exec_differs"))
            and item["root_owned"] is True and hop["path"]==pin["executable"] and hop["root"] is True
            and not hop["writable"] and not hop["link"] and target["kind"]=="elf" and target["elf"]["executable"] is True
            and hop["mode"]==target["mode"]=="0o755" and target["sha256"]==lock["elf_sha256"]
            and target["bytes"]==lock["elf_bytes"] and all(not p["unsafe"] and p["unlisted"]<=1
                for p in (hop["parents"],item["parents"])),"unexpected-launcher")


def original(app,path):
    require(app in PINS and digest(path)==REVIEWS[app],"review-hash")
    data=read(path)
    require(data["app"]==app and data["stage"]=="inspected" and data["source_commit"]==PINS[app]["commit"]
            and data["pair_scanned"] is data["pair_identity_verified"] is data["launcher_pair_verified"] is True
            and not data["installed"] and not data["launched"] and not data["release_approved"]
            and data["manual_review_required"] is data["release_hold"] is True
            and len(data["versions"])==2,"prior")
    for stage,item in zip(("new","old"),data["versions"]):
        row=PINS[app][stage]
        require(item["url"]==row["url"] and item["sha256"]==row["sha256"] and item["bytes"]==row["size"]
                and item["release_metadata_verified"] is item["bytes_verified"] is item["source_text_verified"] is True,
                "source")
        inventory_check(app,stage,item["inventory"])
    return data


if __name__=="__main__":
    import sys
    try:
        if sys.argv[1:]==["select"]:
            req=request()
            print("matrix="+json.dumps(cases(req),separators=(",",":")))
            print("image="+req["image"])
        elif len(sys.argv)==4 and sys.argv[1]=="prior":
            original(sys.argv[2],Path(sys.argv[3]))
        else:
            raise ValueError()
    except Exception:
        raise SystemExit("Static receipt or selection refused") from None
