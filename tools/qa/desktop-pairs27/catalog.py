"""Read the project's current candidate inventory, never a caller-supplied URL."""
import hashlib
import json
from pathlib import Path
import re
import sys


HERE = Path(__file__).resolve().parent
DAILY = HERE.parent / "daily27"
STORE = HERE.parents[2] / "assets/ming-store-catalog"
CANDIDATES = DAILY / "community-candidates.json"
EXTRA_FILE = DAILY / "extra_candidates.json"
EXTRA_SOURCE = "51b50452f559a23eb0981259efb8da828bde2240"
EXTRA_SHA = "616135a70d802815a63aeae21481339bb9038f27ce1901a65fd084c4f8eeca2c"
EXTRA = {"ente-photos":"ente/photos-desktop", "mattermost":"mattermost/desktop",
         "rocketchat":"RocketChat/Rocket.Chat.Electron", "zulip":"zulip/zulip-desktop",
         "deltachat":"deltachat/deltachat-desktop"}
DOMESTIC_FILE = HERE / "domestic-source11.json"
DOMESTIC_SCHEMA = "ming.catalog.domestic-source-review11.static-pairs.v1"
DOMESTIC_SHA = "fa2baef344c1a2a01176fbe4cd6c832fae45b3e9b66979784fbb57fac0718058"
DOMESTIC = {"piclist":"Kuingsmile/PicList", "ecopaste":"ayangweb/EcoPaste"}
DOMESTIC_SCOPE = {"piclist":"network-and-privacy-hold", "ecopaste":"clipboard-privacy-hold"}
DOMESTIC_BOUNDARY = dict(inventory_sha256=DOMESTIC_SHA,privacy_review_required=True,
                         external_transfer_tested=False,file_server_started=False,image_upload_tested=False,
                         clipboard_access_tested=False,private_data_accessed=False,
                         account_login_tested=False,online_services_tested=False)
EXTRA_BOUNDARY = dict(inventory_source=EXTRA_SOURCE,inventory_sha256=EXTRA_SHA,
                      binary_runtime_locale_verified=False,account_login_tested=False,
                      messages_sent=False,photos_accessed=False,online_services_tested=False,
                      publisher_binary_reproducibility_verified=False)
REQUEST = HERE / "request.json"
REPOSITORIES = {
    **EXTRA,
    **DOMESTIC,
    "note-gen":"codexu/note-gen", "inknote":"likehao19/InkNote",
    "super-productivity":"super-productivity/super-productivity", "bruno":"usebruno/bruno",
    "jitsi-meet":"jitsi/jitsi-meet-electron", "noteboard":"CrazyFigure/NoteBoard",
    "wj-markdown":"nlbwqmz/wj-markdown-editor", "esearch":"xushengfeng/eSearch",
    "deepchat":"ThinkInAIXYZ/deepchat", "appflowy":"AppFlowy-IO/AppFlowy",
    "nextai-translator":"nextai-translator/nextai-translator", "folo":"RSSNext/Folo",
    "handy":"cjpais/Handy", "vibe":"thewh1teagle/vibe",
    "readmd":"Natsummerance/readMD", "xournalpp":"xournalpp/xournalpp",
}
LICENSES = {"GPL-3.0","AGPL-3.0","Apache-2.0","MIT"}
XOURNAL_TEXT_SHA = "f9c375a1be4a41f7b70301dd83c91cb89e41567478859b77eef375a52d782505"
XOURNAL_TAGS = ("v1.3.8","v1.3.7")
XOURNAL_HOLD = "license-text-hold"
CHECK = "official-deb-pair-static-review-candidate"
CONDITIONAL = "conditional-official-deb-pair"
LOCALIZATION = "chinese-localization-review-hold"
LABELS = ("current","previous")
SHA = re.compile("[0-9a-f]{64}")
PACKAGE = re.compile("[a-z0-9][a-z0-9+.-]{1,127}")
RELEASE = re.compile(r"(?:note-gen-v|desktop/v|v)?([0-9]+(?:[.][0-9]+){1,3})")
CATEGORY = {"C04-static","current-release-static","Spark-presentation","prior-domestic27",
            "prior-productivity","prior-daily-brands","prior-publisher-flatpak-review","prior-catalog-review"}
