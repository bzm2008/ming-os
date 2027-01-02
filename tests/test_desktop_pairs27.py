"""Offline adversarial fixtures. No live API, package downloads, installations or user data."""
import hashlib
import io
from contextlib import redirect_stdout
import json
import os
from pathlib import Path
import struct
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import Mock, patch

ROOT=Path(__file__).resolve().parents[1]
QA=ROOT/"tools/qa/desktop-pairs27"
FLOW=ROOT/".github/workflows/ming-27-desktop-pairs.yml"
with patch.dict(sys.modules),patch.object(sys,"path",[str(QA),*sys.path]):
    for key in ("catalog","review","archive_review","summary","pins_source","pins_inspect"):
        sys.modules.pop(key,None)
    import catalog
    import review
    import summary
    import archive_review as archive
    shared=(catalog.DAILY/"pins_inspect.py").is_file()
    if shared:
        import pins_inspect


def source(app):
    repo=catalog.REPOSITORIES[app]
    data=dict(app_id=app, repository=repo, project=dict(repository_url="https://github.com/"+repo,
              archived=False,fork=False),issues=[],application_runtime_verified=False,installation_verified=False,
              complete_binary_license_clearance=False,new_application_count=0,format="deb",architecture_evidence="filename-explicit",
              candidate_status=catalog.CHECK,priority="preferred",deduplication_status="no-match-in-reviewed-public-inventories",
              existing_brand_matches=[],release_assets=[],source_licenses=[])
    for row in catalog.releases(app):
        data["release_assets"].append(dict(row,format="deb",filename=row["name"],asset_state="uploaded",
            release_prerelease=False,release_draft=False,digest="sha256:"+row["sha256"],
            release_page=f"https://github.com/{repo}/releases/tag/{row['tag']}"))
        data["source_licenses"].append(dict(tag=row["tag"],source_license_spdx=row["license_spdx"],
            source_license_sha256=row["license_sha256"],bytes=row["license_bytes"],binary_and_third_party_license_reviewed=False,
            source_license_page=f"https://github.com/{repo}/blob/{row['tag']}/{row['license_name']}"))
    if app=="xournalpp":
        root="https://github.com/xournalpp/xournalpp"
        data["project"]["repo_spdx"]="GPL-2.0"
        for info in data["source_licenses"]:
            info["document_title"]="GNU GENERAL PUBLIC LICENSE"
        data["source_license_scope_review"]=dict(declared="GPL-2.0",
            tagged_text_sha256_each=catalog.XOURNAL_TEXT_SHA,
            status="publisher-declared-standard-license-and-tagged-text",
            evidence=[root,root+"/blob/v1.3.8/LICENSE",root+"/blob/v1.3.7/LICENSE"])
    return data


def inventory(*apps):
    return dict(schema="ming.catalog.community-release-review.v1",new_application_count=0,review_date="2026-12-29",
                deduplication=dict(spark_review_complete=True,spark_total_entries=999),
                applications=[source(app) for app in apps])


def reply(app,index):
    key=catalog.releases(app)[index]
    return dict(id=key["release_id"],tag_name=key["tag"],draft=False,prerelease=False,
                html_url="https://github.com/"+catalog.REPOSITORIES[app]+"/releases/tag/"+key["tag"],
                published_at=key["published_at"],assets=[dict(id=key["asset_id"],name=key["name"],state="uploaded",
                browser_download_url=key["url"],size=key["bytes"],digest="sha256:"+key["sha256"])])


def tar(rows):
    stream=io.BytesIO()
    with tarfile.open(fileobj=stream,mode="w") as out:
        for path,mode,content in rows:
            node=tarfile.TarInfo(path)
            node.mode=mode
            if isinstance(content,str):
                node.type=tarfile.SYMTYPE
                node.linkname=content
                out.addfile(node)
            elif content is None:
                node.type=tarfile.DIRTYPE
                out.addfile(node)
            else:
                node.size=len(content)
                out.addfile(node,io.BytesIO(content))
    stream.seek(0)
    return tarfile.open(fileobj=stream,mode="r|")


def elf():
    data=bytearray(1024)
    data[:7]=b"\x7fELF\x02\x01\x01"
    struct.pack_into("<HHIQQ",data,16,3,62,1,512,64)
    struct.pack_into("<HHH",data,52,64,56,2)
    struct.pack_into("<IIQQQQQQ",data,64,1,5,0,0,0,1024,1024,4096)
    struct.pack_into("<IIQQQQQQ",data,120,0x6474e551,6,0,0,0,0,0,8)
    return bytes(data)


