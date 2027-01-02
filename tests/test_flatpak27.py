from contextlib import contextmanager
import hashlib
import importlib
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "apps" / "ming-compat"))
fp = importlib.import_module("flatpak27")

REF = "app/org.ming.Fixture/x86_64/stable"
RUNTIME = "runtime/org.ming.Platform/x86_64/stable"
COMMIT = "a" * 64
META = b"""[Application]
name=org.ming.Fixture
runtime=org.ming.Platform/x86_64/stable
command=fixture
[Context]
shared=network;
filesystems=home:ro;
[Session Bus Policy]
org.example.Service=talk
"""


class FlatpakSafetyTests(unittest.TestCase):
    def test_reference_never_takes_file_supplied_key_or_runtime_repo(self):
        data = b"""[Flatpak Ref]
Name=org.ming.Fixture
Url=https://example.org/repo/
Branch=stable
RuntimeRepo=https://unknown.example/runtime.flatpakrepo
SuggestRemoteName=malicious
GPGKey=YWJj
"""
        self.assertEqual(fp.read_ref_file(data, "x86_64"), (REF, "https://example.org/repo/"))

    def test_invalid_reference_rejected(self):
        for extra in ("Name=-danger\n", "IsRuntime=true\n", "Version=2\n", "Branch=../bad\n",
                      "Url=https://user:secret@example.org/repo\n", "Url=http://unknown.example/repo\n"):
            base = {"Name": "org.ming.Fixture", "Url": "https://example.org/repo", "Branch": "stable"}
            key, value = extra.strip().split("=", 1)
            base[key] = value
            data = "[Flatpak Ref]\n" + "\n".join(f"{k}={v}" for k, v in base.items())
            with self.subTest(extra=extra), self.assertRaises(fp.Problem):
                fp.read_ref_file(data.encode(), "x86_64")
        with self.assertRaises(fp.Problem):
            fp.read_ref_file(b"[Flatpak Ref]\nName=a\nName=b\nUrl=https://example.org", "x86_64")

    def test_review_includes_runtime_and_all_permissions(self):
        fields, runtime = fp.metadata_tuple(META, REF)
        self.assertEqual(runtime, RUNTIME)
        summary = fp.permissions(fields)
        for value in ("network", "home:ro", "org.example.Service", "talk"):
            self.assertIn(value, summary)
        with self.assertRaises(fp.Problem):
            fp.metadata_tuple(META.replace(b"name=org.ming.Fixture", b"name=org.other.Fixture"), REF)
        with self.assertRaises(fp.Problem):
            fp.metadata_tuple(META.replace(b"home:ro", "home:\u202ero".encode()), REF)
        with self.assertRaises(fp.Problem):
            fp.metadata_tuple(META.replace(b"x86_64", b"aarch64"), REF)

    def test_only_unique_enabled_verified_source_is_selected(self):
        def remote(name="trusted", url="https://source.example/repo", gpg=True, disabled=False):
            r = Mock()
            r.get_name.return_value = name
            r.get_url.return_value = url
            r.get_gpg_verify.return_value = gpg
            r.get_disabled.return_value = disabled
            return r
        user = Mock()
        trusted = remote()
        user.list_remotes.return_value = [trusted, remote(gpg=False), remote(disabled=True)]
        self.assertIs(fp.find_remote(user, None, url="https://source.example/repo"), trusted)
        self.assertIsNone(fp.find_remote(user, None, url="https://other.example/repo"))
        user.list_remotes.return_value.append(remote(name="another"))
        self.assertIsNone(fp.find_remote(user, None, url="https://source.example/repo"))
        self.assertIs(fp.find_remote(user, None, name="trusted"), trusted)

    def test_file_digest_and_private_copy(self):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "fixture.flatpak"
            body = b"synthetic bytes, never executed"
            source.write_bytes(body)
            with fp.frozen_file(source, private_copy=True) as (path, stream, digest):
                self.assertNotEqual(source, path)
                self.assertEqual(stream.read(), body)
                self.assertEqual(digest, hashlib.sha256(body).hexdigest())
                self.assertEqual(path.stat().st_mode & 0o777, 0o600)
                # Once confirmed the installation reads only its immutable private copy.
                source.write_bytes(b"replaced external file")
                self.assertEqual(path.read_bytes(), body)
            self.assertFalse(path.exists())
            symlink = Path(folder) / "link.flatpak"
            symlink.symlink_to(source)
            with self.assertRaises(fp.Problem):
                with fp.frozen_file(symlink):
                    self.fail("symlink accepted")

    def test_native_arch_and_runtime_preflight(self):
        flatpak = Mock()
        flatpak.get_default_arch.return_value = "aarch64"
        result = fp.application_review(flatpak, Mock(), None, REF, COMMIT, META, "digest")
        self.assertEqual(result.route, "store")
        self.assertIn("架构", result.description)
        flatpak.get_default_arch.return_value = "x86_64"
        with patch.object(fp, "installed_runtime", return_value=None):
            result = fp.application_review(flatpak, Mock(), None, REF, COMMIT, META, "digest")
        self.assertEqual(result.route, "store")
        self.assertIn(RUNTIME, result.description)

    def test_transaction_aborts_if_operations_or_metadata_change(self):
        fields, runtime = fp.metadata_tuple(META, REF)
        wanted = fp.Review("Fixture", "review", "flatpak", "digest", REF, COMMIT,
                           fields, runtime, COMMIT, "trusted", "https://example.org/repo")
        kind = SimpleNamespace(INSTALL="install", INSTALL_BUNDLE="bundle", UNINSTALL="uninstall")
        flatpak = SimpleNamespace(TransactionOperationType=kind)
        user = Mock()
        user.drop_caches.return_value = True
        op = Mock()
        op.get_ref.return_value = REF
        op.get_commit.return_value = COMMIT
        op.get_operation_type.return_value = kind.INSTALL
        op.get_bundle_path.return_value = None
        op.get_remote.return_value = "trusted"
        op.get_metadata.return_value.to_data.return_value = (META.decode(), len(META))
        runtime_item = Mock()
        runtime_item.get_commit.return_value = COMMIT
        with patch.object(fp, "already_installed", return_value=False), \
             patch.object(fp, "find_remote", return_value=Mock()), \
             patch.object(fp, "installed_runtime", return_value=runtime_item):
            def execute(ops):
                tx = Mock()
                tx.get_operations.return_value = ops
                tx.run.side_effect = lambda _: tx.connect.call_args.args[1](tx)
                fp.checked_transaction(flatpak, user, None, tx, wanted, kind.INSTALL)
            execute([op])
            with self.assertRaises(fp.Problem):
                execute([op, Mock()])
            op.get_commit.return_value = "b" * 64
            with self.assertRaises(fp.Problem):
                execute([op])
            op.get_commit.return_value = COMMIT
            op.get_metadata.return_value.to_data.return_value = (META.replace(b"home:ro", b"home").decode(), 0)
            with self.assertRaises(fp.Problem):
                execute([op])


