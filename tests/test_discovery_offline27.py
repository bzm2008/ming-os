"""Only input validation. Exercise binaries exclusively inside the disposable CI lab."""
import hashlib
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
        code=(ROOT/"modules/06_ota_update.sh").read_bytes()
        payload=code.split(b"<< 'OTACLI'\n",1)[1].split(b"\nOTACLI\n",1)[0]+b"\n"
        self.assertEqual(hashlib.sha256(payload).hexdigest(),prep["CLI"])
        self.assertEqual(prep["file_digest"](ROOT/"assets/ming_ota_mirrors.py"),prep["MIRRORS"])
        self.assertEqual(prep["file_digest"](ROOT/"assets/trusted-keys/ota-release.minisign.pub"),prep["PUBLIC"])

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
