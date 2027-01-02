"""Build a small cross-job identity review. Never trust an individual job as an admission."""
import json
from pathlib import Path
import re
import sys

HERE=Path(__file__).resolve().parent
sys.path.insert(0,str(HERE))
import catalog as policy
from catalog import require


def identity_keys(record):
    identities=set()
    for version in record["versions"]:
        payload=version["inventory"]
        pkg=payload["package"]
        require(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9+.-]{0,127}",pkg),"package")
        identities.add("pkg/"+policy.normalized(pkg))
        for entry in payload["visible_entries"]:
            desktop=entry["desktop"]
            require(desktop.endswith(".desktop"),"desktop")
            identities.add("desktop/"+policy.normalized(desktop[:-8]))
            if entry.get("target",{}).get("kind")=="elf":
                sha=entry["target"]["sha256"]
                require(policy.SHA.fullmatch(sha),"elf")
                identities.add("elf/"+sha)
    return identities


def group(inputs,requested,source):
    categories={}
    seen={}
    result=dict(schema="ming.desktop-pairs.group.v1",source_commit=source,
                attempt=requested["attempt"],apps=categories,**policy.BOUNDARY)
    for app in requested["apps"]:
        record=inputs.get(app)
        if not record:
            categories[app]=dict(status="missing-evidence")
            continue
        require(record["schema"]=="ming.desktop-pairs.static.v1" and record["app"]==app
                and record["attempt"]==requested["attempt"] and record["source_commit"]==source
                and record["pair_pin"]==policy.digest(policy.releases(app))
                and all(type(record[k]) is type(v) and record[k]==v for k,v in policy.BOUNDARY.items()),"scope")
        status=record["static_class"]
        require(status in ("existing-channel","noncandidate","localization-hold","conditional",
                           "staged","identity-hold",policy.XOURNAL_HOLD),"status")
        if app in policy.EXTRA:
            require(status in ("conditional","identity-hold","existing-channel","noncandidate")
                    and all(type(record[k]) is type(v) and record[k]==v for k,v in policy.EXTRA_BOUNDARY.items()),
                    "extra-scope")
            if record["stage"]=="inspected":
                require(record.get("inventory_status")==policy.CONDITIONAL
                        and status!="noncandidate" and len(record["versions"])==2
                        and all(v.get(k) is True for v in record["versions"] for k in
                                ("release_metadata_verified","bytes_verified","source_text_verified"))
                        and (status=="conditional" or record.get("pair_static_verified") is False),"conditional")
                if app=="ente-photos":
                    require(all(v.get("paired_tag_license_verified") is True and v.get("paired_license_url")==
                            f"https://raw.githubusercontent.com/ente/ente/photos-desktop-{pin['tag']}/LICENSE"
                            for v,pin in zip(record["versions"],policy.releases(app))),"split-source")
        if app in policy.DOMESTIC:
            require(status in ("conditional","identity-hold","existing-channel","noncandidate")
                    and record.get("review_scope")==policy.DOMESTIC_SCOPE[app]
                    and all(type(record[k]) is type(v) and record[k]==v for k,v in policy.DOMESTIC_BOUNDARY.items()),
                    "domestic-scope")
            if record["stage"]=="inspected":
                require(record.get("inventory_status")==policy.CONDITIONAL
                        and status!="noncandidate" and len(record["versions"])==2
                        and all(v.get(k) is True for v in record["versions"] for k in
                                ("release_metadata_verified","bytes_verified","source_text_verified"))
                        and (status=="conditional" or record.get("pair_static_verified") is False),
                        "domestic-conditional")
        if app=="xournalpp" and record["stage"]=="inspected":
            require(status in (policy.XOURNAL_HOLD,"identity-hold","existing-channel")
                    and record.get("license_review_required") is True
                    and record.get("tag_spdx")=="NOASSERTION" and record.get("repository_spdx")=="GPL-2.0"
                    and record.get("pair_static_verified") is False
                    and all(v.get("source_text_verified") is True and
                            v.get("source_text_evidence")=="GPL-v2-June-1991-text-only" for v in record["versions"]),
                    "license-hold")
        if record["stage"]!="inspected":
            categories[app]=dict(status=status if record["stage"]=="skipped" else "incomplete")
            continue
        require(record.get("pair_scanned") is True and len(record["versions"])==2 and
                all(all(v.get(k)==value for k,value in pin.items()) for v,pin in
                    zip(record["versions"],policy.releases(app))),"pair")
        if record.get("risk_hints") and status in ("staged","conditional"):
            status="risk-review"
        categories[app]={"status":status,"static_verified":record.get("pair_static_verified") is True,
                         "conditional":record.get("inventory_status")==policy.CONDITIONAL,
                         "requires_locale_review":app=="bruno", "requires_license_review":app=="xournalpp",
                         "duplicates":[]}
        if app in policy.DOMESTIC:
            categories[app].update(privacy_review_required=True,review_scope=policy.DOMESTIC_SCOPE[app])
        for key in identity_keys(record):
            seen.setdefault(key,set()).add(app)
    for key,brands in seen.items():
        if len(brands)<2:
            continue
        for app in brands:
            item=categories[app]
            item["status"]="duplicate-identity"
            item["static_verified"]=False
            item["duplicates"]=sorted(set(item["duplicates"]) | (brands-{app}))
    result["all_observed"]=all(item["status"] not in ("incomplete","missing-evidence") for item in categories.values())
    return result


if __name__=="__main__":
    try:
        folder=Path(sys.argv[1])
        source=sys.argv[2]
        require(re.fullmatch("[a-f0-9]{40}",source),"commit")
        request=policy.selected()
        docs={}
        for app in request["apps"]:
            file=folder/("ming27-desktop-pair-"+app)/"report.json"
            if file.is_file():
                docs[app]=policy.read(file)
        print(json.dumps(group(docs,request,source),indent=2))
    except Exception:
        raise SystemExit("Unverified evidence") from None
