"""No Store fixtures or mirrors. Only the old release can enter an upgrade guest."""
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile

HERE=Path(__file__).resolve().parent
sys.path[:0]=[str(HERE),str(HERE.parent/"desktop-pairs27"),str(HERE.parent/"daily27")]
import tx
from tx import require
import catalog
import review


def selection(app,mode):
    req=tx.request()
    require(dict(app=app,mode=mode,run=tx.PINS[app]["static_run"],commit=tx.PINS[app]["commit"]) in tx.cases(req))
    return req


def attest(app,mode,folder):
    review.require_runner()
    selection(app,mode)
    original=tx.original(app,folder/"prior/report.json")
    require(original["pair_pin"]==catalog.digest(catalog.releases(app)))
    for i,row in enumerate(catalog.releases(app)):
        require(all(original["versions"][i][k]==v for k,v in row.items()))
        review.github(app,i)
    with (folder/"metadata.json").open("x") as handle:
        json.dump(dict(app=app,mode=mode,prior=tx.REVIEWS[app],commit=os.environ["GITHUB_SHA"]),handle)


def receive(app,mode,folder):
    review.require_runner()
    selection(app,mode)
    require(tx.read(folder/"metadata.json")==dict(app=app,mode=mode,prior=tx.REVIEWS[app],commit=os.environ["GITHUB_SHA"]))
    versions=[dict(row) for row in catalog.releases(app)]
    review.public_inputs(app,folder/"packets",versions)
    require(all(v["bytes_verified"] and v["source_text_verified"] for v in versions))


def inspect(app,mode,folder):
    require(Path("/.dockerenv").is_file() and set(os.listdir("/sys/class/net"))=={"lo"}
            and sys.flags.isolated and os.getuid()!=0)
    selection(app,mode)
    import archive_review
    import pins_inspect
    original=tx.original(app,folder/"prior/report.json")
    for stage,label,lock in zip(("new","old"),catalog.LABELS,catalog.releases(app)):
        path=folder/"packets"/(label+".deb")
        result=archive_review.inspect_archive(pins_inspect,path,lock)
        tx.inventory_check(app,stage,result)
        expected=tx.PINS[app][stage]["fields"]
        fields=pins_inspect.package_fields(path)
        require(all(fields[k]==v for k,v in expected.items()) and not fields.get("Pre-Depends"))
    require(original["pair_pin"]==catalog.digest(catalog.releases(app)))
    print(json.dumps(dict(app=app,mode=mode,prior=tx.REVIEWS[app],static_rechecked=True,
                          approved_for_release=False,installed=False)))


def pack(app,mode,folder):
    review.require_runner()
    selection(app,mode)
    require(tx.read(folder/"pair.json")==dict(app=app,mode=mode,prior=tx.REVIEWS[app],
            static_rechecked=True,approved_for_release=False,installed=False))
    media=folder/"source.iso"
    require(not os.path.lexists(media))
    with tempfile.TemporaryDirectory(dir=folder) as tmp:
        if mode=="upgrade":
            path=folder/"packets/previous.deb"
            require(path.resolve()==path and path.is_file() and tx.digest(path)==tx.PINS[app]["old"]["sha256"])
            target="old.deb="+str(path)
        else:
            path=Path(tmp)/"empty.txt"
            path.write_bytes(tx.FRESH_TOKEN)
            target="empty.txt="+str(path)
        subprocess.run(["genisoimage","-quiet","-r","-V","MINGDOM27","-o",str(media),"-graft-points",target],
                       check=True,timeout=90)
    with (folder/"media.sha256").open("x") as out:
        out.write(tx.digest(media)+"\n")


def dependencies(app):
    require(app in tx.PINS and Path("/.dockerenv").is_file() and os.getuid()!=0 and sys.flags.isolated)
    deps=runpy.run_path(str(HERE.parent/"domestic27/dependencies.py"))
    packages=deps["inventory"](Path("/input/status").read_bytes())
    require(tx.PINS[app]["package"] not in packages)
    roots=tuple(k for k in tx.PINS[app]["roots"] if k not in packages)
    if roots:
        deps["TARGETS"][app]=roots
        deps["fetch"](app)
    else:
        with Path("/output/already-present.json").open("x") as stream:
            json.dump(dict(app=app,baseline=deps["fingerprint"](packages),iso=Path("/input/iso").read_text()),stream)


if __name__=="__main__":
    try:
        if len(sys.argv)==3 and sys.argv[1]=="dependencies":
            dependencies(sys.argv[2])
        else:
            operation,app,mode,path=sys.argv[1:]
            {"attest":attest,"receive":receive,"inspect":inspect,"pack":pack}[operation](app,mode,Path(path))
    except Exception as exc:
        print("Store review blocked",type(exc).__name__,file=sys.stderr)
        raise SystemExit(1) from None
