import json
from pathlib import Path
from types import SimpleNamespace
import sys
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "apps/ming-compat"))
import publisher27 as pub


class PublisherTests(unittest.TestCase):
    def setUp(self):
        self.app = pub.catalog()[0]
        self.user = Mock()
        self.user.get_is_user.return_value = True
        self.user.get_path.return_value.get_path.return_value = "/synthetic"
        self.user.list_remotes.return_value = []
        self.flatpak = Mock()
        self.flatpak.get_default_arch.return_value = "x86_64"
        self.remote = Mock()
        self.remote.get_name.return_value = pub.REMOTE
        self.remote.get_url.return_value = pub.URL
        self.remote.get_disabled.return_value = False
        self.remote.get_gpg_verify.return_value = True

    def test_records(self):
        review = json.loads((ROOT / "tools/qa/publisher27/review.json").read_bytes())
        evidence = {x["app_id"]: x for x in review["evidence"]}
        self.assertEqual(len(pub.catalog()), 29)
        self.assertEqual(set(evidence), {x["app_id"] for x in pub.catalog()})
        for app in pub.catalog():
            self.assertIs(evidence[app["app_id"]]["identity"]["verified"], True)
            self.assertEqual(pub.fp.validated_ref("runtime/" + app["runtime"], "runtime")[1], "x86_64")

    def test_unknown_ids_wrong_arch_and_cancel_do_nothing(self):
        with self.assertRaises(pub.Problem):
            pub.review("org.invalid.Unknown")
        with self.assertRaises(pub.Problem):
            pub.apply({"app_id": self.app["app_id"]})
        self.flatpak.get_default_arch.return_value = "aarch64"
        with self.assertRaises(pub.Problem):
            pub._review(self.app, self.flatpak, self.user, None)
        self.user.list_remotes.assert_not_called()

    def test_source_is_a_separate_plan(self):
        with patch.object(pub, "_fetch") as fetch:
            plan = pub._review(self.app, self.flatpak, self.user, None)
            self.assertEqual(plan["action"], "source")
            self.assertIn(pub.FINGERPRINT, plan["description"])
            self.assertIn(pub.URL, plan["description"])
            fetch.assert_not_called()
            self.user.add_remote.assert_not_called()

    def test_duplicate_disabled_misdirected_and_system_remotes(self):
        self.user.list_remotes.return_value = [self.remote, self.remote]
        with self.assertRaises(pub.Problem):
            pub._source(self.user, None)
        self.user.list_remotes.return_value = [self.remote]
        self.remote.get_disabled.return_value = True
        with self.assertRaises(pub.Problem):
            pub._source(self.user, None)
        self.remote.get_disabled.return_value = False
        self.remote.get_url.return_value = "https://example.org/"
        with self.assertRaises(pub.Problem):
            pub._source(self.user, None)
        self.user.get_is_user.return_value = False
        with self.assertRaises(pub.Problem):
            pub._source(self.user, None)

    def test_reject_summary_disabled_and_overrides(self):
        self.user.list_remotes.return_value = [self.remote]
        config = f'[remote "{pub.REMOTE}"]\nurl={pub.URL}\ngpg-verify=true\n'
        for change in ["gpg-verify-summary=false", "gpg-verify-summary=true\ngpgkeypath=/somewhere",
                       "gpg-verify-summary=true\ncontenturl=https://example.org/"]:
            with self.subTest(change=change), patch.object(pub, "_local_file", return_value=(config + change).encode()):
                with self.assertRaises(pub.Problem):
                    pub._source(self.user, None)

    def test_pin_key_and_reject_redirect(self):
        with patch.object(pub, "_fetch", return_value=f"[Flatpak Repo]\nUrl={pub.URL}\nGPGKey=YWJj".encode()):
            with self.assertRaises(pub.Problem):
                pub._official_key()
        with self.assertRaises(pub.Problem):
            pub._NoRedirect().redirect_request(None)
        for key in ["0" * 40, pub.FINGERPRINT]:
            raw = ("pub:-:::a\nfpr:::::::::" + key + ":\n").encode()
            if key == pub.FINGERPRINT:
                raw += b"pub:-:::b\n"
            with patch.object(pub.subprocess, "run", return_value=SimpleNamespace(stdout=raw)):
                with self.assertRaises(pub.Problem):
                    pub._check_keyring(b"synthetic")

    def test_publisher_revocation(self):
        data = {"metadata": {"flathub::verification::method": "website",
                             "flathub::verification::website": self.app["verified_by"],
                             "flathub::verification::verified": False},
                "id": self.app["app_id"], "type": "desktop-application", "is_eol": False}
        with patch.object(pub, "_fetch", return_value=json.dumps(data).encode()):
            with self.assertRaises(pub.Problem):
                pub._verify_publisher(self.app)

    def test_changed_review_cannot_be_confirmed(self):
        plan = {"app_id": self.app["app_id"], "action": "install", "commit": "a" * 64}
        with patch.object(pub.fp, "operation") as operation, patch.object(pub, "_review", return_value=dict(plan, commit="b"*64)):
            operation.return_value.__enter__.return_value = self.flatpak, None, self.user, None
            with self.assertRaises(pub.Problem):
                pub.apply(plan, confirmed=True)
            self.user.add_remote.assert_not_called()

    def test_runtime_guard_rejects_extra_dependencies_and_changed_permissions(self):
        target = {"ref": "runtime/" + self.app["runtime"], "size": 100, "download": 90,
                  "commit": "a"*64, "metadata": (("Runtime", "name", "org.gnome.Platform"),)}
        plan = {"action": "runtime", "remote": pub.REMOTE, "target": target}
        tx, op = Mock(), Mock()
        callback = {}
        tx.connect.side_effect = lambda key, routine: callback.update({key: routine})
        tx.run.side_effect = lambda _: callback["ready"](tx)
        op.get_remote.return_value = pub.REMOTE
        op.get_bundle_path.return_value = None
        op.get_operation_type.return_value = self.flatpak.TransactionOperationType.INSTALL
        op.get_ref.return_value = target["ref"]
        op.get_commit.return_value = target["commit"]
        op.get_requires_authentication.return_value = False
        op.get_installed_size.return_value = target["size"]
        op.get_download_size.return_value = target["download"]
        op.get_metadata.return_value.to_data.return_value = ("[Runtime]\nname=org.gnome.Platform\n[Context]\nshared=network;",)
        with patch.object(pub.shutil, "disk_usage", return_value=SimpleNamespace(free=2**32)), \
                patch.object(pub.fp, "transaction", return_value=tx), patch.object(pub, "_source", return_value=self.remote), \
                patch.object(pub.fp, "installed_runtime", return_value=None):
            for ops in ([op, op], [op]):
                tx.get_operations.return_value = ops
                with self.assertRaises(pub.Problem):
                    pub._apply_transaction(plan, self.flatpak, self.user, None)
            op.get_metadata.return_value.to_data.return_value = ("[Runtime]\nname=org.gnome.Platform\n",)
            self.assertTrue(callback["ready"](tx))
            op.get_requires_authentication.return_value = True
            self.assertFalse(callback["ready-pre-auth"](tx))

    def test_realistic_staged_reviews_do_not_chain_runtime_and_application(self):
        self.user.list_remotes.return_value = [self.remote]
        app_id = self.app["app_id"]
        ref_name = f"app/{app_id}/x86_64/stable"
        runtime = "runtime/" + self.app["runtime"]
        runtime_name = self.app["runtime"].split("/")[0]
        self.flatpak.RefKind.APP = "app"
        self.flatpak.RefKind.RUNTIME = "runtime"

        def reference(ref, contents):
            obj = Mock()
            obj.format_ref.return_value = ref
            obj.get_origin.return_value = obj.get_remote_name.return_value = pub.REMOTE
            obj.get_eol.return_value = obj.get_eol_rebase.return_value = None
            obj.get_commit.return_value = ("a" if ref == ref_name else "b") * 64
            obj.get_download_size.return_value, obj.get_installed_size.return_value = 40, 50
            obj.get_metadata.return_value.get_data.return_value = contents.encode()
            obj.get_name.return_value = ref.split("/")[1]
            return obj

        appref = reference(ref_name, f'[Application]\nname={app_id}\ncommand=test\nruntime={self.app["runtime"]}'
                                     '\n[Context]\nshared=network;\nfilesystems=xdg-download:ro;')
        dep = reference(runtime, f'[Runtime]\nname={runtime_name}')
        present = {"app": [], "runtime": []}
        self.user.list_installed_refs_by_kind.side_effect = lambda kind, _: present[kind]
        self.user.fetch_remote_ref_sync.side_effect = lambda _, kind, *rest: appref if kind == "app" else dep
        self.flatpak.get_system_installations.return_value = []
        with patch.object(pub, "_source", return_value=self.remote), patch.object(pub, "_verify_publisher"):
            def get_plan():
                return pub._review(self.app, self.flatpak, self.user, None)

            first = get_plan()
            self.assertEqual(first["action"], "runtime")
            self.assertEqual(first["target"]["ref"], runtime)
            self.assertIn("xdg-download:ro", first["description"])
            self.assertIn("network", first["description"])
            self.assertIn(runtime, first["description"])
            present["runtime"] = [dep]
            second = get_plan()
            self.assertEqual(second["action"], "install")
            self.assertEqual(second["target"]["ref"], ref_name)
            self.assertEqual(second["runtime_commit"], "b"*64)
            installed = reference(ref_name, "")
            present["app"] = [installed]
            self.assertEqual(get_plan()["action"], "current")
            installed.get_commit.return_value = "c"*64
            self.assertEqual(get_plan()["action"], "update")
            self.assertEqual(get_plan()["target"]["old"], "c"*64)
            dep.get_origin.return_value = "unrelated"
            with self.assertRaises(pub.Problem):
                get_plan()
            dep.get_origin.return_value = pub.REMOTE
            appref.get_eol.return_value = "end-of-life"
            with self.assertRaises(pub.Problem):
                get_plan()
            self.user.add_remote.assert_not_called()
            self.flatpak.Transaction.new_for_installation.assert_not_called()

    def test_access_notices_reflect_the_actual_metadata(self):
        fields = (("Context", "filesystems", "host;/media;"), ("Context", "devices", "all;"),
                  ("Context", "sockets", "fallback-x11;pulseaudio;"), ("Context", "shared", "ipc;network;"))
        text = pub._access_notice(fields)
        for label in ("主机文件", "摄像头", "X11", "录音", "联网", "外接盘", "写入"):
            self.assertIn(label, text)
        readonly = pub._access_notice((("Context", "filesystems", "home:ro;!host;"),))
        self.assertIn("个人目录", readonly)
        self.assertNotIn("写入", readonly)
        self.assertNotIn("主机文件", readonly)
        self.assertNotIn("联网", readonly)