BOUNDARY = dict(static_only=True, manual_review_required=True, release_hold=True, vm_admitted=False,
                installed=False, launched=False, upgrade_tested=False, release_approved=False,
                complete_binary_license_clearance=False, independent_signature_verified=False,
                new_application_count=0)


class Refusal(ValueError):
    pass


def require(ok,code):
    if not ok:
        raise Refusal(code)


def read(path, limit=2*1024**2):
    require(path.is_file() and path.resolve()==path and 0<path.stat().st_size<=limit,"input")
    return json.loads(path.read_bytes())


LOCKS = read(HERE/"locks.json")
LOCK_DIGEST = "e20db1a9a17cecd2c73edeaed317a9c3a3831073eb4d835120946f54b625f823"


def digest(obj):
    return hashlib.sha256(json.dumps(obj,sort_keys=True,separators=(",",":")).encode()).hexdigest()


def numeric(tag):
    hit = RELEASE.fullmatch(tag)
    require(hit, "not-stable")
    return tuple(int(x) for x in hit[1].split("."))


def xournal_text(app,row):
    # A content fingerprint for two specific source documents only. Never
    # convert a NOASSERTION into an inferred SPDX or a binary license.
    return (app=="xournalpp" and row.get("tag") in XOURNAL_TAGS
            and row.get("license_spdx")=="NOASSERTION" and row.get("license_name")=="LICENSE"
            and row.get("license_bytes")==18091 and row.get("license_sha256")==XOURNAL_TEXT_SHA)


def xournal_source_review(row):
    evidence=row.get("source_license_scope_review") or {}
    root="https://github.com/xournalpp/xournalpp"
    return (row.get("repository")=="xournalpp/xournalpp" and row.get("project",{}).get("repo_spdx")=="GPL-2.0"
            and evidence.get("declared")=="GPL-2.0" and evidence.get("tagged_text_sha256_each")==XOURNAL_TEXT_SHA
            and evidence.get("status")=="publisher-declared-standard-license-and-tagged-text"
            and evidence.get("evidence")==[root,*[f"{root}/blob/{tag}/LICENSE" for tag in XOURNAL_TAGS]]
            and tuple(s.get("tag") for s in row["source_licenses"])==XOURNAL_TAGS
            and all(s.get("source_license_spdx")=="NOASSERTION" and s.get("source_license_sha256")==XOURNAL_TEXT_SHA
                    and s.get("document_title")=="GNU GENERAL PUBLIC LICENSE" for s in row["source_licenses"]))


def license_filename(app,tag,name):
    if app=="mattermost":
        return tag in ("v6.4.3","v6.4.2") and name=="LICENSE.txt"
    if app in EXTRA or app in DOMESTIC:
        return name=="LICENSE"
    return name in ("LICENSE","license.md")


def releases(app):
    require(app in REPOSITORIES and set(LOCKS)==set(REPOSITORIES),"unknown-app")
    require(digest(LOCKS)==LOCK_DIGEST,"lock-drift")
    config = LOCKS[app]
    repo = REPOSITORIES[app]
    rows = config["releases"]
    require(config["repository"]==repo and type(rows) is list and len(rows)==2,"pair")
    for row in rows:
        tag,name = row["tag"],row["name"]
        numeric(tag)
        require(len(tag)<100 and type(row["asset_id"]) is type(row["release_id"]) is int
                and row["asset_id"]>0 and row["release_id"]>0 and type(row["bytes"]) is int
                and 0<row["bytes"]<=512*1024**2 and SHA.fullmatch(row["sha256"])
                and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._+-]{1,174}[.]deb",name)
                and re.search(r"(amd64|x86_64|x64)",name,re.I)
                and row["url"]==f"https://github.com/{repo}/releases/download/{tag}/{name}"
                and re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ",row["published_at"]), "object")
        require((xournal_text(app,row) if app=="xournalpp" else row["license_spdx"] in LICENSES)
                and SHA.fullmatch(row["license_sha256"])
                and license_filename(app,tag,row["license_name"]) and type(row["license_bytes"]) is int
                and 0<row["license_bytes"]<=256*1024,"license")
    require(all(rows[0][k]!=rows[1][k] for k in ("tag","release_id","asset_id","sha256","url"))
            and rows[0]["published_at"]>rows[1]["published_at"] and numeric(rows[0]["tag"])>numeric(rows[1]["tag"])
            and rows[0]["license_spdx"]==rows[1]["license_spdx"],"pair-order")
    return rows


