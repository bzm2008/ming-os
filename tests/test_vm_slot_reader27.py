"""An offline read retry does not accept an incomplete file or extend any guest timeout."""
import json
from pathlib import Path
import runpy
import subprocess
import tempfile
import unittest
from unittest.mock import patch

read = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tools/vm27/slot_check.py"))["offline_read"]


class Readback(unittest.TestCase):
    def test_once_per_inspection_discard_partial_output(self):
        with tempfile.TemporaryDirectory() as root:
            out = Path(root)
            retry = []
            sample = subprocess.TimeoutExpired("ignored", 20, output=b"untrusted")
            with patch.object(subprocess, "check_output", side_effect=[sample,b"verified",sample]) as query:
                self.assertEqual(read("offline.raw","/etc/ming-update/slots.json",retry,out), b"verified")
                with self.assertRaises(subprocess.TimeoutExpired):
                    read("other.raw","/another",retry,out)
            self.assertEqual(len(query.call_args_list),3)
            self.assertEqual(query.call_args_list[0].args, query.call_args_list[1].args)
            self.assertEqual(query.call_args_list[0].args[0],
                             ["debugfs","-R","cat /etc/ming-update/slots.json","offline.raw"])
            self.assertEqual([q.kwargs["timeout"] for q in query.call_args_list],[20,40,20])
            record=(out/"slot-read-timeout.json").read_text()
            self.assertTrue(json.loads(record)["read_only_retry"])
            self.assertNotIn("untrusted",record)

    def test_no_retry_on_unexpected_data_or_real_error(self):
        with tempfile.TemporaryDirectory() as root:
            error=subprocess.CalledProcessError(1,["false"])
            retry=[]
            with patch.object(subprocess,"check_output",side_effect=[b"",error]) as query:
                self.assertEqual(read("img","/optional",retry,Path(root)),b"")
                with self.assertRaises(subprocess.CalledProcessError):
                    read("img","/other",retry,Path(root))
            self.assertFalse(retry)
            self.assertEqual(query.call_count,2)
            self.assertFalse(list(Path(root).iterdir()))
