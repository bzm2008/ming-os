"""Build the candidate admission set from locally retained, verified Actions receipts."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import runpy
import subprocess
import sys
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
from aggregate import aggregate, classify
from plan import ROOT, BASELINE

gate = runpy.run_path(str(ROOT / 'tools/iso27/reviewed-catalog.py'))
CAT = "assets/ming-store-catalog/debian-apt.json"


def require(value, label):
    if not value:
        raise ValueError(label)


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def receipt(root, info):
    folder = root/str(info["run_id"])
    summary = Path(info["summary"])
    require(summary.parent.parent==folder and summary.name=="summary.json","unexpected summary path")
    name = summary.parent.name
    require(re.fullmatch("catalog-release27-[0-9]+-[24]g(-history|-native-history)?",name), "unexpected artifact")
    run = json.loads((folder/"run.json").read_bytes())
    require(run["head_repository"]["full_name"]=="bzm2008/ming-os"
            and run["head_branch"]=="codex/ming-os-27-release"
            and run["path"]==".github/workflows/ming-27-release-catalog.yml"
            and run["id"]==info["run_id"], "unrecognized producer")
    ref, = [row for row in json.loads((folder/"artifacts.json").read_bytes())["artifacts"] if row["name"]==name]
    archive = folder/(name+".zip")
    require(archive.is_file() and not archive.is_symlink() and archive.stat().st_size==ref["size_in_bytes"]
            and ref["workflow_run"]["head_sha"]==run["head_sha"]
            and ref["workflow_run"]["id"]==run["id"],"unbound producer output")
    signature = sha(archive.read_bytes())
    require("sha256:"+signature==ref["digest"],"archive digest")
    with zipfile.ZipFile(archive) as z:
        require(z.namelist().count("summary.json")==1,"ambiguous summary")
        raw = z.read("summary.json")
    require(raw==summary.read_bytes(),"altered evidence")
    data = json.loads(raw)
    require(data["plan"]["baseline"]==BASELINE and data["plan"]["mode"]==info["mode"]
            and data["plan"].get("toolkit_scale_percent",100)==100,"wrong lifecycle scope")
    return data, dict(run=run["id"],qa_commit=run["head_sha"],artifact=name,
                      zip_sha256=signature,summary_sha256=sha(raw))


def generate(root):
    index = aggregate([root])
    require(index["attempted_identity_count"]==index["candidate_count"],"untried catalog candidates")
    candidates = {row["package"]:row for row in index["results"]}
    old = json.loads(subprocess.check_output(["git","show",BASELINE+":"+CAT],cwd=ROOT))
    current = json.loads((ROOT/CAT).read_bytes())
    prior = [item for item in current["applications"] if item.get("catalog_round")!="27-release"]
    require(prior==old["applications"],"unexpected change to prior catalog")
    result = dict(schema="ming.release.software.v1",baseline=BASELINE,
                  legacy_sha256=gate["digest"](prior),channels={},held=[])
    cache = {}
    for item in current["applications"]:
        if item.get("catalog_round")!="27-release":
            continue
        pkg=item["package_name"]
        row=candidates[pkg]
        if not row["new_debian_channel_verified"] or row["later_direct_lifecycle_failure"]:
            result["held"].append(pkg)
            continue
        records = [log for log in row["evidence"] if log["current_version"]==row["latest_observed_current_version"]
                   and (log["current_direct_lifecycle_passed"] or log["historical_full_upgrade_passed"])]
        chosen = max(records, key=lambda r:(bool(r["historical_full_upgrade_passed"]), r["run_id"]))
        data, record = receipt(root,chosen)
        commit = record["qa_commit"]
        if commit not in cache:
            snap = json.loads(subprocess.check_output(["git","show",commit+":"+CAT],cwd=ROOT))
            cache[commit] = {i["package_name"]:i for i in snap["applications"]}
        require(cache[commit][pkg]==item, "retest changed listing "+pkg)
        saved, = [r for r in data["results"] if r["package"]==pkg]
        detail=classify(saved,chosen["mode"])
        require((detail["current_direct_lifecycle_passed"] or detail["historical_full_upgrade_passed"])
                and saved.get("channel_lifecycle_passed") is True,"incomplete app "+pkg)
        candidate=saved["steps"]["update"]["candidate"]
        require(candidate["version"]==chosen["current_version"] and candidate["source"]==item["source_package"]
                and candidate["architecture"] in ("all","amd64"),"changed package "+pkg)
        require(any(o["trusted"] and o["origin"]=="Debian" and o["component"]=="main"
                    for o in candidate["origins"]),"unsigned origin")
        installed=saved["steps"]["update" if detail["backend_update_verified"] else "install"]["download"]
        require(installed["sha256"]==candidate["sha256"] and installed["bytes"]==candidate["download_bytes"],
                "unverified bytes "+pkg)
        result["channels"][pkg]=dict(record,id=item["app_id"],desktop=item["desktop_ids"],
            source=candidate["source"],version=candidate["version"],old_version=detail["old_version"],
            deb_sha256=candidate["sha256"],item_sha256=gate["digest"](item),
            new_identity=row["new_software_identity_verified"],priority=row["audience_review"]["priority"],
            historical_upgrade=detail["historical_full_upgrade_passed"])
    identities = [row for row in result["channels"].values() if row["new_identity"]]
    result.update(new_identities=len(identities),full_upgrades=sum(i["historical_upgrade"] for i in identities),
                  priority_identities=sum(i["priority"] for i in identities))
    gate["project"](current, result)
    return result


if __name__=="__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("root",type=Path)
    parser.add_argument("--output",type=Path,required=True)
    args=parser.parse_args()
    result=generate(args.root.resolve(strict=True))
    with args.output.open("x") as file:
        json.dump(result,file,sort_keys=True,indent=2)
        file.write("\n")
    print(len(result["channels"]),result["new_identities"],result["priority_identities"],result["full_upgrades"])
