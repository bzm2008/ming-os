"""Synthetic preview tests. No live APT, network, or machine package state."""
import ast
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace as NS
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("ming_apt_plan", str(ROOT / "assets/ming_apt_plan.py"))
plan = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(plan)

REPO = "https://deb.debian.org/debian"
ROWS = [(REPO, "trixie", plan._DEBIAN_KEY)]
LOCAL = "/tmp/文件 local.deb"
PKG = "example"
RELEASE = "1.0"
META = NS(SELSTATE_HOLD=2, config={"APT::Architecture": "amd64"},
          version_compare=lambda a, b: (a > b) - (a < b), parse_depends=lambda text: [])
META.config = NS(find=META.config.get, find_b=lambda key, default: default,
                 find_file=lambda key: "/etc/apt/sources.list",
                 find_dir=lambda key: "/etc/apt/sources.list.d/" if "sourceparts" in key else "/var/cache/apt/archives/")


def version(name, number="1.0", trust=True, suite="trixie", base=REPO, size=25):
    origin = NS(archive="stable", trusted=trust, label="Debian", origin="Debian",
                component="main", codename=suite)
    return NS(version=number, architecture="amd64", section="libs", downloadable=True, size=size,
              installed_size=2560, source_name=name, origins=[origin], filename="pool/main/" + name + ".deb",
              uris=[base + "/pool/main/" + name + ".deb"], record={"SHA256": "a" * 64, "Installed-Size": "2"})


def package(name, old=None, candidate=None, held=False):
    return NS(_pkg=NS(selected_state=2 if held else 0), installed=old,
              candidate=candidate or version(name))


class Cache(dict):
    broken_count = 0


def action(name, number="1.0", old=None, origin="Debian:13.0/stable", arch="amd64"):
    previous = " [%s]" % old if old else ""
    body = "%s %s [%s]" % (number, origin, arch)
    return "Inst %s%s (%s)\nConf %s (%s)\n" % (name, previous, body, name, body)


def primary():
    return dict(name=PKG, version=RELEASE, architecture="amd64", sha256="b" * 64, archive_bytes=1024,
                installed_bytes=4096, source="本地 DEB（不提供仓库签名保证）", cached=False,
                download_bytes=0, size_known=True)