if __name__ == "__main__":
    unittest.main()



def test_management_inventory_keeps_real_scope_and_does_not_infer_version_or_trust(monkeypatch):
    class FakeGIError(Exception):
        pass

    item = Mock()
    item.format_ref.return_value = REF
    item.get_appdata_name.return_value = "Fixture"
    item.get_appdata_version.return_value = None
    item.get_origin.return_value = "example"
    item.get_installed_size.return_value = 2048
    remote = Mock()
    remote.get_name.return_value = "example"
    remote.get_disabled.return_value = False
    remote.get_url.return_value = "https://example.org/flatpak/"
    remote.get_gpg_verify.return_value = True
    user, system, unavailable = Mock(), Mock(), Mock()
    user.list_remotes.return_value = [remote]
    system.list_remotes.return_value = []
    system.get_id.return_value = "secondary"
    for installation in (user, system):
        installation.list_installed_refs_by_kind.return_value = [item]
    unavailable.list_installed_refs_by_kind.side_effect = FakeGIError()
    flatpak = Mock()
    flatpak.get_system_installations.return_value = [system, unavailable]
    @contextmanager
    def operation(seconds):
        yield flatpak, None, user, object()
    monkeypatch.setattr(fp, "backend", lambda: (flatpak, None, SimpleNamespace(Error=FakeGIError)))
    monkeypatch.setattr(fp, "operation", operation)

    rows, incomplete = fp.managed_inventory()
    assert incomplete == ["系统 Flatpak"]
    assert [(r["scope"], r["installation"], r["can_update"]) for r in rows] == [
        ("user", "", True), ("system", "secondary", False)]
    assert all(r["version"] == "" and r["installed_size"] == 2048 for r in rows)
