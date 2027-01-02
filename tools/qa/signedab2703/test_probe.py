"""Small local checks. Never invoke a real updater, installation, signing or mount."""
import json
from pathlib import Path
import runpy
import subprocess
import sys
from types import SimpleNamespace
import tempfile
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

    def test_unattended_return_guards(self):
        subprocess.run(["bash","-n",HERE/"fault.sh"],check=True,timeout=5)
        expr = (HERE/"fault.sh").read_text().split('--arg id "$GITHUB_RUN_ID" \x27')[1].split("\x27")[0]
        home = {"document":"unchanged","completed":True}
        good = dict(home=home,identity_preserved=True,migration_receipt=True,boot_payload_intact=True,saved="A")
        doc = dict(passed=True,case="legacy",firmware="uefi",mode="fault",qa_source="a"*40,qa_run="123",candidate=dict(INFO,source_commit="dee7a0cad109c962638297949df17babd016f52e",run="53284040819"),
             baseline=dict(version="27.0.2"),first=dict(staged=True,wrong_key_rejected=True,payload_sha256="b"*64),
             reset=dict(guest_reset=True,actual_slot="B"),fault=dict(slot="B"),before=home,production_signing=False,
             rejected=dict(good,transaction="rollback_required",next="A"),
             recovered=dict(good,transaction="rolled_back",next=None),
             continuity=dict(automatic_health_rollback=True,manual_grub_selection=False),
             sessions=dict(seed=dict(oobe_opened=True),recovered=dict(pam_login=True,oobe_opened=False,slot="A")))
        doc["first-pending"]=dict(transaction="pending")
        def accepts():
            return subprocess.run(["jq","-e","--arg","sha","a"*40,"--arg","id","123",expr],
                input=json.dumps(doc).encode(),stdout=subprocess.DEVNULL,timeout=5).returncode==0
        self.assertTrue(accepts())
        for obj,key,bad in [(doc["reset"],"guest_reset",False),(doc["rejected"],"saved","B"),
                             (doc["recovered"],"transaction","confirmed"),(doc["recovered"],"home",{}),
                             (doc["continuity"],"manual_grub_selection",True),
                             (doc["sessions"]["recovered"],"oobe_opened",True)]:
            with patch.dict(obj,{key:bad}):self.assertFalse(accepts())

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

    def test_small_archive_layout_and_corruption(self):
        # Structural parser only. No key injection or cryptographic acceptance is claimed.
        scan = runpy.run_path(str(HERE.parents[2]/"assets/ming-ota-bundle.py"))["scan_bundle"]
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            image = folder/"sample.iso"
            image.write_bytes(b"disposable data"*256)
            info = dict(fixtures.synthetic(INFO,1),iso_size=image.stat().st_size,iso_sha256=fixtures.digest(image))
            doc = dict(fixtures.manifest(INFO["version"],info),signature="structure-only")
            bundle = folder/"sample.ming-ota"
            fixtures.archive(bundle,doc,image)
            result = scan(bundle,INFO["version"])
            self.assertTrue(result["ok"])
            self.assertEqual(info["iso_sha256"],result["payload_sha256"])
            self.assertFalse(scan(bundle,info["version"])["ok"])
            body = bundle.read_bytes().replace(b"disposable data",b"damaged payload",1)
            bundle.write_bytes(body)
            self.assertEqual(scan(bundle,INFO["version"])["reason"],"payload_sha256_mismatch")

    def test_redacted_failure_evidence(self):
        reason = probe.meter.command_event("STAGE",1,b'{"reason":"insufficient_space","error":"/private/demo"}')
        self.assertEqual(reason,"CLI_STAGE_RC_1_REASON_INSUFFICIENT_SPACE")
        for raw in (b'{"reason":"bad/private/path"}', b'{"reason":[]}', b"not JSON", b"x"*16385):
            self.assertEqual(probe.meter.command_event("SCAN",-2,raw),"CLI_SCAN_RC_SIG2_REASON_UNKNOWN")
        known = [b"PREVIOUS_DESKTOP_B_accepted1",b"PREVIOUS_BOOT_B_accepted1",b"PRESERVE_ERROR_63",
                 b"PRESERVE_METER_LINE_95",b"PRESERVE_"+reason.encode()]
        unknown = [b"PREVIOUS_DESKTOP_B_accepted1/my/path", b"PREVIOUS_BOOT_B_accepted2",
                   b"PRESERVE_CLI_SCAN_RC_1_REASON_PRIVATE_VALUE", b"PRESERVE_ERROR_63 /home",
                   b"PRESERVE_CLI_SCAN_RC_999_REASON_UNKNOWN",b"PREVIOUS_DEMO_PASSWORD",b"\xff"]
        self.assertEqual(probe.serial_events(b"\r\n".join(unknown+known)),[s.decode() for s in known])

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
        for phase in ("accepted1","upgraded","returned","persisted"):
            doc["sessions"][phase]=dict(pam_login=True,oobe_opened=False)
            doc[phase]=dict(home="same",transaction="confirmed",identity_preserved=True,
                            slot="A" if phase in ("upgraded","persisted") else "B")
        for phase in ("first","second"):
            doc[phase].update(scan_uid=1000,user_status_readback=True,staging_reclaimed=True)
        def accepted():
            return subprocess.run(["jq","-e","--arg","case","26","--arg","sha","a"*40,"--arg","id","123",expr],
                input=json.dumps(doc).encode(),stdout=subprocess.DEVNULL,timeout=5).returncode==0
        self.assertTrue(accepted())
        for key,field,bad in [("unplug","partial_cleaned",False),("first","near_full_rejected",False),
                              ("second","bundle_sha256","other"),("returned","home","changed"),
                              ("first","scan_uid",0),("second","user_status_readback",False),
                              ("upgraded","transaction","pending"),("returned","slot","A")]:
            with patch.dict(doc[key],{field:bad}):
                self.assertFalse(accepted())
        doc["sessions"]["persisted"]["oobe_opened"]=True
        self.assertFalse(accepted())


if __name__=="__main__":
    unittest.main()