def files(binary=None,flags=b"%U"):
    desktop=b"[Desktop Entry]\nName=Private label\nType=Application\nExec=/usr/bin/example "+flags+b"\n"
    return [("./",0o755,None),("usr",0o755,None),("usr/bin",0o755,None),("opt",0o755,None),
            ("opt/Example",0o755,None),("usr/bin/example",0o777,"/opt/Example/run"),
            ("opt/Example/run",0o755,elf() if binary is None else binary),
            ("usr/share/applications/example.desktop",0o644,desktop)]


def grouped(app,package):
    return dict(schema="ming.desktop-pairs.static.v1",app=app,source_commit="1"*40,attempt=1,stage="inspected",
                static_class="staged",pair_pin=catalog.digest(catalog.releases(app)),pair_scanned=True,
                versions=[dict(p,inventory=dict(package=package,visible_entries=[])) for p in catalog.releases(app)],
                **catalog.BOUNDARY)


class StaticPairs(unittest.TestCase):
    def test_small_explicit_requests_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp).resolve()/"sample"
            good=dict(apps=["note-gen","inknote","bruno","super-productivity"],attempt=1)
            path.write_text(json.dumps(good))
            self.assertEqual(catalog.selected(path),good)
            for bad in (dict(apps=[]),dict(apps=["note-gen","note-gen"]),dict(apps=["unknown"]),
                        dict(apps=good["apps"]+["jitsi-meet"]),dict(token="x"),dict(attempt=True),dict(url="other")):
                path.write_text(json.dumps(dict(good,**bad)))
                with self.assertRaises(ValueError):
                    catalog.selected(path)

    @patch.object(catalog,"store_matches",lambda *args, **kwargs: [])  # pre-intake fixture
    def test_metadata_checkpoint_contains_only_fixed_public_records(self):
        app="note-gen"
        initial=dict(catalog.eligibility(inventory(app),app),attempt=1)
        with tempfile.TemporaryDirectory() as tmp, patch.object(catalog,"initial",return_value=initial), \
                patch.object(review,"require_runner"), patch.dict(os.environ,{"GITHUB_SHA":"f"*40}), \
                patch.object(review,"github") as get, redirect_stdout(io.StringIO()):
            root=Path(tmp).resolve()
            (root/"evidence").mkdir()
            review.execute("plan",app,root)
            path=root/"evidence/report.json"
            record=catalog.read(path)
            self.assertEqual(record["stage"],"selected")
            self.assertEqual(record["versions"][1]["release_api"],"https://api.github.com/repos/codexu/note-gen/releases/494474837")
            self.assertEqual(record["versions"][0]["license_url"],review.license_url(app,0))
            with self.assertRaises(ValueError):
                review.execute("retrieve",app,root)
            review.execute("metadata",app,root)
            self.assertEqual(get.call_count,2)
            record=catalog.read(path)
            self.assertEqual(record["stage"],"metadata-verified")
            self.assertFalse(record["release_approved"] or record["vm_admitted"] or record["new_application_count"])
            self.assertFalse(any(v["bytes_verified"] for v in record["versions"]))

    def test_pairs_match_scope_and_unique_assets(self):
        self.assertEqual(len(catalog.REPOSITORIES),23)
        ids=set()
        for app in catalog.LOCKS:
            rows=catalog.releases(app)
            self.assertEqual(len(rows),2)
            for index,row in enumerate(rows):
                self.assertNotIn(row["asset_id"],ids)
                ids.add(row["asset_id"])
                review.check_metadata(app,index,reply(app,index))
                self.assertNotIn("?",review.license_url(app,index))
                self.assertNotIn("?",review.release_path(app,index))
                self.assertTrue(review.release_path(app,index).endswith("/releases/"+str(row["release_id"])))
        self.assertIn("/desktop/v1.20.0/",review.license_url("folo",0))
        self.assertTrue(review.license_url("bruno",0).endswith("/license.md"))

    @patch.object(catalog,"store_matches",lambda *args, **kwargs: [])  # pre-intake fixture
    def test_five_extra_conditional_pairs_are_snapshot_bound_and_not_admissions(self):
        targets={"ente-photos":("v2.0.1","v2.0.0"),"mattermost":("v6.4.3","v6.4.2"),
                 "rocketchat":("4.20.0","4.19.5"),"zulip":("v5.14.3","v5.14.2"),
                 "deltachat":("v2.73.1","v2.73.0")}
        self.assertEqual(set(targets),set(catalog.EXTRA))
        doc=catalog.extra_snapshot()
        for app,pair in targets.items():
            rows=catalog.releases(app)
            self.assertEqual(tuple(item["tag"] for item in rows),pair)
            with patch.object(catalog,"selected",return_value=dict(apps=[app],attempt=5)):
                report=catalog.initial(app)
            self.assertTrue(report["fetch_allowed"] and report["release_hold"] and report["manual_review_required"])
            self.assertEqual(report["attempt"],5)
            self.assertEqual(report["static_class"],"conditional")
            self.assertEqual(report["inventory_source"],"51b50452f559a23eb0981259efb8da828bde2240")
            self.assertFalse(report["new_application_count"] or report["vm_admitted"] or report["installed"]
                             or report["account_login_tested"] or report["photos_accessed"] or report["messages_sent"])
            with self.assertRaises(ValueError):
                catalog.eligibility(inventory(app),app)
            row=next(i for i in doc["applications"] if i["app_id"]==app)
            for target,change in ((row,dict(priority="preferred")),(row,dict(candidate_status=catalog.CHECK)),
                    (row["release_assets"][0],dict(release_draft=True)),
                    (row["release_assets"][1],dict(release_prerelease=True)),
                    (row["release_assets"][0],dict(asset_state="pending")),
                    (row["release_assets"][0],dict(digest="sha256:"+"a"*64)),
                    (row["release_assets"][1],dict(url=rows[1]["url"]+"?token")),
                    (row["source_licenses"][0],dict(source_license_spdx="NOASSERTION")),
                    (row["locale_source_evidence"],dict(binary_runtime_locale_verified=True))):
                with patch.dict(target,change):
                    self.assertFalse(catalog.eligibility(doc,app)["fetch_allowed"])
        with tempfile.TemporaryDirectory() as tmp:
            file=Path(tmp).resolve()/"drift"
            file.write_bytes(catalog.EXTRA_FILE.read_bytes()+b" ")
            with self.assertRaisesRegex(ValueError,"extra-snapshot-drift"):
                catalog.extra_snapshot(file)
            for apps in (list(targets),["stirling-pdf"],["stretchly"],["bitwarden"],["nomacs"]):
                file.write_text(json.dumps(dict(apps=apps,attempt=1)))
                with self.assertRaises(ValueError):
                    catalog.selected(file)

    @patch.object(catalog,"store_matches",lambda *args, **kwargs: [])
    def test_pinned_domestic_pairs_are_static_privacy_holds(self):
        targets={"piclist":("v3.7.1","v3.7.0"),"ecopaste":("v2.4.1","v2.4.0")}
        doc=catalog.domestic_snapshot()
        self.assertEqual(set(targets),set(catalog.DOMESTIC))
        for app,tags in targets.items():
            rows=catalog.releases(app)
            self.assertEqual(tuple(pin["tag"] for pin in rows),tags)
            self.assertTrue(review.license_url(app,0).endswith("/"+tags[0]+"/LICENSE"))
            with patch.object(catalog,"selected",return_value=dict(apps=[app],attempt=1)):
                result=catalog.initial(app)
            self.assertTrue(result["fetch_allowed"] and result["privacy_review_required"])
            self.assertEqual(result["static_class"],"conditional")
            self.assertTrue(result["release_hold"])
            for flag in ("vm_admitted","installed","new_application_count","release_approved",
                         "external_transfer_tested","file_server_started","image_upload_tested",
                         "clipboard_access_tested","private_data_accessed","account_login_tested","online_services_tested"):
                self.assertFalse(result[flag])
            with self.assertRaises(ValueError):
                catalog.eligibility(inventory(app),app)
            row=next(i for i in doc["applications"] if i["app_id"]==app)
            for subject,edit in ((row,dict(review_scope="unspecified")),
                    (row,dict(candidate_status=catalog.CHECK)),(row["project"],dict(fork=True)),
                    (row["release_assets"][0],dict(release_prerelease=True)),
                    (row["release_assets"][0],dict(asset_state="pending")),
                    (row["release_assets"][1],dict(url=rows[1]["url"]+"?token")),
                    (row["source_licenses"][0],dict(source_commit="0"*40)),
                    (row["source_licenses"][1],dict(source_license_sha256="0"*64))):
                with patch.dict(subject,edit):
                    self.assertFalse(catalog.eligibility(doc,app)["fetch_allowed"])
            with patch.object(catalog,"store_matches",return_value=["vendor-official"]):
                self.assertEqual(catalog.eligibility(doc,app)["hold_reason"],"already-listed")
            for i,pin in enumerate(rows):
                review.check_metadata(app,i,reply(app,i))
                for diff in (dict(id=1),dict(published_at="later"),dict(draft=True)):
                    with self.assertRaises(ValueError):
                        review.check_metadata(app,i,dict(reply(app,i),**diff))
                for diff in (dict(id=1),dict(size=pin["bytes"]+1),dict(digest="sha256:"+"a"*64)):
                    metadata=reply(app,i)
                    with patch.dict(metadata["assets"][0],diff),self.assertRaises(ValueError):
                        review.check_metadata(app,i,metadata)
        with tempfile.TemporaryDirectory() as tmp:
            file=Path(tmp).resolve()/"drift"
            file.write_bytes(catalog.DOMESTIC_FILE.read_bytes()+b" ")
            with self.assertRaisesRegex(ValueError,"domestic-snapshot-drift"):
                catalog.domestic_snapshot(file)
            file.write_text(json.dumps(dict(apps=list(targets),attempt=1)))
            self.assertEqual(catalog.selected(file)["apps"],list(targets))

    def test_domestic_summary_rejects_privacy_or_admission_drift(self):
        for app in catalog.DOMESTIC:
            record=dict(grouped(app,app),static_class="conditional",pair_static_verified=True,
                        inventory_status=catalog.CONDITIONAL,review_scope=catalog.DOMESTIC_SCOPE[app],
                        **catalog.DOMESTIC_BOUNDARY)
            for version in record["versions"]:
                version.update(release_metadata_verified=True,bytes_verified=True,source_text_verified=True)
            request=dict(apps=[app],attempt=1)
            result=summary.group({app:record},request,"1"*40)
            self.assertTrue(result["apps"][app]["privacy_review_required"])
            self.assertFalse(result["new_application_count"] or result["vm_admitted"])
            for subject,edit in ((record,dict(static_class="staged")),
                    (record,dict(privacy_review_required=False)),(record,dict(clipboard_access_tested=True)),
                    (record,dict(file_server_started=True)),(record,dict(external_transfer_tested=True)),
                    (record,dict(image_upload_tested=True)),(record,dict(private_data_accessed=True)),
                    (record,dict(account_login_tested=True)),(record,dict(online_services_tested=True)),
                    (record,dict(inventory_sha256="0"*64)),
                    (record["versions"][0],dict(source_text_verified=False))):
                with patch.dict(subject,edit),self.assertRaises(ValueError):
                    summary.group({app:record},request,"1"*40)

    def test_real_extra_duplicate_refusal_survives_later_store_intake(self):
        doc=catalog.extra_snapshot()
        for app in catalog.EXTRA:
            result=catalog.eligibility(doc,app)
            if catalog.store_matches(app):
                self.assertEqual(result["static_class"],"existing-channel")
                self.assertFalse(result["fetch_allowed"])
            else:
                self.assertEqual(result["static_class"],"conditional")
            self.assertFalse(result["vm_admitted"] or result["new_application_count"])
            with patch.object(catalog,"store_matches",return_value=["vendor-official"]):
                self.assertEqual(catalog.eligibility(doc,app)["hold_reason"],"already-listed")

    def test_ente_dual_license_and_exact_mattermost_filename(self):
        doc=catalog.extra_snapshot()
        row=next(i for i in doc["applications"] if i["app_id"]=="ente-photos")
        paired=row["source_license_scope_review"]["source_license_documents"]
        for key in ("source_license_sha256","source_license_page","release_tag","source_tag","source_license_spdx"):
            with patch.dict(paired[0],{key:"invalid"}):
                self.assertFalse(catalog.extra_eligible("ente-photos",row,catalog.releases("ente-photos")))
        self.assertEqual(review.license_url("mattermost",1),
                         "https://raw.githubusercontent.com/mattermost/desktop/v6.4.2/LICENSE.txt")
        self.assertFalse(catalog.license_filename("mattermost","v6.4.4","LICENSE.txt"))
        self.assertFalse(catalog.license_filename("mattermost","v6.4.3","LICENSE"))
        self.assertFalse(catalog.license_filename("zulip","v5.14.3","LICENSE.txt"))
        small=Mock(return_value=b"synthetic license")
        versions=[{},{}]
        with patch.object(review,"check_license",return_value="source-document-matched"):
            review.verify_sources("ente-photos",versions,small)
        self.assertEqual([call.args[0] for call in small.call_args_list],
            [p for i in (0,1) for p in (review.license_url("ente-photos",i),review.ente_source_url(i))])
        self.assertTrue(all(v["paired_tag_license_verified"] for v in versions))
        self.assertEqual(versions[1]["paired_license_url"],
            "https://raw.githubusercontent.com/ente/ente/photos-desktop-v2.0.0/LICENSE")
        with patch.object(review,"check_license",side_effect=["source-document-matched",ValueError()]),self.assertRaises(ValueError):
            review.verify_sources("ente-photos",[{},{}],small)

    def test_summary_rejects_extra_admission_and_missing_split_license(self):
        app="ente-photos"
        doc=dict(grouped(app,"ente"),static_class="conditional",inventory_status=catalog.CONDITIONAL,
                 **catalog.EXTRA_BOUNDARY)
        for i,row in enumerate(doc["versions"]):
            row.update(release_metadata_verified=True,source_text_verified=True,bytes_verified=True,
                       paired_tag_license_verified=True,paired_license_url=review.ente_source_url(i))
        request=dict(apps=[app],attempt=1)
        result=summary.group({app:doc},request,"1"*40)
        self.assertTrue(result["apps"][app]["conditional"])
        self.assertFalse(result["vm_admitted"] or result["new_application_count"])
        for target,change in ((doc,dict(static_class="staged")),(doc,dict(photos_accessed=True)),
                              (doc,dict(inventory_source="5"*40)),(doc["versions"][0],dict(bytes_verified=False)),
                              (doc["versions"][1],dict(paired_tag_license_verified=False)),
                              (doc["versions"][0],dict(paired_license_url=review.ente_source_url(1)))):
            with patch.dict(target,change),self.assertRaises(ValueError):
                summary.group({app:doc},request,"1"*40)

    def test_omitted_root_is_not_a_known_writable_ancestor(self):
        nodes={path:dict(directory=True,root_owned=True,writable_by_nonroot=False,mode="0o755")
               for path in ("usr","usr/bin")}
        row=archive.parent_info(nodes,"usr/bin/fixture")
        self.assertEqual(row,dict(unlisted=1,unsafe=0,root_entry_unlisted=True,nonroot_ancestors_unlisted=0))
        del nodes["usr/bin"]
        nodes["usr"]["writable_by_nonroot"]=True
        row=archive.parent_info(nodes,"usr/bin/fixture")
        self.assertEqual((row["unsafe"],row["unlisted"],row["nonroot_ancestors_unlisted"]),(1,2,1))

    @patch.object(catalog,"store_matches",lambda *args, **kwargs: [])  # pre-intake fixture
    def test_four_new_pairs_are_not_admissions(self):
        targets={"handy":("v0.10.3","v0.10.2"),"vibe":("v3.4.0","v3.3.8"),
                 "readmd":("v2.3.9","v2.3.8"),"xournalpp":("v1.3.8","v1.3.7")}
        doc=inventory(*targets)
        for app,tags in targets.items():
            rows=catalog.releases(app)
            self.assertEqual(tuple(row["tag"] for row in rows),tags)
            result=catalog.eligibility(doc,app)
            self.assertTrue(result["fetch_allowed"] and result["manual_review_required"])
            self.assertFalse(result["new_application_count"] or result["release_approved"] or result["vm_admitted"])
            if app=="xournalpp":
                self.assertEqual(result["static_class"],"license-text-hold")
                self.assertEqual(result["tag_spdx"],"NOASSERTION")
                self.assertEqual(result["repository_spdx"],"GPL-2.0")
                self.assertFalse(result["license_variant_inferred"])
            else:
                self.assertEqual(result["static_class"],"conditional")
                self.assertFalse(result["models_reviewed"] or result["media_accessed"]
                                 or result["extra_downloads_allowed"] or result["user_documents_accessed"])
        with patch.dict(doc["applications"][0]["release_assets"][0],release_draft=True):
            self.assertFalse(catalog.eligibility(doc,"handy")["fetch_allowed"])

    def test_noassertion_is_specific_to_two_tagged_documents(self):
        self.assertNotIn("NOASSERTION",catalog.LICENSES)
        self.assertNotIn("GPL-2.0",catalog.LICENSES)
        for item in catalog.releases("xournalpp"):
            self.assertTrue(catalog.xournal_text("xournalpp",item))
            self.assertFalse(catalog.xournal_text("vibe",item))
            self.assertEqual(item["license_bytes"],18091)
            self.assertEqual(item["license_sha256"],"f9c375a1be4a41f7b70301dd83c91cb89e41567478859b77eef375a52d782505")
            for edit in (dict(tag="v1.3.9"),dict(license_name="LICENSE.other"),
                         dict(license_bytes=8),dict(license_spdx="GPL-2.0"),dict(license_sha256="0"*64)):
                self.assertFalse(catalog.xournal_text("xournalpp",dict(item,**edit)))
        body=(b" GNU GENERAL PUBLIC LICENSE\nVersion 2, June 1991\n"
              b"TERMS AND CONDITIONS FOR COPYING, DISTRIBUTION AND MODIFICATION\n"
              b"NO WARRANTY\nEND OF TERMS AND CONDITIONS")
        self.assertTrue(review.gpl2_structure(body))
        self.assertFalse(review.gpl2_structure(body.replace(b"Version 2",b"Version 3")))
        self.assertFalse(review.gpl2_structure(body.split(b"NO WARRANTY")[0]))
        with self.assertRaises(ValueError):
            review.check_license(catalog.releases("xournalpp")[0],body,"xournalpp")
        self.assertFalse(catalog.xournal_text("xournalpp",catalog.releases("note-gen")[0]))

    def test_xournal_review_and_tag_drift_halt_before_download(self):
        doc=inventory("xournalpp")
        row=doc["applications"][0]
        for subject,edit in ((row["project"],dict(repo_spdx="NOASSERTION")),
                             (row,dict(source_license_scope_review={})),
                             (row["source_license_scope_review"],dict(declared="GPL-2.0-or-later")),
                             (row["source_license_scope_review"],dict(evidence=[])),
                             (row["source_licenses"][1],dict(source_license_spdx="GPL-2.0")),
                             (row["source_licenses"][0],dict(source_license_sha256="9"*64))):
            with patch.dict(subject,edit):
                self.assertFalse(catalog.eligibility(doc,"xournalpp")["fetch_allowed"])

    def test_group_cannot_promote_xournal_or_drop_license_flag(self):
        app="xournalpp"
        record=dict(grouped(app,app),static_class="license-text-hold",tag_spdx="NOASSERTION",
                    repository_spdx="GPL-2.0",pair_static_verified=False,license_review_required=True)
        for version in record["versions"]:
            version.update(source_text_verified=True,source_text_evidence="GPL-v2-June-1991-text-only")
        request={"apps":[app],"attempt":1}
        row=summary.group({app:record},request,"1"*40)["apps"][app]
        self.assertEqual(row["status"],"license-text-hold")
        self.assertTrue(row["requires_license_review"])
        self.assertFalse(row["static_verified"])
        for edit in (dict(license_review_required=False),dict(static_class="staged"),dict(pair_static_verified=True),
                     dict(tag_spdx="GPL-2.0")):
            with patch.dict(record,edit),self.assertRaises(ValueError):
                summary.group({app:record},request,"1"*40)

    def test_arbitrary_targets_cannot_receive_tokens(self):
        for app,n in (("a/b",0),("note-gen",2),("note-gen",-1),("note-gen",False)):
            with self.assertRaises(ValueError):
                review.release_path(app,n)
        with patch.dict(catalog.LOCKS["note-gen"],repository="other/repo"),self.assertRaises(ValueError):
            review.release_path("note-gen",0)
        for tag in ("v3.1.2-rc3","v5.0.0-nightly","latest","../v1.0.0","v1.2.3?secret"):
            with self.assertRaises(ValueError):
                catalog.numeric(tag)

    def test_isolated_api_client_never_follows_redirects(self):
        client=Mock()
        response=client.getresponse.return_value
        response.status=302
        response.getheader.return_value="https://foreign.invalid/redirect"
        with patch.dict(os.environ,{review.TOKEN:"synthetic-job-value"}), \
                patch.object(review.http.client,"HTTPSConnection",return_value=client) as connect:
            with self.assertRaises(ValueError):
                review.github("note-gen",0)
            self.assertEqual(connect.call_args.args[:2],("api.github.com",443))
            self.assertEqual(client.request.call_args.args,("GET","/repos/codexu/note-gen/releases/499631802"))
            self.assertEqual(client.request.call_count,1)
            self.assertFalse(response.read.called)
            client.close.assert_called_once()
            response.status=200
            response.getheader.return_value=None
            response.read.return_value=json.dumps(reply("inknote",0)).encode()
            review.github("inknote",0)
            with self.assertRaises(ValueError):
                review.public_inputs("note-gen",None,[])

    def test_reject_draft_prerelease_or_object_drift(self):
        row=reply("inknote",1)
        for diff in (dict(draft=True),dict(prerelease=True),dict(id=1),dict(tag_name="latest"),
                     dict(published_at="later"),dict(assets=row["assets"]*2),dict(html_url="opaque")):
            with self.assertRaises(ValueError):
                review.check_metadata("inknote",1,dict(row,**diff))
        for diff in (dict(name="different.deb"),dict(size=123),dict(state="pending"),dict(id=2),
                     dict(digest="sha256:"+"a"*64),dict(browser_download_url="https://other.invalid/app.deb")):
            with self.assertRaises(ValueError):
                review.check_metadata("inknote",1,dict(row,assets=[dict(row["assets"][0],**diff)]))

    def test_license_is_tag_and_content_bound(self):
        raw=b"permission is hereby granted without warranty"
        lock=dict(license_spdx="MIT",license_bytes=len(raw),license_sha256=hashlib.sha256(raw).hexdigest())
        review.check_license(lock,raw)
        for diff in (dict(license_bytes=1),dict(license_sha256="x"),dict(license_spdx="Apache-2.0")):
            with self.assertRaises(ValueError):
                review.check_license(dict(lock,**diff),raw)
        doc=inventory("note-gen")
        doc["applications"][0]["source_licenses"][1]["source_license_spdx"]="NOASSERTION"
        self.assertFalse(catalog.eligibility(doc,"note-gen")["fetch_allowed"])

    @patch.object(catalog,"store_matches",lambda *args, **kwargs: [])  # pre-intake fixture
    def test_prior_channels_hold_and_dedup(self):
        doc=inventory("note-gen")
        entry=doc["applications"][0]
        plan=catalog.eligibility(doc,"note-gen")
        self.assertEqual(plan["static_class"],"staged")
        self.assertTrue(plan["fetch_allowed"] and plan["release_hold"])
        self.assertFalse(plan["vm_admitted"] or plan["release_approved"] or plan["new_application_count"])
        for diff in (dict(staged=True),dict(existing_brand_matches=[{"kind":"Spark-presentation"}]),
                     dict(priority="blocked"),dict(format="appimage"),dict(release_assets=[]),dict(issues=["error"])):
            with patch.dict(entry,diff):
                self.assertFalse(catalog.eligibility(doc,"note-gen")["fetch_allowed"])
        with patch.dict(entry,existing_brand_matches=[{"kind":"prior-domestic27"}]):
            self.assertEqual(catalog.eligibility(doc,"note-gen")["static_class"],"existing-channel")
        with patch.dict(doc["deduplication"],spark_review_complete=False):
            self.assertFalse(catalog.eligibility(doc,"note-gen")["fetch_allowed"])
        self.assertEqual(catalog.eligibility(inventory("bruno"),"bruno")["static_class"],"localization-hold")

    def test_promoted_internal_candidates_are_never_new_again(self):
        intake = catalog.read(catalog.HERE / "candidate-intake.json")
        self.assertTrue(intake)
        for key in intake:
            row = catalog.eligibility(inventory(key),key)
            self.assertEqual(row["static_class"],"existing-channel")
            self.assertIn("vendor-official",row["store_matches"])
            self.assertFalse(row["fetch_allowed"] or row["vm_admitted"] or row["new_application_count"])

    def test_cross_batch_collisions_never_score(self):
        request=dict(apps=["inknote","super-productivity"],attempt=1)
        docs={a:grouped(a,"same-package") for a in request["apps"]}
        out=summary.group(docs,request,"1"*40)
        self.assertEqual(out["new_application_count"],0)
        for entry in out["apps"].values():
            self.assertEqual(entry["status"],"duplicate-identity")
            self.assertFalse(entry["static_verified"])
        with patch.dict(docs["inknote"],release_approved=True),self.assertRaises(ValueError):
            summary.group(docs,request,"1"*40)
        del docs["inknote"]
        self.assertFalse(summary.group(docs,request,"1"*40)["all_observed"])

    def test_shell_references_are_not_actions_or_arguments(self):
        info=archive.script_review(b"# curl PRIVATE\nif check; then\n chmod 4755 PRIVATE\nfi\nrm -rf $HOME/.config/PRIVATE")
        self.assertIn("downloader",info["comment_only"])
        self.assertNotIn("downloader",info["signals"])
        self.assertEqual(info["signals"]["setid_change"]["possibly_guarded"],[3])
        self.assertIn("state_remove",info["signals"])
        self.assertNotIn("PRIVATE",json.dumps(info))
        self.assertTrue(archive.script_review(b"exec x --no-sandbox")["sandbox_option"])

    def test_credential_path_rejects_lock_id_tampering(self):
        item=catalog.LOCKS["inknote"]["releases"][0]
        with patch.dict(item,release_id=123456789),self.assertRaises(ValueError):
            review.release_path("inknote",0)

    def test_cross_identity_invalidates_both_records(self):
        request=dict(apps=["inknote","super-productivity"],attempt=1)
        docs={a:grouped(a,a) for a in request["apps"]}
        output=summary.group(docs,request,"1"*40)
        self.assertTrue(all(r["status"]=="staged" for r in output["apps"].values()))
        for app,doc in docs.items():
            doc["versions"][0]["inventory"]["visible_entries"]=[
                {"desktop":app+".desktop","target":{"kind":"elf","sha256":"a"*64}}]
        output=summary.group(docs,request,"1"*40)
        self.assertTrue(all(r["status"]=="duplicate-identity" for r in output["apps"].values()))
        for app,doc in docs.items():
            doc["versions"][0]["inventory"]["visible_entries"]=[{"desktop":"common.desktop"}]
        output=summary.group(docs,request,"1"*40)
        self.assertTrue(all(r["status"]=="duplicate-identity" for r in output["apps"].values()))

    def test_no_version_guess(self):
        self.assertTrue(archive.version_matches("0.43.0","note-gen-v0.43.0"))
        self.assertTrue(archive.version_matches("1.20.0-1","desktop/v1.20.0"))
        for bad in ("1.20.1","1.20.0-rc1","1.20.0~beta","20.0"):
            self.assertFalse(archive.version_matches(bad,"desktop/v1.20.0"))

    @unittest.skipUnless(shared,"requires the shared daily27 module on the release branch")
    def test_archive_review_real_shared_library(self):
        audit=archive.new_audit(pins_inspect)
        with tar([("postinst",0o755,b"#!/bin/sh\n# curl comment\nchmod 4755 PRIVATE")]) as packets:
            audit.scan(packets,"control")
        with tar(files()) as packets:
            audit.scan(packets,"data")
        entries,details=archive.launchers(pins_inspect,audit)
        self.assertTrue(entries[0]["verified_elf"])
        self.assertEqual(entries[0]["target"]["sha256"],hashlib.sha256(elf()).hexdigest())
        self.assertEqual(len(entries[0]["hops"]),2)
        self.assertTrue(details["static_features_require_review"])
        self.assertNotIn("PRIVATE",json.dumps(audit.maintainers))
        self.assertNotIn("Private label",json.dumps(entries))

    @unittest.skipUnless(shared,"requires the shared daily27 module on the release branch")
    def test_reject_unsafe_parent_wrapper_and_sandbox(self):
        cases=[files(binary=b"#!/bin/sh\nexec PRIVATE --no-sandbox\n"),
               files(binary=b"not an ELF"),files(flags=b"--no-sandbox %U")]
        parents=files()
        parents[3]=("opt",0o777,None)
        cases.append(parents)
        for content in cases:
            audit=archive.new_audit(pins_inspect)
            with tar(content) as packets:
                audit.scan(packets,"data")
            rows,_=archive.launchers(pins_inspect,audit)
            self.assertFalse(rows[0]["verified_elf"])
            self.assertNotIn("PRIVATE",json.dumps(rows))
        audit=archive.new_audit(pins_inspect)
        with tar([("../outside",0o644,b"x")]) as packets,self.assertRaises(ValueError):
            audit.scan(packets,"data")

    def test_workflow_no_active_paths(self):
        text=FLOW.read_text()
        self.assertIn("branches: [codex/ming-os-27-release]",text)
        self.assertIn("paths: ['tools/qa/desktop-pairs27/request.json']",text)
        self.assertEqual(text.count("${{ github.token }}"),1)
        self.assertIn("env -i PATH=/usr/bin:/bin",text)
        self.assertIn("--network none --read-only",text)
        self.assertIn("--security-opt=no-new-privileges --cap-drop=ALL",text)
        self.assertIn("/input/packets:ro",text)
        self.assertIn("max-parallel: 2",text)
        self.assertNotIn("workflow_dispatch",text)
        self.assertNotIn("sudo ",text)
        self.assertNotIn("qemu-",text)
        for segment in text.split("uses: actions/upload-artifact@")[1:]:
            name=next(line.strip() for line in segment.splitlines() if line.strip().startswith("path:"))
            self.assertTrue(name.endswith(("/report.json","/group.json")))


if __name__=="__main__":
    unittest.main()
