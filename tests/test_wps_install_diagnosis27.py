"""Synthetic guestfs and fixed transaction excerpts only. No host package tool."""
import hashlib
import importlib.util
import json
from pathlib import Path
import unittest
from unittest import mock


SOURCE = Path(__file__).resolve().parents[1] / "tools/qa/wps27/install_diagnosis.py"
SPEC = importlib.util.spec_from_file_location("wps_install_diagnosis", SOURCE)
d = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(d)
SECRET = b"UNEXPORTABLE_PRIVATE_VALUE"
BODY = (b"#!/bin/sh -e\n# " + SECRET + b"\nif test -d /not-used; then\n"
        b"xdg-desktop-menu --fictional\nexit 1\nfi\n")
VERSION = d.VERSION.encode()
STATE = b"Package: wps-office\nStatus: install ok half-configured\nArchitecture: amd64\nVersion: " + VERSION + b"\n"
DATE = b"2026-12-29 14:23:01 "
DPKG = (DATE + b"status installed libglu1-mesa:amd64 9.0.2-1.1+b3\n" +
        DATE + b"configure wps-office:amd64 " + VERSION + b" <none>\n" +
        DATE + b"status half-configured wps-office:amd64 " + VERSION + b"\n")
SETUP = b"Setting up wps-office (" + VERSION + b") ...\n"
PRIMARY = b" installed wps-office package post-installation script subprocess returned error exit status 127\n"
HISTORY = (b"Start-Date: 2026-12-29\nCommandline: " + SECRET + b"\nInstall: wps-office:amd64 (" +
           VERSION + b")\nError: Sub-process /usr/bin/dpkg returned an error code (1)\nEnd-Date: now\n")


class Disk:
    def __init__(self):
        self.files = {path: b"preexisting " + SECRET + b"\n" for path in d.LOGS.values()}
        self.files[d.POST] = BODY
        self.reads = []
        self.links = set()
        self.unsafe = False

    def get_network(self):
        return False

    def exists(self, path):
        return path in self.files

    is_file = exists

    def is_symlink(self, path):
        return path in self.links

    def is_dir(self, path):
        return path in ("/usr/share/applications", "/usr/share/icons/hicolor")

    def realpath(self, path):
        return path

    def statns(self, path):
        return dict(st_uid=0, st_gid=4 if path == d.LOGS["term"] else 0,
                    st_nlink=1, st_mode=0o100777 if self.unsafe else 0o100755, st_size=len(self.files[path]))

    def read_file(self, path):
        self.reads.append(path)
        return self.files[path]

    def checksum(self, kind, path):
        assert kind == "sha256"
        return hashlib.sha256(self.files[path]).hexdigest()


