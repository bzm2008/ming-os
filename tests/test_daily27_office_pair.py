"""Pure fixture checks. No package parser process, network or vendor binaries."""
from copy import deepcopy
import importlib.util
import io
from pathlib import Path
from types import SimpleNamespace
import tarfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("office_pair", ROOT / "tools/qa/daily27/office_pair.py")
office = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(office)


def receipt():
    apt = dict(signature_verified=True, actual_primary_fingerprint=office.SIGNER,
               publisher_key_file_sha256=office.KEY, published_fingerprint_independently_documented=False,
               signatures=[dict(signature_fingerprint=office.SIGNER, primary_fingerprint=office.SIGNER,
                                hash_algorithm="8")], packages=[])
    result = dict(source_commit=office.COMMIT, schema="ming.daily-pins.static.v1", app="onlyoffice",
                  stage="inspected", pair_static_verified=True, static_only=True, installed=False,
                  launched=False, upgrade_tested=False, release_approved=False, new_application_count=0,
                  license=dict(interactive_terms_acceptance_performed=False, redistribution_allowed_by_review=False),
                  apt=apt, github=[], versions=[])
    for label in ("current", "previous"):
        version, asset, size, sha, desktop = office.PINS[label]
        tag = "v" + version.split("-")[0]
        result["github"].append(dict(tag=tag, asset_id=asset, size=size, sha256=sha,
                                     publisher_release_digest_verified=True, independent_signature_verified=False,
                                     source_license=dict(sha256=office.LICENSE, declared="AGPL-3.0",
                                         url=f"https://raw.githubusercontent.com/ONLYOFFICE/DesktopEditors/{tag}/LICENSE",
                                         complete_binary_licensing_verified=False)))
        apt["packages"].append(dict(package=office.PACKAGE, version=version, architecture="amd64",
                                    size=size, sha256=sha))
        entry = dict(entry=office.DESKTOP, type="Application", sha256=desktop, regular=True, root_owned=True,
                     hidden=False, no_display=False, writable_by_nonroot=False, sandbox_disable_in_exec=False,
                     target=dict(resolved_path="/" + office.WRAPPER, root_owned=True, mode="0o755",
                                 bytes=8852, script_features=["desktop_registration"],
                                 script_sha256=office.SCRIPTS[office.WRAPPER]))
        inspection = dict(primary_entry_passed=True, primary_entry_failures=[], primary_desktop_ids=[office.DESKTOP],
                          static_features_require_review=False, sensitive_paths={}, nonroot_regular_files=0,
                          nonroot_executables=0, special_mode_files=0, nonroot_writable_root_executables=0,
                          launchers=[entry], maintainer_scripts={k: dict(sha256=office.SCRIPTS[k], features=[])
                                                                 for k in ("postrm", "triggers")},
                          license_evidence=dict(file_hashes=[dict(path="opt/onlyoffice/desktopeditors/LICENSE.txt",
                                                                  sha256=office.LICENSE)]))
        result["versions"].append(dict(label=label, version=version, size=size, sha256=sha, download_verified=True,
                                       metadata_read=True, inspection=inspection,
                                       control_fields=dict(Package=office.PACKAGE, Version=version, Architecture="amd64")))
    return result


