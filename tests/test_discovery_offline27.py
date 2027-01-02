"""Only input validation. Exercise binaries exclusively inside the disposable CI lab."""
import hashlib
import json
from pathlib import Path
import runpy
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
LAB = ROOT/"tools/qa/discovery27"
prep = runpy.run_path(str(LAB/"prepare.py"))


class DiscoveryFixture(unittest.TestCase):
    def setUp(self):
        self.pin=prep["TARGET"]
        _,src,digest,size=self.pin.split()
        self.receipt=dict(version="27.0.0",architecture="amd64",iso_size=int(size),iso_sha256=digest,
                          source_commit=src,release_eligible=True,xiahai_included=False,profile="release-candidate",
                          build_id="2700-release-"+src[:12]+"-20261230T082013Z")

    def test_reject_receipt_changes_before_processing_media(self):
        self.assertEqual(prep["identity"](self.receipt,self.pin)["build_id"],self.receipt["build_id"])
        for k,v in (("source_commit","b"*40),("iso_size",8000),("version","27.0.0-rc.3"),("iso_sha256","f"*64),
                    ("release_eligible",False),("profile","vm-test"),("architecture","arm64"),("xiahai_included",True)):
            with self.subTest(field=k), self.assertRaises(ValueError):
                prep["identity"](dict(self.receipt,**{k:v}),self.pin)
        with self.assertRaises(ValueError):
            prep["identity"](self.receipt,self.pin+" 1")

    def test_manifest_for_offline_replay_has_test_only_comment_and_no_fallback(self):
        info=prep["identity"](self.receipt,self.pin)
        for channel in ("stable","preview"):
            doc=prep["offer"](info,channel)
            self.assertFalse(doc["prerelease"])
            self.assertEqual(doc["version"],"27.0.0")
            self.assertEqual(doc["channel"],channel)
            self.assertTrue(doc["trusted_comment"].startswith("Ming OS OTA DISPOSABLE OFFLINE CHECK ONLY "))
            self.assertEqual(doc["download_url"],"https://downloads.sca-hub.cn/ota/"+info["iso_sha256"]+".iso")
            self.assertFalse(set(doc).intersection(("script","command","mirrors","signature","token")))
        with self.assertRaises(ValueError):
            prep["offer"](info,"beta")

    def test_original_client_and_mirror_are_pinned(self):
        # This lab is immutable historical evidence for C04 and the original
        # exact target. CI shallow checkout cannot read the prior Git object;
        # checked-in inert payloads are the byte-for-byte original sources,
        # not the newer client relabeled as an old successful run.
        fixture=ROOT/"tests/fixtures/discovery27-original"
        record=json.loads((fixture/"provenance.json").read_text())
        self.assertEqual(record["historical_client_source"],prep["SOURCE"])
        self.assertEqual(record["historical_target_source"],prep["TARGET"].split()[1])
        self.assertEqual(str(record["historical_artifact_run"]),prep["TARGET"].split()[0])
        pins={"client.payload":prep["CLI"],"mirrors.payload":prep["MIRRORS"],"release.pub":prep["PUBLIC"]}
        for file,sha in pins.items():
            with self.subTest(file=file):
                body=(fixture/file).read_bytes()
                self.assertEqual(hashlib.sha256(body).hexdigest(),sha)
                self.assertEqual(record["historical"][file]["sha256"],sha)
                self.assertEqual(record["historical"][file]["bytes"],len(body))

    def test_current_candidate22_client_and_mirrors_are_separately_pinned(self):
        fixture=ROOT/"tests/fixtures/discovery27-original"
        record=json.loads((fixture/"provenance.json").read_text())
        # Pin the actual source payloads separately. The checked-in hashes
        # remain valid in the QA-only recheck descendant, without claiming
        # current candidate network or installed runtime acceptance.
        self.assertEqual(record["current_product_source"],"e3501aef77d875a821be303857087dfcc8965f16")
        # A shallow CI checkout no longer has candidate 22's release CLI.
        # This inert archive is the exact OTACLI body from e3501aef.
        import gzip
        payload=gzip.decompress((fixture/"candidate22.payload.gz").read_bytes())
        pins={"client.payload":(payload,"17063a2a819af1716d37bf442107e64eefb8b7e9857be98df8bdda949a8d8a60"),
              "mirrors.payload":((ROOT/"assets/ming_ota_mirrors.py").read_bytes(),"caf86aa24d8630cfe9da671ad9a6a67079889fcf18a45d5a103b98b0f87b6890"),
              "release.pub":((ROOT/"assets/trusted-keys/ota-release.minisign.pub").read_bytes(),prep["PUBLIC"])}
        for file,(body,sha) in pins.items():
            with self.subTest(file=file):
                self.assertEqual(hashlib.sha256(body).hexdigest(),sha)
                self.assertEqual(record["current"][file]["sha256"],sha)
                self.assertEqual(record["current"][file]["bytes"],len(body))
        self.assertNotEqual(pins["client.payload"][1],prep["CLI"])
        self.assertNotEqual(pins["mirrors.payload"][1],prep["MIRRORS"])

    def test_no_write_actions_in_replay(self):
        probe=runpy.run_path(str(LAB/"probe.py"))
        with patch("subprocess.run") as launch:
            for arg in ("apply","auto-restart","install","patch","download --apply"):
                with self.assertRaises(ValueError):
                    probe["run"]("preview",arg,True)
            launch.assert_not_called()
        shell=(LAB/"run.sh").read_text()
        self.assertIn("--network=none --read-only",shell)
        self.assertIn("--cap-drop=ALL",shell)
        self.assertNotIn("--privileged",shell)
        flow=(ROOT/".github/workflows/ming-27-discovery.yml").read_text()
        self.assertNotIn("pull_request",flow)
        self.assertNotIn("secrets.",flow)
        self.assertEqual(flow.count(" }}/discovery/out/"),3)