class Diagnosis(unittest.TestCase):
    def setUp(self):
        self.disk = Disk()
        self.before = d.snapshot(self.disk)
        self.disk.reads.clear()
        self.plan = dict(app="wps", package=d.PACKAGE, legacy=False,
                         old=dict(sha256=d.DEB_SHA, size=d.SIZE, version=d.VERSION))
        self.row = dict(qmp_readonly=True, submitted=True, events=["session", "review", "authorization"],
                        guest=dict.fromkeys(("offline", "media_readonly", "input_verified",
                                             "approval_exact", "request_digest", "uid_verified",
                                             "picker_package_unchanged"), True))
        self.append("installer", b"[2026-12-29 14:23:01] APT install failed for wps-office (status 100)\n")
        self.append("history", HISTORY)
        self.append("dpkg", DPKG)
        self.append("term", b"Log started: 2026-12-29\nLog ended: 2026-12-29\n")
        patcher = mock.patch.object(d, "POST_SHA", hashlib.sha256(BODY).hexdigest())
        patcher.start()
        self.addCleanup(patcher.stop)

    def append(self, key, data):
        self.disk.files[d.LOGS[key]] += data

    def result(self, raw=STATE):
        result = d.diagnose(self.disk, self.before, self.plan, self.row, raw)
        serialized = json.dumps(result)
        for token in (SECRET.decode(), "/var/", "/usr/", "/home", "/not-used", "postinst:", d.VERSION,
                      "xdg-desktop-menu", "configure wps", "Commandline:", d.POST_SHA):
            self.assertNotIn(token, serialized)
        return result

    def test_header_only_cannot_establish_postinst_error(self):
        result = self.result()
        self.assertEqual(result["scope"], "half-configured")
        self.assertEqual(result["postinst_identity"], "verified")
        trans = result["transaction"]
        self.assertTrue(trans["configure_once"] and trans["half_after_configure"])
        self.assertTrue(trans["dependency_ready_first"] and trans["term_header_only"])
        self.assertTrue(trans["history_bound"] and trans["history_dpkg_error"])
        self.assertFalse(trans["term_target_setup"])
        self.assertEqual(trans["apt_result"], "apt-error")
        self.assertEqual(trans["postinst_exit"], "unobserved")
        script = result["static_hints_only"]
        self.assertTrue(script["shebang_fail_fast"])
        self.assertEqual(script["exit_context"][0]["line"], 5)
        self.assertEqual(script["tools"]["desktop-menu"], dict(lines=[4], system_executable=False))

    def test_scoped_lines_not_unrelated_packages_or_arguments(self):
        self.append("term", b"Setting up other (5) ...\npermission denied\n" + SETUP +
                    b"/var/lib/dpkg/info/wps-office.postinst: line 4: " + SECRET + b": command not found\n"
                    b"/var/lib/dpkg/info/wps-office.postinst: 65535: private\n" + PRIMARY +
                    b"Processing triggers for other (6) ...\ninvalid user\n")
        trans = self.result()["transaction"]
        self.assertEqual(trans["reported_lines"], [4])
        self.assertEqual(trans["postinst_exit"], "not-found")
        self.assertEqual(trans["target_context_signals"], ["not-found"])

    def test_unrelated_apt_and_duplicate_configure_not_attributed(self):
        self.append("term", b"Setting up other (1) ...\n" + PRIMARY.replace(b"wps-office", b"other"))
        self.assertEqual(self.result()["transaction"]["postinst_exit"], "unobserved")
        self.append("dpkg", DPKG)
        self.disk.reads.clear()
        self.assertFalse(self.result()["transaction"]["configure_once"])
        self.assertNotIn(d.POST, self.disk.reads)

    def test_error_without_setup_requires_exact_named_script_and_no_duplicate(self):
        self.append("term", PRIMARY)
        self.assertEqual(self.result()["transaction"]["postinst_exit"], "not-found")
        self.append("term", PRIMARY)
        self.assertEqual(self.result()["transaction"]["postinst_exit"], "ambiguous")

    def test_reject_rotated_and_oversized_log(self):
        self.disk.files[d.LOGS["history"]] = HISTORY
        self.append("term", b"z" * (d.MAX_APPEND + 1))
        self.disk.links.add(d.LOGS["installer"])
        avail = self.result()["transaction"]["available"]
        self.assertEqual(avail, {"term": False, "history": False, "dpkg": True, "installer": False})

    def test_wrong_deb_architecture_or_phase_never_reads_script(self):
        for state in (STATE.replace(b"amd64", b"arm64"), STATE.replace(VERSION, b"other"),
                      STATE.replace(b"half-configured", b"installed"), b"", STATE + b"\n" + STATE):
            self.assertNotIn("static_hints_only", self.result(state))
        self.assertNotIn(d.POST, self.disk.reads)

    def test_wrong_digest_or_link_never_reads_postinst(self):
        self.disk.files[d.POST] += b"# changed"
        self.assertEqual(self.result()["postinst_identity"], "digest-mismatch")
        self.disk.links.add(d.POST)
        self.assertEqual(self.result()["postinst_identity"], "unsafe")
        self.assertNotIn(d.POST, self.disk.reads)

    def test_changed_during_read_does_not_disclose_or_classify(self):
        self.disk.checksum = lambda *_: d.POST_SHA
        self.disk.files[d.POST] += SECRET
        result = self.result()
        self.assertEqual(result["postinst_identity"], "changed")
        self.assertNotIn("static_hints_only", result)

    def test_unsafe_logs_and_ambiguous_multiarch_scripts(self):
        self.disk.files[d.POST.replace(".postinst", ":amd64.postinst")] = BODY
        self.assertEqual(self.result()["postinst_identity"], "unsafe")
        self.disk.unsafe = True
        self.assertFalse(any(self.result()["transaction"]["available"].values()))

    def test_no_read_without_correct_request_and_authorization(self):
        for key in ("submitted", "qmp_readonly", "events"):
            with mock.patch.dict(self.row, {key: False if key != "events" else []}):
                self.assertEqual(self.result(), {"scope": "not-eligible"})
        for key in self.row["guest"]:
            with mock.patch.dict(self.row["guest"], {key: False}):
                self.assertEqual(self.result(), {"scope": "not-eligible"})
        with mock.patch.dict(self.plan["old"], {"sha256": "a" * 64}):
            self.assertEqual(self.result(), {"scope": "not-eligible"})
        with mock.patch.object(self.disk, "get_network", return_value=True):
            self.assertEqual(self.result(), {"scope": "not-eligible"})
        self.assertFalse(self.disk.reads)

    def test_log_io_failure_never_becomes_error_text(self):
        self.disk.read_file = mock.Mock(side_effect=RuntimeError(SECRET.decode()))
        self.assertFalse(any(self.result()["transaction"]["available"].values()))
