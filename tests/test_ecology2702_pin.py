"""Exact-release guards for app QA; no network, KVM, or publisher code."""
import hashlib
import io
from xml.etree import ElementTree
import zipfile
import os
from pathlib import Path
import runpy
import subprocess
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "tools/qa/brands27"
COMMIT = "5669ed59e2f33d0004cc076e3dfb1892e824be9c"
DIGEST = "74a9bfc511672c4a1f457c110466296eb2d8fb400d71764c163d816ff2652d0a"
SIZE = 1860415488
BUILD = "2701-release-5669ed59e2f3-20261231T110035Z"
PIN = f"52952548523 {COMMIT} {DIGEST} {SIZE}"
REQUEST = dict(brands=["wps"], image=PIN, attempt=1, wps_protected_remove=True)
RECEIPT = dict(source_commit=COMMIT, build_id=BUILD, architecture="amd64", profile="release-candidate",
               release_eligible=True, xiahai_included=False, version="27.0.1")


class EcologyPinTests(unittest.TestCase):
    def test_only_exact_image_admits_wps_protected_not_ordinary(self):
        import json
        import tempfile
        request = runpy.run_path(str(SCRIPTS / "vm_scope.py"))["request"]
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "request.json"
            path.write_text(json.dumps(REQUEST))
            try:
                actual = request(path)
            except RuntimeError:
                self.fail("released 27.0.1 exact image is not bound to protected WPS yet")
            self.assertEqual(actual, REQUEST)
            for invalid in (
                dict(REQUEST, image=PIN.replace(DIGEST, "f" * 64)),
                dict(REQUEST, image=PIN.replace(str(SIZE), str(SIZE + 1))),
                dict(REQUEST, image=PIN.replace("52952548523", "52952548524")),
                dict(REQUEST, brands=["wps", "workbuddy"]),
                {k:v for k,v in REQUEST.items() if k != "wps_protected_remove"},
            ):
                path.write_text(json.dumps(invalid))
                with self.assertRaises((ValueError, RuntimeError)):
                    request(path)

    def test_exact_image_keeps_package_identity_and_pinned_product(self):
        guard = runpy.run_path(str(SCRIPTS / "wps_protection.py"))
        plan = dict(app="wps", package="wps-office", legacy=False, wps_protected_remove=True,
                    old=dict(sha256=guard["DEB"], size=574534378, version=guard["VERSION"]))
        plan["new"] = dict(plan["old"])
        try:
            guard["identity"](RECEIPT, plan)
        except RuntimeError:
            self.fail("protected runtime has not bound the exact installed 27.0.1 receipt")
        pinned = guard["pin"].__globals__["PIN"]
        source_repo = Path(os.environ.get("PINNED_ECOLOGY_SOURCE", str(ROOT)))
        for key, path in guard["PRODUCT"].items():
            name = path.name if key == "helper" else path.name + ".py"
            source = subprocess.check_output(["git", "show", f"{COMMIT}:assets/{name}"], cwd=source_repo)
            self.assertEqual(hashlib.sha256(source).hexdigest(), pinned[key])
        for key in RECEIPT:
            with self.assertRaises(RuntimeError):
                guard["identity"](dict(RECEIPT, **{key: None}), plan)
        for key, value in (("app", "workbuddy"), ("legacy", True), ("wps_protected_remove", False)):
            with self.assertRaises(RuntimeError):
                guard["identity"](RECEIPT, dict(plan, **{key: value}))

    def test_wps_personal_fixture_is_a_real_deterministic_docx(self):
        guard = runpy.run_path(str(SCRIPTS / "wps_protection.py"))
        index = next((i for i, path in enumerate(guard["SAMPLES"]) if path.endswith(".docx")), None)
        self.assertIsNotNone(index, "no DOCX witness is being preserved")
        user = guard["sample_bytes"](guard["USER_HOME"], index)
        self.assertEqual(user, guard["sample_bytes"](guard["USER_HOME"], index))
        self.assertNotEqual(user, guard["sample_bytes"](guard["ROOT_HOME"], index))
        with zipfile.ZipFile(io.BytesIO(user)) as archive:
            self.assertIsNone(archive.testzip())
            self.assertEqual(set(archive.namelist()), {"[Content_Types].xml", "_rels/.rels", "word/document.xml"})
            types, rels, document = (ElementTree.fromstring(archive.read(label)) for label in
                                      ("[Content_Types].xml", "_rels/.rels", "word/document.xml"))
            self.assertTrue(any(item.attrib.get("PartName") == "/word/document.xml" for item in types))
            self.assertEqual(rels[0].get("Target"), "word/document.xml")
            self.assertIn("Ming OS", "".join(document.itertext()))