def selected(path=REQUEST):
    value=read(path,1024)
    require(type(value) is dict and set(value)=={"apps","attempt"} and type(value["attempt"]) is int
            and 1<=value["attempt"]<=99 and type(value["apps"]) is list and 1<=len(value["apps"])<=4
            and all(type(app) is str and app in REPOSITORIES for app in value["apps"])
            and len(set(value["apps"]))==len(value["apps"]),"request")
    rows=[row for app in value["apps"] for row in releases(app)]
    require(all(len({r[k] for r in rows})==len(rows) for k in ("asset_id","release_id","sha256","url"))
            and len({REPOSITORIES[app].casefold() for app in value["apps"]})==len(value["apps"]),"duplicate-pair")
    return value


def normalized(value):
    return re.sub(r"[^a-z0-9]","",str(value or "").casefold())


def store_matches(app, identities=(), location=STORE):
    names={normalized(v) for v in (app,*LOCKS[app]["aliases"],*identities)}-{""}
    repo="github.com/"+REPOSITORIES[app].casefold()+"/"
    hits=set()
    for source in ("debian-apt","ming-official","vendor-official","wine-official"):
        for item in read(location/(source+".json"),32*1024**2)["applications"]:
            values=[item.get(k) for k in ("app_id","package_name","name")]
            values.extend(str(v).rsplit(".desktop",1)[0] for v in (item.get("desktop_ids") or []))
            if any(normalized(k) in names for k in values) or any(repo in str(item.get(k) or "").casefold()
                    for k in ("download_url","vendor_homepage")):
                hits.add(source)
    return sorted(hits)


def extra_snapshot(path=EXTRA_FILE):
    # The extra manifest is a separate, explicitly reviewed snapshot. No
    # discovery, fallback to community records or fetch from its embedded URLs.
    require(path.resolve()==path and path.is_file() and 0<path.stat().st_size<=2*1024**2,"extra-source")
    raw=path.read_bytes()
    require(hashlib.sha256(raw).hexdigest()==EXTRA_SHA,"extra-snapshot-drift")
    doc=json.loads(raw)
    require({r["app_id"] for r in doc["applications"] if r["candidate_status"]==CONDITIONAL}==set(EXTRA),
            "extra-scope")
    return doc


def domestic_snapshot(path=DOMESTIC_FILE):
    require(path.resolve()==path and path.is_file() and 0<path.stat().st_size<=2*1024**2,"domestic-source")
    raw=path.read_bytes()
    require(hashlib.sha256(raw).hexdigest()==DOMESTIC_SHA,"domestic-snapshot-drift")
    doc=json.loads(raw)
    require(doc.get("schema")==DOMESTIC_SCHEMA
            and len(doc["applications"])==len(DOMESTIC)
            and {r["app_id"] for r in doc["applications"]}==set(DOMESTIC),"domestic-scope")
    return doc


def domestic_eligible(app,doc,row,locks):
    return (digest(doc)==digest(domestic_snapshot()) and row.get("candidate_status")==CONDITIONAL
            and row.get("priority")=="conditional" and row.get("review_scope")==DOMESTIC_SCOPE[app]
            and all(re.fullmatch("[0-9a-f]{40}",s.get("source_commit",""))
                    for s in row["source_licenses"])
            and row.get("project",{}).get("repo_spdx")==locks[0]["license_spdx"])


