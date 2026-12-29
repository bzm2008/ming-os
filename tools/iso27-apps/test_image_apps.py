"""Offline source/installer contracts. Never run a builder or an installer here."""
import importlib.util
import json
from pathlib import Path
import subprocess
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
TREE = HERE.parents[1]
SPEC = importlib.util.spec_from_file_location("iso27_apps_stage", HERE / "stage.py")
STAGE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(STAGE)


class ImageApps(unittest.TestCase):
    def test_only_allowlisted_inputs_and_preserved_pins(self):
        inputs = (HERE / "inputs.list").read_text().splitlines()
        self.assertEqual(sorted(set(inputs)), inputs)
        for name in inputs:
            self.assertTrue((TREE / name).is_file(), name)
            self.assertNotRegex(name, r"(^|/)(\.env|node_modules|dist|test|coverage|\.npmrc|\.ssh)(/|$)")
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "inputs"
            version = STAGE.stage(TREE, output)
            self.assertRegex(version, r"^26\.4\.7~ming27release\.[a-f0-9]{12}$")
            copied = {str(p.relative_to(output)) for p in output.rglob("*") if p.is_file()}
            self.assertEqual(set(inputs), copied)
            for location in ("apps/ming-agent", "apps/ming-agent/app-editor"):
                lock = Path(location) / "package-lock.json"
                old = json.loads((TREE / lock).read_text())["packages"]
                new = json.loads((output / lock).read_text())["packages"]
                self.assertEqual(set(old), set(new))
                for key, record in new.items():
                    if not key:
                        continue
                    self.assertTrue(record["resolved"].startswith("https://registry.npmjs.org/"))
                    self.assertEqual(old[key]["integrity"], record["integrity"])
                    self.assertEqual(old[key]["version"], record["version"])
            builder = output / "apps/ming-agent/bin/package-linux.sh"
            subprocess.run(["bash", "-n", str(builder)], check=True)
            staged = builder.read_text()
            self.assertIn("version: v + '-ming27release.", staged)
            self.assertIn('"${version}~ming27release.', staged)
            self.assertIn('if ! grep -Eq', staged)
            self.assertIn("npm ci --omit=dev --ignore-scripts", staged)
            self.assertEqual(2, staged.count("shasum -a 256 -c -"))

    def test_tea_welcome_assets_have_protocol_routes(self):
        import re
        chat = TREE / 'apps/ming-agent/app-chat'
        routes = (chat/'main.mjs').read_text().split('const assets = new Map([', 1)[1].split(']);', 1)[0]
        images = re.findall(r'<img [^>]*src="\./(assets/[^"]+)"', (chat/'index.html').read_text())
        self.assertIn('assets/tea-hills.svg', images)
        for relative in images:
            mime = {'.png': 'image/png', '.svg': 'image/svg+xml'}[Path(relative).suffix]
            self.assertIn("['/%s', '%s']" % (relative, mime), routes)
            self.assertIn('apps/ming-agent/app-chat/' + relative, (HERE/'inputs.list').read_text().splitlines())
            self.assertTrue((chat/relative).is_file())

    def test_invalid_locks_are_rejected(self):
        original = json.loads((TREE / "apps/ming-agent/package-lock.json").read_text())
        record = next(item for key, item in original["packages"].items() if key)
        with tempfile.TemporaryDirectory() as directory:
            lock = Path(directory) / "lock.json"
            for change in ({"resolved": "https://other.invalid/pkg.tgz"},
                           {"resolved": "http://registry.npmjs.org/pkg.tgz"},
                           {"integrity": ""}, {"integrity": "sha512-AAAA"}):
                before = dict(record)
                record.update(change)
                lock.write_text(json.dumps(original))
                with self.assertRaises(ValueError):
                    STAGE.locked_dependencies(lock)
                record.update(before)

    def test_image_guards_and_approved_packagers(self):
        for name in ("install", "verify"):
            subprocess.run(["bash", "-n", str(HERE / name)], check=True)
            self.assertIn(".building", (HERE / name).read_text())
        installer = (HERE / "install").read_text()
        self.assertIn("bash bin/package-linux.sh desktop 26.4.7", installer)
        self.assertIn("sh build-workbench-deb.sh", installer)
        self.assertIn("npm_config_strict_ssl=true", installer)
        self.assertIn("runuser -u nobody -- env -i", installer)
        self.assertNotIn("--no-sandbox", installer)
        self.assertNotIn("allow-unauthenticated", installer)
        self.assertNotIn("--insecure", installer)
        digest = next(line.partition("=")[2] for line in installer.splitlines()
                      if line.startswith("readonly pptx_digest="))
        self.assertIn(digest, (TREE / "apps/ming-agent/bin/stage-office.sh").read_text())
        self.assertIn(digest, (TREE / "apps/papyrus/build-workbench-deb.sh").read_text())
        self.assertIn("0.2.0-1", (TREE / "apps/papyrus/build-workbench-deb.sh").read_text())

    def test_changed_package_template_is_rejected(self):
        with self.assertRaises(ValueError):
            STAGE.versioned_builder("unexpected builder", "0123456789ab")


if __name__ == "__main__":
    unittest.main()
