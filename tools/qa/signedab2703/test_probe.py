"""Small local checks. Never invoke a real updater, installation, signing or mount."""
import json
from pathlib import Path
import runpy
import subprocess
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock,patch

HERE = Path(__file__).resolve().parent
sys.path[:0]=[str(HERE.parent),str(HERE.parents[2]/"assets")]
from signedab2703 import fixtures,probe

INFO = dict(version="27.0.3",build_id="2703-release-aaaaaaaaaaaa-20270102T000000Z",
            profile="release-candidate",release_eligible=True,source_commit="a"*40,iso_sha256="b"*64,
            iso_size=2_000_000_000)


class ProbeTests(unittest.TestCase):
    def test_ci_only(self):
        with patch.dict("os.environ",{"GITHUB_REF":"refs/heads/not-this-branch"}):
            with self.assertRaises(SystemExit):
                probe.main("uefi","26")
        for name in ("check.sh","stage.sh"):
            subprocess.run(["bash","-n",HERE/name],check=True,timeout=5)

    def test_identity(self):
        self.assertEqual(probe.CASES["26"],27917287424)
        self.assertEqual(probe.CASES["retail28"],28000000000)
        contract = runpy.run_path(str(HERE.parents[2]/"assets/ming-ota-ab.py"))
        scanner = runpy.run_path(str(HERE.parents[2]/"assets/ming-ota-bundle.py"))
        current = INFO["version"]
        for index in (1,2):
            info = fixtures.synthetic(INFO,index)
            self.assertEqual(info["profile"],"vm-test")
            self.assertFalse(info["release_eligible"])
            manifest = fixtures.manifest(current,info)
            self.assertEqual(manifest["base_version"],current)
            self.assertGreater(scanner["_forward_version"](info["version"]),scanner["_forward_version"](current))
            contract["validate_identity"](info["version"],info["build_id"])
            current = info["version"]
        with self.assertRaises(AssertionError):
            fixtures.synthetic(INFO,3)

    def test_services(self):
        for legacy,role,slot in [(True,"seed","A"),(True,"final","B"),(False,"seed","A"),
                                 (False,"intermediate","B"),(False,"final","A")]:
            fs = MagicMock()
            fs.exists.return_value = fs.is_symlink.return_value = False
            probe.install_observer(SimpleNamespace(fresh_owner=True,legacy=legacy),fs,slot,role,INFO)
            files = {p:raw for _,(p,raw),_ in fs.write.mock_calls}
            for name,raw in files.items():
                self.assertTrue(name.startswith(("/var/lib/ming-previous/","/etc/systemd/system/ming-preserve-")))
                self.assertNotIn(b"mingtester",raw)
                if name.endswith(".py"):
                    compile(raw,name,"exec")
                elif not name.endswith(".service"):
                    subprocess.run(["bash","-n"],input=raw,check=True,timeout=5)
            text = files[probe.guest.ROOT+"/observe"].decode()
            self.assertIn('saved_entry=${entry}'+slot,text)
            self.assertIn('grub-reboot "${entry}'+("A" if slot=="B" else "B")+'"',text)
            self.assertNotIn("read_media",text)
            self.assertEqual(probe.guest.ROOT+"/stage" in files,role!="final")
            if role!="final":
                stage = files[probe.guest.ROOT+"/stage"]
                self.assertLess(stage.index(b"PRESERVE_WRONG_KEY_REJECTED"),stage.index(b"unshare --mount"))
                self.assertIn(b"remount,bind,ro",stage)

    def test_gate(self):
        text = (HERE/"check.sh").read_text()
        expr = text.split('--arg id "$GITHUB_RUN_ID" \'')[1].split("'")[0]
        doc = dict(passed=True,case="26",candidate=dict(INFO,run="123"),sessions=dict(
            seed=dict(oobe_opened=True),persisted=dict(pam_login=True,oobe_opened=False)),
            returned=dict(home="same"),persisted=dict(home="same",slot="A"),
            first=dict(wrong_key_rejected=True,staged=True,near_full_rejected=True,payload_sha256="x"),
            second=dict(staged=True,readonly_usb=True,bundle_sha256="usb",payload_sha256="y"),
            unplug=dict(partial_cleaned=True,bundle_sha256="usb"))
        def accepted():
            return subprocess.run(["jq","-e","--arg","case","26","--arg","sha","a"*40,"--arg","id","123",expr],
                input=json.dumps(doc).encode(),stdout=subprocess.DEVNULL,timeout=5).returncode==0
        self.assertTrue(accepted())
        for key,field,bad in [("unplug","partial_cleaned",False),("first","near_full_rejected",False),
                              ("second","bundle_sha256","other"),("returned","home","changed")]:
            with patch.dict(doc[key],{field:bad}):
                self.assertFalse(accepted())
        doc["sessions"]["persisted"]["oobe_opened"]=True
        self.assertFalse(accepted())


if __name__=="__main__":
    unittest.main()
