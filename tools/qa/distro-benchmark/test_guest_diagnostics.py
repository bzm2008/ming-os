"""Fail-closed isolated guest identity and launcher diagnostics regressions."""
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import guest
import run


class GuestDiagnostics(unittest.TestCase):
    def test_live_proof_requires_real_boot_marker_or_two_independent_mount_facts(self):
        proof=getattr(guest,"live_evidence",lambda *args:{})
        mount_live="overlay / overlay rw,relatime 0 0\n/dev/sr0 /cdrom iso9660 ro 0 0\n"
        self.assertTrue(proof("BOOT_IMAGE=/casper/vmlinuz --- quiet splash",False,mount_live).get("verified"))
        self.assertFalse(proof("quiet splash",False,mount_live).get("verified"))
        self.assertTrue(proof("quiet splash",False,mount_live,["/cdrom/casper/vmlinuz","/cdrom/casper/initrd"]).get("verified"))
        self.assertTrue(proof("boot=live quiet",False,"").get("verified"))
        self.assertTrue(proof("quiet",True,"").get("verified"))
        self.assertFalse(proof("notboot=casper",False,"/dev/vda1 / ext4 rw 0 0\n/dev/sr0 /cdrom iso9660 ro 0 0\n").get("verified"))
        self.assertFalse(proof("quiet",False,"overlay / overlay rw 0 0\n").get("verified"))
        self.assertFalse(proof("quiet",False,"overlay / overlay rw 0 0\n/dev/sr0 /cdrom iso9660 rw 0 0\n").get("verified"))

    def test_graphical_metadata_comes_from_actual_env_keys(self):
        f=getattr(guest,"graphical_metadata",lambda *args:{})
        meta=f({"DESKTOP_SESSION":"ubuntu","WAYLAND_DISPLAY":"wayland-0","XDG_SESSION_TYPE":"wayland"})
        self.assertEqual(meta.get("desktop"),"ubuntu")
        self.assertEqual(meta.get("desktop_source"),"DESKTOP_SESSION")
        self.assertEqual(meta.get("display"),"wayland-0")
        self.assertEqual(f({"XDG_CURRENT_DESKTOP":"Ming","DESKTOP_SESSION":"other"})["desktop"],"Ming")
        self.assertEqual(f({"DISPLAY":":0"})["desktop"],"")

    def test_failed_preflight_retains_real_nonheadline_result_and_event(self):
        f=getattr(guest,"preflight_failure",None)
        self.assertIsNotNone(f)
        token="A23456789ABCDEFG"
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)
            with patch.object(guest,"ROOT",p),patch.object(guest,"GATE",token),patch.object(guest,"PORT",p/"absent"),patch.object(guest.os,"sync",create=True):
                with self.assertRaises(SystemExit):f("stock Live session not proven",{"live_proof":{"verified":False}})
            data=json.loads((p/"result.json").read_text())
            event=json.loads((p/"events.jsonl").read_text().splitlines()[0])
            self.assertFalse(data["complete"])
            self.assertFalse(data["live_proof"]["verified"])
            self.assertEqual(data["gate_nonce"],token)
            self.assertEqual(event["event"],"instrumentation_error")
            self.assertNotIn("idle",data)

    def test_failure_after_a_real_idle_result_does_not_erase_it(self):
        token="A23456789ABCDEFG"
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp); existing={"phase":"stock live","gate_nonce":token,"idle":{"samples":[{"real":True}]},"browser":{"status":"observed"}}
            (p/"result.json").write_text(json.dumps(existing))
            f=getattr(guest,"record_probe_exception",None);self.assertIsNotNone(f)
            with patch.object(guest,"ROOT",p),patch.object(guest,"GATE",token),patch.object(guest,"PORT",p/"absent"),patch.object(guest.os,"sync",create=True):
                f(RuntimeError("synthetic failure"))
            data=json.loads((p/"result.json").read_text())
            self.assertEqual(data["idle"],existing["idle"])
            self.assertEqual(data["browser"],existing["browser"])
            self.assertFalse(data["complete"])

    def test_complete_idle_gate_can_survive_a_later_task_failure_but_not_missing_samples(self):
        second=10**9;token="A23456789ABCDEFG";launch=100*second
        result={"idle_gate":{"authorized":True,"launch_epoch_ns":launch},"timed_screens":[]}
        samples=[{"elapsed_ms":j*2000,"memory_kib":{"MemTotal":2048000,"MemAvailable":1200000}} for j in range(31)]
        later_failure={"complete":False,"gate_nonce":token,"idle":{"samples":samples}}
        events=[{"event":n,"gate_nonce":token,"guest_epoch_ns":(t+100)*second} for n,t in (("probe_started",0),("desktop_session_verified",1),("idle_start",21),("idle_end",81))]
        for t in range(21,82,4):
            result["timed_screens"].append({"wall_ns_before":launch+t*second,"wall_ns_after":launch+t*second+1000,"png":f"{t}.png","resolution":[1280,800],"same_desktop_reference":True})
        self.assertTrue(run.align_guest_events(result,later_failure,events,token)["eligible"])
        # Metadata may take 20s; the independent actual process-start marker
        # remains promptly correlated, while the fixed settle remains 20s.
        shifted=[]
        for e in events:
            shifted.append(dict(e,guest_epoch_ns=e["guest_epoch_ns"]+(20*second if e["event"]!="probe_started" else 0)))
        shifted_result=dict(result,timed_screens=[dict(f,wall_ns_before=f["wall_ns_before"]+20*second,wall_ns_after=f["wall_ns_after"]+20*second) for f in result["timed_screens"]])
        self.assertTrue(run.align_guest_events(shifted_result,later_failure,shifted,token)["eligible"])
        later_failure["idle"]["samples"].pop()
        later_failure["complete"]=True
        self.assertFalse(run.align_guest_events(result,later_failure,events,token)["eligible"])

    def test_launcher_detaches_without_user_privilege_and_keeps_error_on_lab(self):
        src=(Path(__file__).parent/"start.sh").read_text()
        self.assertIn("setsid -f",src)
        self.assertIn("launcher-status.txt",src)
        self.assertIn("launcher-output.txt",src)
        self.assertLess(src.index("33554432"),src.index("launcher-status.txt"))
        self.assertLess(src.index("cmp -s"),src.index("launcher-status.txt"))
        self.assertNotRegex(src,r"(?m)^\s*sudo\b")
        self.assertEqual(subprocess.run(["/bin/sh","-n",str(Path(__file__).parent/"start.sh")]).returncode,0)

    def test_stopped_vm_reports_each_fat_member_readback_outcome(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp);g=run.Guest.__new__(run.Guest)
            g.proc=None;g.stream=None;g.sock=None;g.out=p;g.evidence=p/"evidence.fat"
            def fake(args,**kw):
                dest=Path(args[-1])
                if dest.name=="guest-launcher-status.txt":
                    dest.write_text("launch_requested\n")
                    return subprocess.CompletedProcess(args,0,b"",b"")
                return subprocess.CompletedProcess(args,1,b"",b"File not found")
            with patch.object(run.subprocess,"run",side_effect=fake):g.stop()
            readback=p/"fat-readback.json"
            self.assertTrue(readback.is_file())
            rows=json.loads(readback.read_text())["members"]
            self.assertTrue(any(x["member"]=="launcher-status.txt" and x["copied"] for x in rows))
            self.assertTrue(any(x["member"]=="result.json" and not x["copied"] and x["returncode"]==1 for x in rows))


if __name__=="__main__":unittest.main()