def extra_eligible(app,row,locks):
    locale=row.get("locale_source_evidence") or {}
    evidence=locale.get("source_paths") or []
    if not (row.get("candidate_status")==CONDITIONAL and row.get("priority")=="conditional"
            and row.get("project",{}).get("repo_spdx")==locks[0]["license_spdx"]
            and row.get("locale_evidence_type")=="two-tagged-mainland-chinese-ui-resource-files"
            and locale.get("binary_runtime_locale_verified") is False and len(evidence)==2
            and all(item.get("tag")==pin["tag"] for item,pin in zip(evidence,locks))):
        return False
    if app!="ente-photos":
        return all(item.get("url","").startswith(f"https://github.com/{EXTRA[app]}/blob/{pin['tag']}/")
                   for item,pin in zip(evidence,locks))
    source=row.get("source_license_scope_review") or {}
    documents=source.get("source_license_documents") or []
    repo="https://github.com/ente/ente"
    if not (source.get("status")=="publisher-split-repository-paired-source-tags-reviewed"
            and source.get("source_project")==repo and len(documents)==2
            and source.get("publication_process")==repo+"/blob/main/.github/docs/app-release.md"):
        return False
    for item,doc,pin in zip(evidence,documents,locks):
        tag="photos-desktop-"+pin["tag"]
        if not (item.get("source_repository")=="ente/ente" and item.get("source_tag")==tag
                and item.get("url")==f"{repo}/blob/{tag}/web/packages/base/locales/zh-CN/translation.json"
                and doc.get("release_tag")==pin["tag"] and doc.get("source_tag")==tag
                and doc.get("source_license_page")==f"{repo}/blob/{tag}/LICENSE"
                and doc.get("source_license_spdx")==pin["license_spdx"]=="AGPL-3.0"
                and doc.get("source_license_sha256")==pin["license_sha256"]
                and doc.get("bytes")==pin["license_bytes"]):
            return False
    return True


