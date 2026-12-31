"""These contracts never contact GitHub, a release endpoint, or a disk."""
import importlib.util
from pathlib import Path
import unittest
from unittest.mock import patch
import sys
import ast
import http.client
import tempfile

ROOT = Path(__file__).resolve().parents[1]
QA = ROOT / "tools/qa/ostree2701/pair"
spec = importlib.util.spec_from_file_location("tree_pair_pins", QA / "pins.py")
pins = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pins)
with patch.dict(sys.modules, {"pins": pins}):
    spec = importlib.util.spec_from_file_location("tree_pair_transport", QA / "transport.py")
    transport = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(transport)
NEW = ("52912345678", "b" * 40, "c" * 64, "1870000000")


class PairContracts(unittest.TestCase):
    def test_unsigned_input_never_changes_old_release(self):
        pair = pins.request(" ".join(NEW) + "\n")
        self.assertEqual(pair["old"], pins.BASE)
        self.assertEqual(pair["new"], NEW[:3] + (int(NEW[-1]),))
        self.assertEqual(pins.VERSIONS, {"old": "27.0.0", "new": "27.0.1"})

    def test_reject_conflicting_or_unbounded_inputs(self):
        old = [str(field) for field in pins.BASE]
        for value in (" ".join(old), " ".join(NEW) + "\nother", " ".join(NEW[:3]) + " 9999999999",
                      " ".join(NEW[:2] + (old[2], NEW[3])), " ".join((old[0],) + NEW[1:]),
                      " ".join((NEW[0], old[1]) + NEW[2:]), " ".join(NEW) + "; echo test"):
            with self.assertRaises(ValueError):
                pins.request(value)


    def test_savings_must_match_all_objects_and_bytes(self):
        old, update, fresh = [transport.Ledger(name, "c" * 64) for name in ("old", "incremental", "fresh")]
        old.add("objects/shared", 200)
        old.add("objects/old-only", 150)
        fresh.add("objects/shared", 200)
        fresh.add("objects/new", 100)
        update.add("objects/new", 100)
        update.add("summary", 40)
        self.assertEqual(transport.savings(old, update, fresh), dict(
            shared_objects=1, new_objects=1, saved_compressed_object_bytes=200, saved_http_body_bytes=160))
        update.add("objects/shared", 200)
        with self.assertRaises(ValueError):
            transport.savings(old, update, fresh)

    def test_origin_serves_only_public_test_objects(self):
        self.assertTrue(transport.ALLOW.fullmatch("objects/aa/" + "a" * 62 + ".filez"))
        for name in ("../metadata", "trusted.gpg", "gpg/private", "/etc/passwd", "objects/..",
                     "objects/aa/../../key", "refs/heads/production", "summary.old"):
            self.assertIsNone(transport.ALLOW.fullmatch(name))

    def test_disconnected_transport_accounting_and_faults(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            key = "a" * 64
            target = "objects/aa/" + "a" * 62 + ".commit"
            (root / target).parent.mkdir(parents=True)
            (root / target).write_bytes(b"A" * 1024)
            for mode in ("fresh", "damage", "interrupt"):
                with transport.serve(root, mode, key, port=0) as row:
                    client = http.client.HTTPConnection("127.0.0.1", row.port, timeout=3)
                    try:
                        client.request("GET", "/" + target)
                        reply = client.getresponse()
                        self.assertEqual(reply.status, 200)
                        if mode == "interrupt":
                            with self.assertRaises(http.client.IncompleteRead):
                                reply.read()
                        elif mode == "damage":
                            self.assertNotEqual(reply.read(), b"A" * 1024)
                        else:
                            self.assertEqual(reply.read(), b"A" * 1024)
                    finally:
                        client.close()
                self.assertEqual(row.injected, int(mode != "fresh"))
                if mode == "fresh":
                    self.assertEqual(row.summary()["object_body_bytes"], 1024)

    def test_workflow_limits(self):
        workflow = (ROOT / ".github/workflows/ming-2701-ostree-pair.yml").read_text()
        self.assertIn("paths: ['tools/qa/ostree2701/pair-request']", workflow)
        self.assertIn("--network none --read-only", workflow)
        self.assertIn("ming-2701-iso.yml", workflow)
        self.assertNotIn("--privileged", workflow)
        self.assertNotIn("--device", workflow)
        self.assertNotIn("workflow_dispatch", workflow)
        self.assertNotIn("secrets.", workflow)

    def test_new_python_uses_compatible_syntax_and_subprocess_api(self):
        for source in QA.glob("*.py"):
            code = source.read_text()
            ast.parse(code)
            self.assertNotIn("capture" + "_output", code)
            self.assertNotIn("text" + "=True", code)
            self.assertNotIn(".remove" + "prefix(", code)
            self.assertNotIn(".remove" + "suffix(", code)


if __name__ == "__main__":
    unittest.main()