class OfficePair(unittest.TestCase):
    def test_no_vm_or_install_mode(self):
        request = dict(app="onlyoffice", static_run=office.RUN, attempt=1, mode="launch-audit")
        office.check_request(request)
        for changed in (dict(mode="vm"), dict(app="siyuan"), dict(app="obsidian"), dict(url="input"),
                        dict(attempt=True), dict(static_run=52556601224)):
            with self.assertRaises(ValueError):
                office.check_request(dict(request, **changed))

    def test_both_versions_cross_checked_and_never_counted(self):
        original = receipt()
        office.reviewed(original, office.COMMIT)
        for changed in (dict(stage="retrieved"), dict(pair_static_verified=False), dict(installed=True),
                        dict(release_approved=True), dict(new_application_count=1), dict(versions=[])):
            with self.assertRaises(ValueError):
                office.reviewed(dict(original, **changed), office.COMMIT)
        for channel in ("versions", "github", "apt"):
            for index in (0, 1):
                data = deepcopy(original)
                rows = data[channel] if channel != "apt" else data["apt"]["packages"]
                rows[index]["sha256"] = "0" * 64
                with self.assertRaises(ValueError):
                    office.reviewed(data, office.COMMIT)

    def test_changed_signer_or_license(self):
        for key in ("signature_verified", "publisher_key_file_sha256", "actual_primary_fingerprint"):
            data = receipt()
            data["apt"][key] = None
            with self.assertRaises(ValueError):
                office.reviewed(data, office.COMMIT)
        data = receipt()
        data["versions"][0]["inspection"]["license_evidence"]["file_hashes"].clear()
        with self.assertRaises(ValueError):
            office.reviewed(data, office.COMMIT)

    def test_sensitive_paths_writable_targets_and_script_drift(self):
        for changed in (dict(sensitive_paths={"persistent_startup": {}}), dict(special_mode_files=1),
                        dict(maintainer_scripts={}), dict(nonroot_writable_root_executables=9)):
            data = receipt()
            data["versions"][1]["inspection"].update(changed)
            with self.assertRaises(ValueError):
                office.reviewed(data, office.COMMIT)
        data = receipt()
        data["versions"][1]["inspection"]["launchers"][0]["target"]["script_sha256"] = ""
        with self.assertRaises(ValueError):
            office.reviewed(data, office.COMMIT)

    def test_unreviewed_command_neither_echoed_nor_accepted(self):
        self.assertTrue(office.command_info({"Exec": "/usr/bin/onlyoffice-desktopeditors %U"})["reviewed_shape"])
        for fields in ({"Exec": "onlyoffice-desktopeditors --no-sandbox"},
                       {"Exec": "onlyoffice-desktopeditors", "DBusActivatable": "true"},
                       {"Exec": "secret-or-other-program"}, {"Exec": "onlyoffice-desktopeditors %F %F"}):
            result = office.command_info(fields)
            self.assertFalse(result["reviewed_shape"])
            self.assertIsNone(result["command"])

    def test_fixed_script_features_only(self):
        raw = b"# fake --disable-gpu-sandbox sudo curl private systemctl /etc/apt"
        flags = office.script_info(raw)
        self.assertTrue(all(flags[k] for k in ("sandbox_flag", "root_policy", "startup", "network", "source_change")))
        self.assertNotIn("private", str(flags))

    def test_synthetic_archive_wrong_machine_and_writable_elf_rejected(self):
        api = SimpleNamespace(member_path=lambda value: value)
        for good, mode, machine in ((True, 0o755, 62), (False, 0o777, 62), (False, 0o755, 183)):
            file = tarfile.TarInfo(office.MAIN)
            file.size, file.mode = 64, mode
            data = b"\x7fELF\x02\x01" + bytes(12) + bytes([machine]) + bytes(45)
            with io.BytesIO() as stream:
                with tarfile.open(fileobj=stream, mode="w") as archive:
                    archive.addfile(file, io.BytesIO(data))
                stream.seek(0)
                target = office.OfficeFiles("previous", api)
                with tarfile.open(fileobj=stream, mode="r|") as archive:
                    if good:
                        target.scan(archive, "data")
                        self.assertTrue(target.files["editor"]["elf_amd64"])
                    else:
                        with self.assertRaises(ValueError):
                            target.scan(archive, "data")

    def test_only_readonly_static_workflow(self):
        workflow = (ROOT / ".github/workflows/ming-27-office-pair.yml").read_text()
        for required in ("tools/qa/daily27/office-pair-request", "codex/ming-os-27-release",
                         "--network none --read-only", "--cap-drop=ALL", "persist-credentials: false"):
            self.assertIn(required, workflow)
        for forbidden in ("workflow_dispatch", "secret" + "s.", "dpkg -i", "qemu-system", "privileged",
                          "apt-key", "upload-release", "actions/cache"):
            self.assertNotIn(forbidden, workflow)