class PreviewTests(unittest.TestCase):
    def refusal(self, code, function, *args):
        with self.assertRaises(plan._Refused) as caught:
            function(*args)
        self.assertEqual(caught.exception.code, code)

    def test_reject_input_before_any_process(self):
        with patch.object(plan, "_run", side_effect=AssertionError):
            for target, name, release, local in [
                    ("-o Test=1", PKG, RELEASE, False), ("x.deb", PKG, RELEASE, True),
                    ("/tmp/a/../x.deb", PKG, RELEASE, True), ("/tmp/\nsecret.deb", PKG, RELEASE, True),
                    ("x=1.0", PKG, RELEASE, False), ("apt=1.0", "-unsafe", RELEASE, False),
                    ("example=1/unstable", PKG, "1/unstable", False),
                    ("example=1.0\n", PKG, "1.0\n", False), ("example-", "example-", RELEASE, False)]:
                result = plan.preview(target, name, release, local=local)
                self.assertFalse(result["ok"])
                self.assertNotIn("secret", json.dumps(result))
                self.assertFalse(result["digest"])

    def test_worker_fresh_process_isolated_and_bounded(self):
        with patch.object(plan, "_run", return_value=(0, '{"ok":true}')) as run:
            self.assertTrue(plan.preview(Path(LOCAL), PKG, RELEASE, local=True)["ok"])
            argv = run.call_args[0][0]
            self.assertEqual(argv[:2], ["/usr/bin/python3", "-IB"])
            self.assertEqual(argv[-4:], ["local", LOCAL, PKG, RELEASE])
            self.assertTrue(run.call_args[1]["worker"])
        self.refusal("limit", plan._run, [sys.executable, "-IB", "-c", "print('x'*1000)"], 4, 32, True)
        self.refusal("timeout", plan._run, [sys.executable, "-IB", "-c", "import time;time.sleep(2)"],
                     0.1, 512, True)

    def test_action_set_exact_removal_and_malformed(self):
        text = action(PKG, origin="local-deb") + action("libfoo")
        actual = plan._actions(text, PKG, RELEASE, True)
        self.assertEqual(actual, {name: ("1.0", "amd64", None) for name in (PKG, "libfoo")})
        for change, code in [
                (text + "Remv libfoo [1]\n", "remove"), (text + "Purg anything\n", "remove"),
                (text + "Inst other\n", "simulation"), (text + text, "simulation"),
                (text.rsplit("Conf ", 1)[0], "simulation"),
                (text.replace("[amd64]", "[i386]"), "architecture"),
                (text.replace("local-deb", "Debian:13/stable"), "identity"),
                (text.replace("Conf libfoo (1.0", "Conf libfoo (1.1"), "simulation")]:
            self.refusal(code, plan._actions, change, PKG, RELEASE, True)

    def test_diagnostics_return_package_only(self):
        for message, code in [
                ("pkg : PreDepends: libfoo but it is not installable", "missing"),
                ("pkg : Depends: libfoo:amd64 but it is not installable", "missing"),
                ("pkg : Conflicts: libfoo but it is installed", "conflict")]:
            with self.assertRaises(plan._Refused) as caught:
                plan._simulation_error(message + "\nhttps://secret@invalid/a", PKG)
            error = plan._failure(caught.exception.code, caught.exception.name)
            self.assertEqual(error["code"], code)
            self.assertEqual(error["problem_package"], "libfoo")
            self.assertNotIn("secret", json.dumps(error))
        self.assertNotIn("secret", json.dumps(plan._failure("conflict", "foo\nsecret")))

    def test_trust_requires_key_scope_and_consistent_origin(self):
        for base in [REPO, "http://deb.debian.org/debian", "mirror+file:/etc/apt/ming27/auto-main.list"]:
            rows = [(base, "trixie", plan._DEBIAN_KEY)]
            self.assertEqual(plan._origin(version(PKG, base=base), rows, PKG), "Debian trixie main")
        candidate = version(PKG, base="https://security.debian.org/debian-security", suite="trixie-security")
        rows = [("https://security.debian.org/debian-security", "trixie-security", plan._DEBIAN_KEY)]
        self.assertEqual(plan._origin(candidate, rows, PKG), "Debian trixie-security main")
        self.assertEqual(plan._origin(version(PKG), ROWS + [("https://other.invalid", "trixie", None)], PKG),
                         "Debian trixie main")
        for bad in [version(PKG, trust=False), version(PKG, suite="sid"), version(PKG, base=REPO + "-fake")]:
            self.refusal("untrusted", plan._origin, bad, ROWS, PKG)
        alias = "/usr/share/keyrings/debian-archive-keyring.pgp"
        with patch.object(os.path, "samefile", return_value=True):
            self.assertTrue(plan._approved(REPO, "trixie", alias))
        with patch.object(os.path, "samefile", return_value=False):
            self.assertFalse(plan._approved(REPO, "trixie", alias))
        for rows in (ROWS + [(REPO, "trixie", None)], [(REPO, "trixie", plan._LOCAL_KEY)],
                     [("https://other.invalid", "trixie", plan._DEBIAN_KEY)]):
            self.refusal("untrusted", plan._origin, version(PKG), rows, PKG)
        self.refusal("untrusted", plan._origin, version(PKG, base=REPO + "/nested"), ROWS, PKG)
        bad = version(PKG)
        bad.origins[0].component = "non-free"
        self.refusal("untrusted", plan._origin, bad, ROWS, PKG)
        bad.origins[0].component = "main"
        bad.origins.append(version(PKG, trust=False).origins[0])
        self.refusal("untrusted", plan._origin, bad, ROWS, PKG)

    def test_only_involved_signed_sources_and_normal_apt_paths(self):
        fake = NS(TagSection=lambda text: dict(line.split(": ", 1) for line in text.splitlines()))
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            parts = root / "sources.list.d"
            parts.mkdir()
            (parts / "debian.sources").write_text(
                "Types: deb\n# archive\nURIs: " + REPO + "\nSuites: trixie trixie-updates\n"
                "Components: main\nSigned-By: " + plan._DEBIAN_KEY + "\n")
            unmanaged = parts / "other.list"
            unmanaged.write_text("deb [trusted=yes] https://other.invalid/debian trixie main\n")
            rows = list(plan._source_rows(fake, root))
            self.assertEqual(plan._origin(version(PKG), rows, PKG), "Debian trixie main")
            unmanaged.write_text("deb [trusted=yes] " + REPO + " trixie main\n")
            self.refusal("untrusted", plan._origin, version(PKG), list(plan._source_rows(fake, root)), PKG)
            unmanaged.write_text("deb [signed-by=" + plan._LOCAL_KEY + "] file:/usr/share/ming-os/packages ./\n")
            self.assertIn(("file:/usr/share/ming-os/packages", "./", plan._LOCAL_KEY),
                          list(plan._source_rows(fake, root)))
        plan._check_config(META.config, PKG)
        with patch.object(META.config, "find_b", return_value=True):
            self.refusal("untrusted", plan._check_config, META.config, PKG)
        with patch.object(META.config, "find_dir", return_value="/tmp/other"):
            self.refusal("untrusted", plan._check_config, META.config, PKG)

    def test_managed_image_repo_requires_exact_key_and_checked_file(self):
        base = "file:/usr/share/ming-os/packages"
        item = version(PKG, base=base)
        item.origins = [NS(archive="", trusted=True, label="Ming OS Image", origin="Ming OS Image")]
        item.filename = "./example.deb"
        item.uris = [base + "/./example.deb"]
        rows = [(base, "./", plan._LOCAL_KEY)]
        pkg = package(PKG, candidate=item)
        with patch.object(plan, "_archive", side_effect=[None, ("a" * 64, item.size)]) as archive:
            result = plan._candidate(pkg, PKG, RELEASE, "amd64", rows)
            self.assertEqual(result["download_bytes"], 0)
            self.assertEqual(archive.call_args[0][0], plan._LOCAL / "example.deb")
        with patch.object(plan, "_archive", return_value=None):
            self.refusal("cache_invalid", plan._candidate, pkg, PKG, RELEASE, "amd64", rows)
        self.refusal("untrusted", plan._origin, item, [(base, "./", None)], PKG)

    def test_hash_local_regular_file_no_symlink_or_pipe(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "sample.deb"
            path.write_bytes(b"1234")
            expected = hashlib.sha256(b"1234").hexdigest()
            self.assertEqual(plan._archive(path, PKG), (expected, 4))
            link = path.with_suffix(".link")
            link.symlink_to(path)
            self.refusal("invalid_target", plan._archive, link, PKG)
            fifo = path.with_suffix(".fifo")
            os.mkfifo(str(fifo))
            self.refusal("invalid_target", plan._archive, fifo, PKG)
            root = NS(st_uid=0, st_size=4, st_mode=0o100644, st_ctime_ns=1)
            with patch.object(os, "fstat", return_value=root):
                self.assertEqual(plan._archive(path, PKG, expected, 4), (expected, 4))
                self.refusal("cache_invalid", plan._archive, path, PKG, "f" * 64, 4)
                root.st_mode |= 0o002
                self.refusal("cache_invalid", plan._archive, path, PKG, expected, 4)

    def test_local_identity_and_undisclosed_size(self):
        values = [PKG, RELEASE, "amd64", "", "", "", "optional", ""]
        with patch.object(plan, "_archive", return_value=("a" * 64, 100)), patch.object(plan, "_run") as run:
            run.return_value = (0, "\t".join(values))
            item, _ = plan._local_info(LOCAL, PKG, RELEASE)
            self.assertFalse(item["size_known"])
            for index, value, code in [(0, "fake", "identity"), (1, "2", "identity"),
                                       (2, "i386", "architecture"), (3, "-1", "identity"),
                                       (4, "yes", "protected"), (5, "yes", "protected")]:
                changed = values[:]
                changed[index] = value
                run.return_value = (0, "\t".join(changed))
                self.refusal(code, plan._local_info, LOCAL, PKG, RELEASE)

    def resolve(self, cache, actions, cached=False, audit=""):
        with patch.object(plan, "_source_rows", return_value=ROWS), \
                patch.object(plan, "_local_info", return_value=(primary(), "")), \
                patch.object(plan, "_archive", return_value=cached), \
                patch.object(plan, "_run", side_effect=[(0, audit), (0, actions)]) as run:
            result = plan._resolve(LOCAL, PKG, RELEASE, True, cache, META)
            command = run.call_args[0][0]
            self.assertEqual(command[:4], ["/usr/bin/apt-get", "-s", "--no-remove", "--no-install-recommends"])
            self.assertEqual(command[-2:], ["install", LOCAL])
            return result

    def test_mixed_local_and_signed_origin_requires_identical_archive(self):
        grouped=action(PKG,origin="Debian:13.8/stable, local-deb")
        signed=version(PKG,size=primary()["archive_bytes"])
        cache=Cache(example=package(PKG,candidate=signed))
        self.refusal("identity",self.resolve,cache,grouped)
        signed.record["SHA256"]=primary()["sha256"]
        self.assertEqual(self.resolve(cache,grouped)["digest"],
                         self.resolve(cache,action(PKG,origin="local-deb"))["digest"])
        signed.size+=1
        self.refusal("identity",self.resolve,cache,grouped)
        signed.size-=1
        signed.origins[0].trusted=False
        self.refusal("untrusted",self.resolve,cache,grouped)
        self.refusal("identity",self.resolve,Cache(),grouped)

    def test_deterministic_digest_excludes_cache_preserves_exact_solved_identity(self):
        first = action(PKG, origin="local-deb")
        cache = Cache(libfoo=package("libfoo"), libbar=package("libbar"))
        online = self.resolve(cache, first + action("libfoo") + action("libbar"))
        offline = self.resolve(cache, action("libbar") + first + action("libfoo"), cached=True)
        self.assertEqual(online["digest"], offline["digest"])
        self.assertEqual(online["installed_bytes"], 4096 + 2 * 2560)
        self.assertEqual(online["download_bytes"], 50)
        self.assertTrue(online["needs_network"])
        self.assertEqual(offline["download_bytes"], 0)
        self.assertFalse(offline["needs_network"])
        self.assertNotIn(LOCAL, json.dumps(online, ensure_ascii=False))
        self.assertNotIn(REPO, json.dumps(online))
        cache["libfoo"].candidate.record["SHA256"] = "c" * 64
        changed = self.resolve(cache, first + action("libfoo") + action("libbar"))
        self.assertNotEqual(changed["digest"], online["digest"])

    def test_updates_hold_downgrade_core_broken_and_dependencies(self):
        first = action(PKG, origin="local-deb")
        old = version(PKG, "0.7")
        old.origins = [NS(archive="now")]
        old.uris = []
        update = self.resolve(Cache(example=package(PKG, old)), action(PKG, old="0.7", origin="local-deb"))
        self.assertEqual(update["installed_bytes"], 4096 - old.installed_size)
        self.refusal("dpkg_broken", self.resolve, Cache(), first, False, "broken")
        self.refusal("held", self.resolve, Cache(example=package(PKG, held=True)), first)
        for old_version, code in (("1.1", "downgrade"), (RELEASE, "already_installed")):
            self.refusal(code, self.resolve, Cache(example=package(PKG, version(PKG, old_version))), first)
        self.refusal("protected", self.resolve, Cache(libc6=package("libc6")), first + action("libc6"))
        more = first + action("libfoo", old="0.7")
        before = version("libfoo", "0.7")
        cache = Cache(libfoo=package("libfoo", before))
        ok = self.resolve(cache, more)
        self.assertEqual(ok["dependencies"][0]["previous_version"], "0.7")
        self.assertEqual(ok["dependencies"][0]["installed_bytes"], 0)
        before.section = "admin"
        self.refusal("upgrade", self.resolve, cache, more)
        before.section = "libs"
        before.origins = []
        self.refusal("untrusted", self.resolve, cache, more)

    def test_compatible_syntax(self):
        for module in (SPEC.origin, __file__, str(ROOT / "tools/qa/apt27/probe.py")):
            if (3, 9) <= sys.version_info < (3, 13):
                ast.parse(Path(module).read_text(), feature_version=(3, 6))


if __name__ == "__main__":
    unittest.main()