def eligibility(doc, app, location=STORE):
    locks=releases(app)
    schema=("ming.catalog.extra-release-review.v1" if app in EXTRA else
            DOMESTIC_SCHEMA if app in DOMESTIC else "ming.catalog.community-release-review.v1")
    require(doc.get("schema")==schema
            and doc.get("new_application_count")==0 and re.fullmatch("[0-9]{4}-[0-9]{2}-[0-9]{2}",doc["review_date"]),
            "inventory")
    rows=[r for r in doc["applications"] if r.get("app_id")==app]
    require(len(rows)==1, "missing-or-duplicate")
    row=rows[0]
    existing=row["existing_brand_matches"]
    kind=sorted({x.get("kind") if x.get("kind") in CATEGORY else "other" for x in existing})
    current=store_matches(app,location=location)
    stage=row.get("candidate_status")
    summary=dict(app=app, repository=REPOSITORIES[app], pair_pin=digest(locks),
                 existing_matches=kind,store_matches=current, review_date=doc["review_date"],
                 static_class="noncandidate",fetch_allowed=False,**BOUNDARY)
    if app in EXTRA:
        summary.update(EXTRA_BOUNDARY)
    if app in DOMESTIC:
        summary.update(DOMESTIC_BOUNDARY,review_scope=DOMESTIC_SCOPE[app])
    def stop(reason):
        summary.update(hold_reason=reason)
        return summary
    if current or existing or stage=="existing-brand-source-pair":
        summary["static_class"]="existing-channel"
        return stop("already-listed")
    dedup=doc["deduplication"]
    if (dedup.get("spark_review_complete") is not True or not dedup.get("spark_total_entries")
            or row.get("deduplication_status")!="no-match-in-reviewed-public-inventories"):
        return stop("dedup-incomplete")
    if (row["priority"]=="blocked" or row.get("known_security_evidence",{}).get("review_status") or
            row.get("staged") or stage not in (CHECK,CONDITIONAL,LOCALIZATION)
            or (stage==LOCALIZATION and app!="bruno")):
        return stop("not-a-candidate")
    repo=REPOSITORIES[app]
    if (row["repository"]!=repo or row.get("project",{}).get("repository_url")!="https://github.com/"+repo
            or row["project"].get("fork") is not False or row["project"].get("archived") is not False
            or row["format"]!="deb" or row["architecture_evidence"]!="filename-explicit"
            or row["issues"] or row.get("new_application_count")!=0
            or any(row.get(k) is not False for k in ("installation_verified","application_runtime_verified",
                                                      "complete_binary_license_clearance"))):
        return stop("inventory-not-eligible")
    if any(len(row[k])!=2 for k in ("source_licenses","release_assets")):
        return stop("incomplete-pair")
    if app in EXTRA and not extra_eligible(app,row,locks):
        return stop("extra-review-drift")
    if app in DOMESTIC and not domestic_eligible(app,doc,row,locks):
        return stop("domestic-review-drift")
    if app=="xournalpp":
        if not xournal_source_review(row):
            return stop("unverified-tag-license")
        summary.update(license_review_required=True, tag_spdx="NOASSERTION",
                       repository_spdx="GPL-2.0", license_variant_inferred=False,
                       binary_license_verified=False)
    for asset,source,lock in zip(row["release_assets"],row["source_licenses"],locks):
        if any(asset.get(k)!=lock[k] for k in ("release_id","asset_id","tag","published_at","name","bytes","sha256","url")):
            return stop("asset-drift")
        if (app in EXTRA or app in DOMESTIC or app in ("handy","vibe","readmd","xournalpp")) and not (
                asset.get("asset_state")=="uploaded" and asset.get("filename")==lock["name"]
                and asset.get("digest")=="sha256:"+lock["sha256"]
                and asset.get("release_draft") is asset.get("release_prerelease") is False):
            return stop("release-state-drift")
        if not (asset["format"]=="deb" and asset["release_page"]==f"https://github.com/{repo}/releases/tag/{lock['tag']}"
                and source["tag"]==lock["tag"] and source["source_license_spdx"]==lock["license_spdx"]
                and source["source_license_sha256"]==lock["license_sha256"] and source["bytes"]==lock["license_bytes"]
                and source["source_license_page"]==f"https://github.com/{repo}/blob/{lock['tag']}/{lock['license_name']}"
                and source["binary_and_third_party_license_reviewed"] is False):
            return stop("license-or-tag-drift")
    for other in doc["applications"]:
        if other is row:
            continue
        if (other.get("repository","").casefold()==repo.casefold() or
                any(a.get(k)==b[k] for a in other.get("release_assets",[]) for b in locks
                    for k in ("asset_id","release_id","sha256","url"))):
            return stop("another-inventory-identity")
    # Bruno may be explicitly requested for static evidence only. Its current
    # language hold remains even against the older, preliminary inventory.
    classification = "localization-hold" if app=="bruno" else ("conditional" if stage==CONDITIONAL else "staged")
    if app=="xournalpp":
        classification=XOURNAL_HOLD
    if app in ("handy","vibe","readmd"):
        classification="conditional"
        summary.update(models_reviewed=False,media_accessed=False,user_documents_accessed=False,
                       online_services_tested=False,extra_downloads_allowed=False)
    summary.update(static_class=classification,fetch_allowed=True,inventory_status=stage,
                   adjacency_basis="curated-stable-desktop-snapshot",latest_at_execution_verified=False,
                   spark_snapshot_entries=dedup["spark_total_entries"])
    return summary


def initial(app):
    config=selected()
    require(app in config["apps"],"out-of-request")
    doc=extra_snapshot() if app in EXTRA else domestic_snapshot() if app in DOMESTIC else read(CANDIDATES)
    return dict(eligibility(doc,app),attempt=config["attempt"])


if __name__=="__main__":
    try:
        require(sys.argv[1:]==["select"],"scope")
        require(all((DAILY/f).is_file() for f in ("pins_source.py","pins_inspect.py","community-candidates.json")),
                "missing-shared-review")
        apps=selected()["apps"]
        if any(a in EXTRA for a in apps):
            extra_snapshot()
        if any(a in DOMESTIC for a in apps):
            domestic_snapshot()
        print("apps="+json.dumps(apps))
    except Exception:
        raise SystemExit("Invalid static desktop pair request") from None
