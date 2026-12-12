import importlib.util
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
ASSET = ROOT / "assets" / "ming-store-flathub.py"
spec = importlib.util.spec_from_file_location("flathub", ASSET)
source = importlib.util.module_from_spec(spec)
spec.loader.exec_module(source)


class FlatpakBackend(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.config = self.dir / "config"
        self.key = ROOT / "assets/ming-store-catalog/flathub.gpg"
        self.commands = []
        self.app = False
        self.other = False
        self.runtime_origin = None
        self.provider = source.Flathub(self.key, ASSET, self.config,
                                       self.runner, uid=1000, arch="x86_64")

    def config_write(self, verified=True, url=source.URL):
        self.config.write_text(
            '[remote "ming-flathub"]\nurl=' + url + '\ngpg-verify=true\ngpg-verify-summary='
            + ('true' if verified else 'false') + '\n', encoding="utf-8")
        self.config.with_name("ming-flathub.trustedkeys.gpg").write_bytes(self.key.read_bytes())

    def runner(self, args, **kwargs):
        self.commands.append(args)
        self.assertEqual(args[2], "--user")
        self.assertEqual(kwargs["env"]["LC_ALL"], "C.UTF-8")
        stdout = ""
        if args[1] == "remote-add":
            self.config_write()
        elif args[1] == "remote-info":
            if "--show-runtime" in args:
                stdout = "org.gnome.Platform/x86_64/50\n"
            else:
                stdout = "Download: 60 MB\n"
        elif args[1] == "install":
            self.app = True
        elif args[1] == "uninstall":
            self.app = False
        elif args[1] == "list" and "--runtime" in args and self.runtime_origin:
            stdout = "org.gnome.Platform/x86_64/50\t" + self.runtime_origin + "\n"
        elif args[1] == "list" and "--app" in args and (self.app or self.other):
            origin = "unmanaged" if self.other else source.REMOTE
            stdout = "com.github.tchx84.Flatseal\tx86_64\tstable\t" + origin + "\t2.4.1\n"
        return subprocess.CompletedProcess(args, 0, stdout=stdout, stderr="")

    def test_opt_in_no_default_mutation(self):
        self.assertFalse(self.provider.enabled())
        self.assertEqual(len(self.provider.catalog()), 3)
        with self.assertRaises(source.SourceError):
            self.provider.enable(False)
        with self.assertRaises(source.SourceError):
            self.provider.details("gimp")
        self.assertFalse(self.commands)
        self.assertTrue(self.provider.enable(True)["changed"])
        self.assertFalse(self.provider.enable(True)["changed"])
        self.assertEqual(len(self.commands), 1)

    def test_fails_closed_on_remote_config_or_trusted_key_change(self):
        self.config_write(verified=False)
        with self.assertRaises(source.SourceError):
            self.provider.enable(True)
        self.config_write(url="https://untrusted.example/")
        with self.assertRaises(source.SourceError):
            self.provider.details("gimp")
        self.config_write()
        self.config.with_name("ming-flathub.trustedkeys.gpg").write_bytes(b"wrong key")
        with self.assertRaises(source.SourceError):
            self.provider.details("gimp")
        self.assertFalse(self.commands)

    def test_modified_shipped_key_rejects_opt_in(self):
        self.provider.key = self.dir / "fake.gpg"
        self.provider.key.write_bytes(b"not Flathub's key")
        with self.assertRaises(source.SourceError):
            self.provider.enable(True)
        self.assertFalse(self.commands)

    def test_user_only_and_exact_apps(self):
        self.config_write()
        with self.assertRaises(source.SourceError):
            self.provider.transaction("install", "com.some.OtherApp", True)
        self.provider.uid = 0
        with self.assertRaises(source.SourceError):
            self.provider.transaction("install", "flatseal", True)
        self.assertFalse(self.commands)

    def test_job_state_requires_consent_and_native_readback(self):
        self.config_write()
        with self.assertRaises(source.SourceError):
            self.provider.transaction("install", "flatseal")
        plan = self.provider.transaction("plan", "flatseal")
        self.assertTrue(plan["sizes_are_estimates"])
        self.assertFalse(plan["runtime_installed"])
        self.assertIn("60 MB", plan["runtime_info"])
        self.assertNotIn("install", [cmd[1] for cmd in self.commands])
        self.assertTrue(self.provider.transaction("install", "flatseal", True)["installed"])
        self.assertEqual(self.provider.transaction("update", "flatseal", True)["version"], "2.4.1")
        self.assertFalse(self.provider.transaction("remove", "flatseal", True)["installed"])
        self.assertFalse(self.app)

    def test_other_origin_never_replaced(self):
        self.config_write()
        self.other = True
        self.assertEqual(self.provider.installed(), ({}, {"flatseal"}))
        with self.assertRaises(source.SourceError):
            self.provider.transaction("install", "flatseal", True)
        with self.assertRaises(source.SourceError):
            self.provider.transaction("remove", "flatseal", True)
        self.assertEqual({cmd[1] for cmd in self.commands}, {"list"})

    def test_other_user_scope_runtime_is_not_mixed(self):
        self.config_write()
        self.runtime_origin = "unmanaged"
        with self.assertRaises(source.SourceError):
            self.provider.transaction("install", "flatseal", True)
        self.assertNotIn("install", [cmd[1] for cmd in self.commands])

    def test_mutation_success_without_readback_is_not_reported_as_success(self):
        self.config_write()
        old_runner = self.provider.runner
        self.provider.runner = lambda args, **kwargs: (
            subprocess.CompletedProcess(args, 0, stdout="", stderr="")
            if args[1] == "install" else old_runner(args, **kwargs))
        with self.assertRaises(source.SourceError):
            self.provider.transaction("install", "flatseal", True)


if __name__ == "__main__":
    unittest.main()
