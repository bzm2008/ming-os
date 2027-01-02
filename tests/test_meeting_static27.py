"""Offline parser fixtures only. Never install or run the archived commands."""
from pathlib import Path
from unittest.mock import patch
import hashlib
import io
import json
import runpy
import sys
import tarfile
import unittest


ROOT=Path(__file__).resolve().parents[1]
FOLDER=ROOT/"tools/qa/meeting-transition27"
with patch.object(sys,"path",sys.path.copy()),patch.dict(sys.modules):
    for name in ("sources","second_review","tencentdocs_secondary"):
        sys.modules.pop(name,None)
    lab=runpy.run_path(str(FOLDER/"audit_media.py"))


def packet(name,body,mode=0o755,uid=0,kind=tarfile.REGTYPE):
    out=io.BytesIO()
    with tarfile.open(fileobj=out,mode="w") as archive:
        entry=tarfile.TarInfo(name)
        entry.mode,entry.uid,entry.type=mode,uid,kind
        entry.size=len(body)
        archive.addfile(entry,io.BytesIO(body))
    out.seek(0)
    return out


class MeetingCheck(unittest.TestCase):
    def test_source_pins_and_no_default_network(self):
        lab["lock"]()
        with patch.dict(lab["sources"].REVIEWED,{lab["OLD"]:"f"*64}),self.assertRaises(ValueError):
            lab["lock"]()
        with patch.dict("os.environ",{},clear=True),self.assertRaises(ValueError):
            lab["retrieve"]()

    def test_only_counts_and_static_evidence(self):
        data=b"#!/bin/sh\n# no commands here\nrm -f /tmp/EXAMPLE_PRIVATE_SAMPLE\n"
        record={"pair":{"scripts":{}},"review":{}}
        lab["read_tree"](packet("./postrm",data),"control",record)
        self.assertEqual(record["pair"]["scripts"]["postrm"],dict(size=len(data),mode=0o755,
                        sha256=hashlib.sha256(data).hexdigest()))
        self.assertEqual(record["review"]["postrm"]["static_lines"]["housekeeping"],[3])
        self.assertNotIn("EXAMPLE_PRIVATE_SAMPLE",json.dumps(record))

    def test_no_traversal_nonroot_or_executable_writes(self):
        for bad in (packet("../postinst",b"X"),packet("/postinst",b"X"),packet("./postinst",b"X",uid=1000),
                    packet("./postinst",b"X",0o777),packet("./postinst",b"X",0o4755),
                    packet("./postinst",b"",kind=tarfile.SYMTYPE)):
            with self.assertRaises(ValueError):
                lab["read_tree"](bad,"control",{"pair":{"scripts":{}},"review":{}})

    def test_only_small_report_export(self):
        flow=(ROOT/".github/workflows/ming-27-meeting-audit.yml").read_text()
        self.assertNotIn("secrets.",flow)
        self.assertNotIn("GH_TOKEN:",flow)
        for flag in ("--network none","--cap-drop ALL","--read-only","packet:/packet:ro"):
            self.assertIn(flag,flow)
        self.assertIn("path: $"+"{{ runner.temp }}/meeting-static.json",flow)
