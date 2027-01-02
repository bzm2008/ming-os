import hashlib
import io
import json
from pathlib import Path
import sys
import tarfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools/qa/brands27"))
import tencentdocs_secondary as review


def archive(entries):
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as output:
        for path, body, mode, uid, gid, directory in entries:
            item = tarfile.TarInfo(path.lstrip("/"))
            item.mode = mode
            item.uid = uid
            item.gid = gid
            if directory:
                item.type = tarfile.DIRTYPE
                output.addfile(item)
            else:
                item.size = len(body)
                output.addfile(item, io.BytesIO(body))
    buffer.seek(0)
    return buffer


LAUNCH = ('[Desktop Entry]\nName=腾讯文档\nType=Application\nExec=' + review.COMMAND + '\n').encode()
LAUNCH_SHA = hashlib.sha256(LAUNCH).hexdigest()
BASE = [
    ("/opt", b"", 0o755, 0, 0, True),
    (review.ROOT, b"", 0o755, 0, 0, True),
    (review.PROGRAM, b"synthetic", 0o755, 0, 0, False),
    (review.DESKTOP, LAUNCH, 0o644, 0, 0, False),
    (review.SANDBOX, b"synthetic", 0o4755, 0, 0, False),
]


class TencentDocsSecondaryTest(unittest.TestCase):
    def test_exact_initial_receipt_and_source_identity(self):
        review.verify_prior()
        review.verify_source()  # Local module constants only, no requests.
        self.assertEqual(review.FIELDS["Conflicts"], "com.qq.docs.tdappdesktop")
        self.assertEqual(review.FIELDS["Replaces"], review.FIELDS["Conflicts"])

    def test_script_categories_without_exporting_content(self):
        raw = (b'# curl https://fixture.invalid/private-token and chmod 4755\n'
               b'echo "curl hash#keep chmod 4755" # sudo\n'
               b'if chmod 4755 "$APP/chrome-sandbox"; then\n'
               b'  chmod -R 0777 "$APP"\n'
               b'  rm -rf "$HOME/.config/synthetic-user"\n'
               b'  xdg-mime default tdappdesktop.desktop application/pdf\n'
               b'fi\n')
        result = review.script_evidence(raw)
        self.assertEqual(result["comment_references"]["downloader"]["lines"], [1])
        self.assertEqual(result["noncomment_references"]["downloader"]["lines"], [2])
        commands = result["literal_command_candidates"]
        self.assertNotIn("downloader", commands)
        self.assertEqual(commands["chmod:setid"]["lines"], [3])
        self.assertEqual(commands["chmod:sandbox-helper"]["lines"], [3])
        self.assertEqual(commands["chmod:group-or-world-write"]["lines"], [4])
        self.assertEqual(commands["remove:user-state"]["lines"], [5])
        self.assertEqual(commands["desktop:desktop-entry"]["lines"], [6])
        encoded = json.dumps(result)
        self.assertNotIn("fixture.invalid", encoded)
        self.assertNotIn("synthetic-user", encoded)
        self.assertNotIn("private-token", encoded)

    def test_maintainer_digest_and_mode(self):
        script = b'#!/bin/sh\n# wget synthetic\n'
        pins = {"postinst": hashlib.sha256(script).hexdigest()}
        rows = [("postinst", script, 0o755, 0, 0, False)]
        self.assertTrue(review.control(archive(rows), pins)["scripts"]["postinst"]["uid_root"])
        with self.assertRaises(ValueError):
            review.control(archive(rows), {"postinst": "0" * 64})
        with self.assertRaises(ValueError):
            review.control(archive(rows * 2), pins)

    def test_unicode_product_and_sandbox_and_directory_permissions(self):
        result = review.payload(archive(BASE), LAUNCH_SHA)
        self.assertTrue(result["selected"]["desktop"]["exact_visible_entry"])
        self.assertTrue(result["selected"]["program"]["uid_root"])
        self.assertTrue(result["selected"]["sandbox"]["special"])
        self.assertEqual(result["counts"]["setid_files"], 1)
        changed = BASE.copy()
        changed[1] = (review.ROOT, b"", 0o775, 0, 1, True)
        changed[2] = (review.PROGRAM, b"synthetic", 0o777, 1000, 1, False)
        result = review.payload(archive(changed), LAUNCH_SHA)
        self.assertGreater(result["selected"]["program"]["unsafe_parents"], 0)
        self.assertFalse(result["selected"]["program"]["uid_root"])
        self.assertTrue(result["selected"]["program"]["world_writable"])
        self.assertGreater(result["counts"]["writable_executables"], 0)
        with self.assertRaises(ValueError):
            review.payload(archive(changed + [changed[2]]), LAUNCH_SHA)

    def test_manual_hold_and_cleanup_indicators(self):
        cleanup = b'#!/bin/sh\nrm -rf "$HOME/.config/synthetic-user"\n'
        pins = {"postrm": hashlib.sha256(cleanup).hexdigest()}
        row = [("postrm", cleanup, 0o755, 0, 0, False)]
        found = review.manual_findings(review.control(archive(row), pins), review.payload(archive(BASE), LAUNCH_SHA))
        self.assertIn("legacy-package-conflict-requires-separate-migration-review", found)
        self.assertIn("unsigned-publisher-object", found)
        self.assertIn("uninstall-cleanup-reference", found)
        self.assertIn("special-privileges", found)
        self.assertIn("sandbox-path-or-owner", found)

    def test_launcher_pin_and_missing_program(self):
        with self.assertRaises(ValueError):
            review.payload(archive(BASE), "0" * 64)
        with self.assertRaises(ValueError):
            review.payload(archive(BASE[:2] + BASE[3:]), LAUNCH_SHA)
        self.assertFalse(review.visible(LAUNCH + b"NoDisplay=true\n"))
        self.assertFalse(review.visible(LAUNCH + b"[Desktop Action Other]\nExec=anything\n"))


if __name__ == "__main__":
    unittest.main()
